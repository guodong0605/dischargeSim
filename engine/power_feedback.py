"""离线核对电源跟踪误差对涡流和自由边界平衡的影响。

示例：compare_frame(req, t, I, 0.400, design=run(req)["result"])。
req 是 Ip 设计请求。t 为从预充开始的物理时间（s），I 的每行依次为
CS、PF1 至 PF10 的电源仿真输出（A）。返回同一时刻的两组平衡及差值。
默认沿用设计 Ip 和等离子体磁链。提供动态 Ip 和涡流历史时直接使用仿真值。
"""

import numpy as np
from threadpoolctl import threadpool_limits

from .axis_feedback import frame_inputs, frame_plasma
from .core import Kernel
from .data import clean
from .evolution import solve_frame
from .field_views import flux_layers
from .geometry import mesh
from .ramp_wall import RampWall
from .reference import boundary_error


def _equilibrium(d, case, k, q, t, ip, currents, wall, amps, skip):
    """用相同初值分别回算。小电流跳过或迭代失败时只报告原因，不返回试探磁面。"""
    frame = {
        "time_s": t,
        "Ip_A": ip,
        "currents_A": currents,
        "wall_A": None if amps is None else amps.sum(),
        "type": "unresolved",
        "converged": False,
        "steps": 0,
        "reason": skip,
    }
    if skip:
        frame["type"] = "off" if t > 0 and ip == 0 else "startup"
        return frame
    psi = wall.wall_psi(amps) if amps is not None else None
    sol, attempts = solve_frame(d, dict(case, currents_A=currents), k, q, None, psi)
    frame.update(
        plasma=case["plasma"],
        steps=attempts[-1]["steps"],
        reason=attempts[-1]["reason"],
    )
    if sol is not None:
        for key in (
            "type",
            "axis",
            "boundary",
            "xpoints",
            "fixedPointResidual",
            "integral_A",
        ):
            frame[key] = sol[key]
        g = mesh(case)[0]
        frame.update(
            converged=True,
            gs=sol["history"][-1][2],
            layers=flux_layers(g, sol["psi"], sol, d["limiter"], preview=True),
        )
    return frame


@threadpool_limits.wrap(limits=1, user_api="blas")
def compare_frame(
    ip_request,
    time_s,
    currents_A,
    check_time_s,
    design=None,
    *,
    simulated_ip_A=None,
    simulated_wall_A=None,
):
    """在最近的设计采样点回算。差值均按电源仿真减设计，距离单位 m，涡流单位 A。

    动态仿真结果可传入 simulated_ip_A（时间）和 simulated_wall_A（时间 × 涡流回路）。
    两者均沿用原设计时标，后者是已包含全部驱动的电流，不能再次叠加涡流。
    """
    if design is None:
        from .tasks import run

        design = run(ip_request)["result"]
    d, case, q, supplies, reference_t, reference = frame_inputs(ip_request, design)
    times = np.asarray(time_s, dtype=float)
    actual = np.asarray(currents_A, dtype=float)
    if (
        times.ndim != 1
        or not times.size
        or not np.isfinite(times).all()
        or np.any(np.diff(times) <= 0)
    ):
        raise ValueError("电源仿真时标应为严格递增的有限秒数")
    if actual.shape != (len(times), len(supplies)) or not np.isfinite(actual).all():
        raise ValueError("电源仿真每个时刻需提供 CS 和 PF1 至 PF10 共 11 路电流（A）")
    if not reference_t[0] <= check_time_s <= reference_t[-1]:
        raise ValueError("核对时刻超出 Ip 设计范围")
    index = int(np.argmin(abs(reference_t - check_time_s)))
    t, ip = reference_t[index], design["Ip_A"][index]
    if times[0] > reference_t[0] + 1e-12 or times[-1] < t - 1e-12:
        raise ValueError("回算需要从预充开始到核对时刻的完整电源仿真波形")

    # 同时保留设计折点和电源的细步长，避免抹掉采样点之间的跟踪误差。
    history = reference_t[: index + 1]
    inner = times[(times > history[0]) & (times < t)]
    ts = np.unique(np.round(np.r_[history, inner], 12))
    names = design["coilNames"]
    planned = dict(zip(names, design["coilTraces_A"][index]))
    output = np.column_stack([np.interp(ts, times, col) for col in actual.T])
    simulated = {**planned, **dict(zip(supplies, output[-1]))}
    sim_ip = ip
    dynamic_ip = simulated_ip_A is not None
    if dynamic_ip:
        ip_history = np.asarray(simulated_ip_A, dtype=float)
        if ip_history.shape != reference_t.shape or not np.isfinite(ip_history).all():
            raise ValueError("动态 Ip 须与设计时标一一对应，单位 A")
        sim_ip = ip_history[index]
        if design.get("wall") and simulated_wall_A is None:
            raise ValueError("设计含涡流，请提供动态仿真的涡流历史")
    elif simulated_wall_A is not None:
        raise ValueError("请同时提供动态仿真的 Ip 和涡流历史")
    ref_profile, ref_skip = frame_plasma(design, index, case, q, ip)
    sim_profile, sim_skip = frame_plasma(design, index, case, q, sim_ip)

    k = Kernel()
    wall = baseline = replayed = None
    try:
        if design.get("wall") or simulated_wall_A is not None:
            wall = RampWall(d, case, k)
        if design.get("wall"):
            baseline = np.asarray(design["wall"]["currents_A"][index], dtype=float)
        if simulated_wall_A is not None:
            history_A = np.asarray(simulated_wall_A, dtype=float)
            if (
                history_A.shape != (len(reference_t), len(wall.cells))
                or not np.isfinite(history_A).all()
            ):
                raise ValueError(
                    "仿真的涡流历史应按原设计时标和代理回路顺序排列，单位 A"
                )
            replayed = history_A[index]
        elif baseline is not None:
            replayed = baseline.copy()
            if len(ts) > 1:
                # 涡流模型是线性的。设计值已包含 CS、PF 补偿和选定的等离子体磁链。
                # 仅追加跟踪误差的响应，无需再次反算 CS 或重新施加补偿。
                target = np.column_stack(
                    [np.interp(ts, reference_t, col) for col in reference.T]
                )
                replayed += wall.replay(ts, output - target, supplies)[-1]
        ref = _equilibrium(
            d,
            dict(case, plasma=ref_profile),
            k,
            q,
            t,
            ip,
            planned,
            wall,
            baseline,
            ref_skip,
        )
        sim = _equilibrium(
            d,
            dict(case, plasma=sim_profile),
            k,
            q,
            t,
            sim_ip,
            simulated,
            wall,
            replayed,
            sim_skip,
        )
    finally:
        k.store.close()

    note = []
    if dynamic_ip:
        note.append("按动态 Ip 和线圈电流回算，沿用设计剖面形状。")
    elif not ref_skip:
        note.append("固定设计 Ip 和剖面参数，分别回算自由边界。")
    if wall is None:
        note.append("原设计未计算涡流，本次未计入涡流。")
    elif dynamic_ip:
        note.append("直接采用仿真的涡流历史。")
        if baseline is None:
            note.append("设计侧未计入涡流。")
    elif design["wall"]["drive"] == "combined":
        note.append("沿用设计的等离子体磁链，按电源电流变化重算涡流。")
    else:
        note.append("仅由线圈电流驱动涡流。")
    result = {
        "time_s": t,
        "requested_s": check_time_s,
        "Ip_A": ip,
        "simulatedIp_A": sim_ip,
        "grid": case["grid"],
        "bounds": case["bounds"],
        "planned": ref,
        "simulated": sim,
        "wallDrive": design["wall"]["drive"] if baseline is not None else "off",
        "wallDelta_A": sim["wall_A"] - ref["wall_A"] if baseline is not None else None,
        "axisShift_m": None,
        "axisDistance_m": None,
        "lcfsRms_m": None,
        "lcfsMax_m": None,
    }
    if ref["converged"] and sim["converged"]:
        shift = np.subtract(sim["axis"], ref["axis"])
        distance = boundary_error(sim["boundary"], ref["boundary"])
        result.update(
            axisShift_m=shift,
            axisDistance_m=np.linalg.norm(shift),
            lcfsRms_m=distance["rms_m"],
            lcfsMax_m=distance["max_m"],
        )
    elif ref_skip and ref_skip == sim_skip:
        note.append(ref_skip + "。")
    else:
        for label, frame in (("设计", ref), ("仿真", sim)):
            if frame["type"] in ("startup", "off"):
                note.append(f"{label}侧{frame['reason']}。")
            elif not frame["converged"]:
                note.append(f"{label}电流回算未收敛（{frame['reason']}）。")
    return clean(dict(result, note="".join(note)))
