"""按外环时钟推进电源、等离子体、涡流及自由边界。例见 examples/power-feedback.json。

loop=observe 时只观测，loop=feedback 时用测量值生成后续指令。
原始前馈和反馈后的指令分开保存。模拟时间与计算耗时无关。
"""

from contextlib import nullcontext

import numpy as np
from threadpoolctl import threadpool_limits

from .axis_feedback import AxisSensor
from .core import Kernel
from .plasma_circuit import PlasmaCircuit
from .power import average_supply
from .power_native import NativePlant, replay
from .rzip_controller import RzipController, parameters


def axis_reference(design, t, offset):
    """仅从关键平衡的磁轴建立目标。逆向降流段按相同 Ip 取爬升侧目标。"""
    stages = [
        s
        for s in design["stages"]
        if s.get("axis") and s["Ip_A"] > 0 and s.get("converged", True)
    ]
    if not stages:
        raise ValueError("波形中缺少收敛的磁轴参考，请检查关键平衡")
    times = [s["time_s"] for s in stages]
    radius = [s["axis"][0] for s in stages]
    ref = np.interp(t, times, radius)
    if (design.get("rampDown") or {}).get("active"):
        ramp = stages[: 1 + int(np.argmax([s["Ip_A"] for s in stages]))]
        if len(ramp) > 1 and np.all(np.diff([s["Ip_A"] for s in ramp]) > 0):
            # 平顶终点锚定该刻的设计值，避免在相同 Ip 下跳回平顶起点。
            down = t > times[-1]
            ref[down] = np.interp(
                np.asarray(design["Ip_A"])[down],
                [s["Ip_A"] for s in ramp],
                [s["axis"][0] for s in ramp[:-1]] + [radius[-1]],
            )
    return ref + offset


def clock_indices(t, end, period):
    """首点对齐原工程仿真零时刻。每次反馈只在已完成的电源采样点进行。"""
    stop = t[end]
    ticks = np.arange(1, int((stop - t[0]) / period + 1e-9) + 1) * period + t[0]
    ticks = ticks[ticks >= -1e-9]
    indices = np.searchsorted(t, ticks - 1e-10)
    if not len(indices) or np.any(abs(t[indices] - ticks) > 1e-9):
        raise ValueError("外环采样点与 Ip 时标不一致，请把预充起点设为整毫秒")
    return indices


def metrics(t, ip, target, samples, start, end):
    """Ip 误差按时间加权，位置只在有效 GS 帧统计，另报有效帧数。"""
    error = ip[start : end + 1] - target[start : end + 1]
    dt = np.diff(t[start : end + 1])
    diff = [s["R_m"] - s["targetR_m"] for s in samples if s["valid"]]
    return {
        "ipRms_A": np.sqrt(
            np.sum(dt * (error[1:] ** 2 + error[:-1] ** 2) / 2) / dt.sum()
        ),
        "ipEnd_A": ip[end],
        "end_s": t[end],
        "axisRms_m": np.sqrt(np.mean(np.square(diff))) if diff else None,
        "valid": len(diff),
        "total": len(samples),
    }


def one_run(ip_request, design, q, cfg, t, feed, lo, hi, limits, progress, k, close):
    """每块先给电源指令，等本块真实输出返回，再推进电路。闭环块之间不重置状态。"""
    circuit = PlasmaCircuit(ip_request, design, k)
    sensor = AxisSensor(ip_request, design, k, circuit.wall)
    base = parameters()
    opt = q.get("feedback", {})
    period = base["period_s"]
    controller = RzipController(
        base,
        {
            **{
                key: opt[key]
                for key in ("K", "J", "D", "maxdu_rate", "start_s", "stop_s")
                if key in opt
            },
            "enable": [
                close and opt.get("ip", True),
                close and opt.get("axis", True),
                False,
            ],
            "lower_A": lo,
            "upper_A": hi,
        },
    )
    ticks = clock_indices(t, circuit.end, period)
    target = np.array(design["Ip_A"])
    radius = axis_reference(design, t, opt.get("offset_m", 0))
    # 用户关闭某个环时不更换电路模型或时标，保证对比时仅反馈条件不同。
    command = np.clip(feed, lo, hi)
    actual = np.empty_like(command)
    actual[0] = command[0]
    controls = []
    observations = []
    previous = None
    start = 0
    native = q["model"] == "native"
    if q["model"] not in ("average", "native"):
        raise ValueError("未知电源模型")
    if native and not close:
        # 无外环时前馈已完全确定，可复用同一输入的整炮回放。闭环必须逐段推进。
        result = replay(t, command, progress)
    plant = NativePlant(t, feed, progress) if native and close else nullcontext()
    rl = (
        np.array(cfg["R_ohm"]),
        np.array(cfg["M_H"]),
        limits,
        cfg["control_s"],
        q["tau_s"],
    )
    with plant as power:
        for i in [*ticks, len(t) - 1]:
            if i == start:
                continue
            block = slice(start, i + 1)
            if native:
                actual[block] = (
                    power.advance(i, command[block])
                    if close
                    else result["current_A"][block]
                )
            else:
                actual[block] = average_supply(
                    t[block], command[block], *rl, initial_A=actual[start]
                )["current_A"]
            circuit.advance(start, i, actual[block])
            start = i
            if i == len(t) - 1 and i > circuit.end:
                break
            if progress:
                progress(
                    {
                        "kind": "power",
                        "fraction": (t[i] - t[0]) / (t[-1] - t[0]),
                        "message": f"{'闭环' if close else '无外环'} · 磁轴测量 {t[i] * 1000:g} ms",
                    }
                )
            sample = sensor.measure(i, circuit.ip[i], actual[i], circuit.wall_at(i))
            sample.update(index=i, targetIp_A=target[i], targetR_m=radius[i])
            observations.append(sample)
            # 先取上一拍的反馈量。当前拍只写入下一次 StateDelay，禁止事后改写历史电流。
            if previous is not None and close and i < circuit.end:
                # 原工程以当前目标减上一帧测量。快速爬升时，延迟一帧本身就会引入
                # 约 30 kA 的表观误差。默认让参考与测量同刻作差，同时保留原接线供复查。
                ref = previous["index"] if opt.get("align", True) else i
                state = controller.step(
                    t[i],
                    period,
                    {"Ip_A": target[ref], "R_m": radius[ref]},
                    previous,
                    feed[i],
                )
                state.update(
                    index=i,
                    time_s=t[i],
                    measurement_s=previous["time_s"],
                    reference_s=t[ref],
                )
                controls.append(state)
                # 本时刻已在电源中执行，修正从下个设计点起生效，保持至下一次控制。
                stop = min(
                    circuit.end,
                    np.searchsorted(t, min(t[i] + period, controller.stop) + 1e-10) - 1,
                )
                span = slice(i + 1, stop + 1)
                command[span] = np.clip(feed[span] + state["rawCorrection_A"], lo, hi)
            previous = sample
        if native and close:
            result = power.finish()
    if not native:
        # 同一初值、同一逐段指令再积分一次以汇总区间电压与限幅，电流必须完全一致。
        result = average_supply(t, command, *rl)
        if not np.allclose(result["current_A"], actual, atol=1e-8, rtol=1e-11):
            raise ValueError("分段电流与完整指令回放不一致")
    result["note"] = (
        "独立混合电源 C 模型，端电压按瞬时值采样。"
        if native
        else "平均电压模型，保留各绕组的自感和互感。"
    )
    result.update(
        {
            "command_A": command,
            "feed_A": feed,
            "correction_A": command - feed,
            "simulatedIp_A": circuit.ip,
            "simulatedWall_A": circuit.amps,
            "loop": "feedback" if close else "observe",
            "period_s": period,
            "feedbackFrames": controls,
            "axisFrames": observations,
            "metrics": metrics(
                t, circuit.ip, target, observations, circuit.start, circuit.end
            ),
            "balanceMax_Wb": np.max(abs(circuit.balance)),
            "circuitPoint_m": circuit.point,
        }
    )
    return result


@threadpool_limits.wrap(limits=1, user_api="blas")
def simulate_loop(ip_request, design, q, cfg, t, feed, lo, hi, limits, progress):
    """单次任务共用数值核。对照组使用独立且从零开始的控制器、模态和电路状态。"""
    if q["loop"] not in ("observe", "feedback"):
        raise ValueError("外环模式须为 observe 或 feedback")
    kernel = Kernel()
    args = (ip_request, design, q, cfg, t, feed, lo, hi, limits, progress, kernel)
    try:
        baseline = None
        if q["loop"] == "feedback" and q.get("feedback", {}).get("compare"):
            uncorrected = one_run(*args, False)
            baseline = {
                key: uncorrected[key]
                for key in ("metrics", "simulatedIp_A", "axisFrames", "current_A")
            }
        result = one_run(*args, q["loop"] == "feedback")
        result["baseline"] = baseline
        return result
    finally:
        kernel.store.close()
