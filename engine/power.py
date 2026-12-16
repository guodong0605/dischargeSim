"""CS 与 PF 电源离线仿真。

输入使用 Ip 设计的最终电流，含该次设计启用的涡流补偿。统一用 s、A、V、Ω、H。
负载需求对两种模型使用同一组 R、M。电源实际输出由所选的仿真模型决定。
"""

import json

import numpy as np

from .data import ROOT, read


def parameters():
    return json.loads((ROOT / "data/power/exl50u.json").read_text(encoding="utf-8"))


def panel_info():
    """只把界面需要的参数发给浏览器，互感矩阵保留在计算端。"""
    from .power_native import available, step_available
    from .rzip_controller import parameters as rzip_parameters

    model = parameters()
    return {
        key: model[key] for key in ("coilNames", "R_ohm", "control_s", "idealBridge_V")
    } | {
        "native": available(),
        "nativeStep": step_available(),
        "rzip": rzip_parameters(),
    }


def currents(waveform, names):
    """按名称而非表格行号配线。接线表之外的非零指令不能静默丢掉。"""
    t = np.asarray(waveform["time_s"], dtype=float)
    i = np.asarray(waveform["coilTraces_A"], dtype=float)
    source = waveform["coilNames"]
    if t.ndim != 1 or len(t) < 2 or not np.isfinite(t).all() or np.any(np.diff(t) <= 0):
        raise ValueError("波形时间必须严格递增")
    if (
        i.shape != (len(t), len(source))
        or not np.isfinite(i).all()
        or len(set(source)) != len(source)
    ):
        raise ValueError("请核对波形各列的电流与线圈名")
    if not set(names).issubset(source):
        raise ValueError("缺少 CS 或 PF1 至 PF10 的前馈电流")
    extra = [
        c
        for j, c in enumerate(source)
        if c not in names and np.any(abs(i[:, j]) > 1e-7)
    ]
    if extra:
        raise ValueError("11 路模型没有以下非零指令的电源接线 " + "、".join(extra))
    return t, i[:, [source.index(c) for c in names]]


def load_voltage(t, reference, resistance, inductance):
    """每段电流线性，L·dI/dt 为常数，RI 随时间改变。保留折点两侧的电压突变。"""
    induced = np.diff(reference, axis=0) @ inductance.T / np.diff(t)[:, None]
    return np.stack(
        [induced + resistance * reference[:-1], induced + resistance * reference[1:]],
        axis=1,
    )


def average_supply(
    t, reference, resistance, inductance, limits, step, tau, initial_A=None
):
    """快速估计限压引起的跟踪误差，输入、输出均为时间×线圈。

    每段按控制周期细分，保留最后不足一个周期的尾段。前馈抵消已知负载，
    再按误差衰减时间 tau 加反馈。限压后由耦合电路决定电流，不裁掉越限的响应。
    这是平均电压近似，未实现换桥、器件开关或等离子体位置外环。
    """
    if not np.isfinite(tau) or tau < step:
        raise ValueError(f"误差衰减时间至少为 {step * 1000:g} ms")
    current = np.empty_like(reference, dtype=float)
    current[0] = reference[0] if initial_A is None else initial_A
    voltage = np.zeros_like(current)
    peak = np.zeros_like(current[0])
    minimum = current[0].copy()
    maximum = current[0].copy()
    clipped = np.zeros_like(peak)
    inverse = {}
    for k, dt in enumerate(np.diff(t)):
        slope = (reference[k + 1] - reference[k]) / dt
        induced = inductance @ slope
        actual = current[k]
        # 后向欧拉在高电阻、强互感的通道上也能稳定推进。相同步长共用逆矩阵。
        for j in range(int(np.ceil(dt / step - 1e-10))):
            elapsed = j * step
            h = min(step, dt - elapsed)
            key = round(h, 13)
            if key not in inverse:
                inverse[key] = np.linalg.inv(inductance + np.diag(resistance * h))
            target = reference[k] + slope * elapsed
            command = (
                induced
                + resistance * (target + slope * h)
                + inductance @ (target - actual) / tau
            )
            applied = np.clip(command, -limits, limits)
            clipped += (abs(command) > limits) * h
            actual = actual + h * (inverse[key] @ (applied - resistance * actual))
            minimum = np.minimum(minimum, actual)
            maximum = np.maximum(maximum, actual)
            voltage[k + 1] += applied * h / dt
            peak = np.maximum(peak, abs(applied))
        current[k + 1] = actual
    voltage[0] = voltage[1]
    return {
        "current_A": current,
        "applied_V": voltage,
        "appliedPeak_V": peak,
        "clip_s": clipped,
        "min_A": minimum,
        "max_A": maximum,
        "note": "耦合 RL 平均电压，首点按设计电流初始化。未模拟换桥和等离子体外环。",
    }


def summarize(t, reference, response, demand, limits, lower, upper, names):
    """统计峰值与时间。电压需求超标的时长按每段与上下阈值的交点积分。"""
    rows = []
    dt = np.diff(t)
    current = response["current_A"]
    for j, name in enumerate(names):
        amps = current[:, j]
        error = amps - reference[:, j]
        volts = demand[:, :, j]
        k, end = np.unravel_index(abs(volts).argmax(), volts.shape)
        low = volts.min(axis=1)
        high = volts.max(axis=1)
        cap = limits[j]
        width = np.maximum(high - low, 1e-14)
        fraction = np.clip((high - cap) / width, 0, 1) + np.clip(
            (-cap - low) / width, 0, 1
        )
        exceed = np.flatnonzero(fraction > 0)
        first = None
        if len(exceed):
            a = exceed[0]
            first = t[a]
            if abs(volts[a, 0]) <= cap:
                first += (
                    dt[a]
                    * (np.copysign(cap, volts[a, 1]) - volts[a, 0])
                    / (volts[a, 1] - volts[a, 0])
                )

        ref = reference[:, j]
        reference_over = (ref < lower[j] - 1e-6) | (ref > upper[j] + 1e-6)

        # 反向供电的 PF9/10 在 C 模型关断时仍有 mA 级漏电。只在仿真零界限使用 0.1 A 容差。
        least = response["min_A"][j] if "min_A" in response else min(amps)
        most = response["max_A"][j] if "max_A" in response else max(amps)
        over = least < lower[j] - 1e-6 or most > upper[j] + (
            0.1 if upper[j] == 0 else 1e-6
        )
        rows.append(
            {
                "name": name,
                "lower_A": lower[j],
                "upper_A": upper[j],
                "min_A": least,
                "max_A": most,
                "referenceOver": bool(reference_over.any()),
                "currentOver": bool(over),
                "peakDemand_V": volts[k, end],
                "peakTime_s": t[k + end],
                "firstOver_s": first,
                "demandOver_s": dt @ fraction,
                "peakError_A": max(abs(error)),
                "errorTime_s": t[abs(error).argmax()],
                "rmsError_A": np.sqrt(
                    dt @ (error[:-1] ** 2 + error[1:] ** 2) / (2 * dt.sum())
                ),
                "clip_s": response["clip_s"][j]
                if response.get("clip_s") is not None
                else None,
            }
        )
    return rows


def simulate(waveform, machine, q, progress=None, ip_request=None):
    """把参考电流、模型电流及负载电压保留在原时轴上，供切换通道、CSV 和磁面回算使用。"""
    cfg = parameters()
    names = cfg["coilNames"]
    t, ref = currents(waveform, names)
    ratings = {c["name"]: c for c in machine["coils"]}
    rated = np.array([ratings[n]["max_A"] for n in names])
    lo = np.maximum(-rated, cfg["lower_A"])
    hi = np.minimum(rated, cfg["upper_A"])
    limits = np.array([ratings[n]["max_V"] for n in names], dtype=float)
    mode = q["voltage"]
    if mode == "bridge":
        limits = np.array(cfg["idealBridge_V"])
    elif mode == "custom":
        limits = np.array([q["limits_V"][name] for name in names], dtype=float)
    elif mode != "table":
        raise ValueError("请选择电压限值来源")
    if not np.isfinite(limits).all() or np.any(limits <= 0):
        raise ValueError("各路电压幅值必须为有限正数")
    resistance = np.array(cfg["R_ohm"])
    inductance = np.array(cfg["M_H"])
    feed = ref
    if q.get("loop", "fixed") != "fixed":
        from .power_loop import simulate_loop

        response = simulate_loop(
            ip_request, waveform, q, cfg, t, feed, lo, hi, limits, progress
        )
        ref = response["command_A"]
    elif q["model"] == "average":
        response = average_supply(
            t, ref, resistance, inductance, limits, cfg["control_s"], q["tau_s"]
        )
    elif q["model"] == "native":
        from .power_native import replay

        response = replay(t, ref, progress)
    else:
        raise ValueError("未知电源模型")
    demand = load_voltage(t, ref, resistance, inductance)
    return dict(
        time_s=t,
        Ip_A=waveform["Ip_A"],
        coilNames=names,
        reference_A=ref,
        demandStart_V=demand[:, 0],
        demandEnd_V=demand[:, 1],
        limits_V=limits,
        model=q["model"],
        voltage=mode,
        hasWall=bool(waveform.get("wall")),
        hasTrim=bool(waveform.get("trim")),
        rows=summarize(t, ref, response, demand, limits, lo, hi, names),
        **response,
    )


def run_power(request, defaults, progress=None):
    """浏览器复用已算出的时序。命令行只传 ip_request 时，先计算一次时序。"""
    from .tasks import run

    ip = request.get("ip_request") or json.loads(
        (ROOT / "examples/ip-ec.json").read_text(encoding="utf-8")
    )
    if ip.get("task") != "ip":
        raise ValueError("电源前馈输入需要 Ip 波形任务")
    design = request.get("waveform") or run(ip)["result"]
    if request["task"] == "power_frame":
        from .power_feedback import compare_frame

        return compare_frame(
            ip,
            design["time_s"],
            request["current_A"],
            request["check_time_s"],
            design=design,
            simulated_ip_A=request.get("simulatedIp_A"),
            simulated_wall_A=request.get("simulatedWall_A"),
        )
    return simulate(
        design,
        ip.get("machine") or read("machine"),
        {**defaults, **request.get("params", {})},
        progress,
        ip,
    )
