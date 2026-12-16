"""按电流幅值回走爬升时的位形参考。例见 examples/ip-ec.json。

这里仅设计平衡线圈分量和参考电流分布。CS 的伏秒、涡流的历史和
PF 补偿始终沿真实时间推进。所有接口使用 s、A。
"""

import numpy as np


def plan(q, r, nodes, timing, weights):
    """保持平顶、降流终点和用户节点，按爬升各段的用时比例安排回程。"""
    a = q["timeline"]
    if a.get("ramp_down", "legacy") != "reverse":
        return weights
    main = timing[0]
    t, ip = r["time_s"], r["Ip_A"]
    _, _, lim, rise, flat, end = main
    # 自定义的平顶终点和降流节点优先。避免覆盖已拟合的偏滤器或 XPT 电流。
    original = {n["id"] for n in nodes if n["source"] == "base"}
    if not {"divertor", "flat", "end"} <= original or nodes[-2]["id"] != "flat":
        r["rampDown"] = {
            "active": False,
            "note": "已保留独立编辑的平顶或降流节点，按关键时刻插值。",
        }
        return weights

    knots = r["knotTimes_s"]
    up = knots[(knots >= 0) & (knots <= rise)]
    levels = ip[np.searchsorted(t, up)]
    if np.any(np.diff(abs(levels)) < -1e-6):
        r["rampDown"] = {
            "active": False,
            "note": "爬升段的 Ip 不单调，已保留原降流时序。",
        }
        return weights
    # 0 ms 后的建流保持只用于启动。相同 Ip 取最后一个时刻，按实际升流时长
    # 分配回程。EC 已有初始电流，留出半个限制器时段收尾，最长取建流时长 200 ms。
    keep = np.r_[np.diff(abs(levels)) > 1e-6, True]
    up, levels = up[keep][::-1], levels[keep][::-1]
    elapsed = rise - up
    if levels[-1] != 0:
        elapsed = np.r_[elapsed, elapsed[-1] + min(lim / 2, 0.2)]
        levels = np.r_[levels, 0.0]
    if len(elapsed) < 2 or elapsed[-1] <= 0:
        r["rampDown"] = {
            "active": False,
            "note": "缺少独立的爬升区间，已保留原降流时序。",
        }
        return weights
    times = np.round(flat + (end - flat) * elapsed / elapsed[-1], 12)
    # 自动生成的折点尽量落在整毫秒上，避免产生多余的极短递推步。
    rounded = times.copy()
    rounded[1:-1] = np.round(times[1:-1], 3)
    if np.all(np.diff(rounded) > 0):
        times = rounded
    if np.any(np.diff(times) <= 0):
        raise ValueError("反向过渡时刻重合，请延长降流时间")
    # 补查最后一个小电流段的中点。起算阈值只决定哪些帧求平衡，不改变波形。
    midpoint = round((times[-1] + times[-2]) / 2, 12)
    grid_ms = np.arange(np.ceil(flat * 1000), np.floor(end * 1000) + 1) * 0.001
    new_t = np.unique(np.round(np.r_[t[t < flat], grid_ms, times, midpoint], 12))
    down = new_t >= flat
    new_ip = np.interp(new_t, t, ip)
    new_ip[down] = np.interp(new_t[down], times, levels)
    r.update(time_s=new_t, Ip_A=new_ip)
    r["knotTimes_s"] = np.unique(np.r_[knots[knots < flat], times, midpoint])
    r["knotIp_A"] = new_ip[np.searchsorted(new_t, r["knotTimes_s"])]
    for node in nodes:
        node["index"] = int(np.searchsorted(new_t, node["time_s"]))

    # 零场按时间插值。只有平衡电流与剖面权重按 Ip 回走，拟合后的过渡也用同一映射。
    r["rampDown"] = {
        "active": True,
        "times_s": times,
        "levels_A": levels,
        "start_s": flat,
        "end_s": end,
        "rise_s": rise,
        "note": "降流按相同 Ip 回走爬升位形，CS 和涡流按时间推进。",
    }
    for key in ("zero_A", "equilibrium_A", "componentIp_A"):
        r[key] = np.column_stack([np.interp(new_t, t, v) for v in r[key].T])
    mirror(r, r["componentIp_A"])
    mirror(r, r["equilibrium_A"])
    r["coilTraces_A"] = r["zero_A"] + r["equilibrium_A"]
    current = new_ip[:, None]
    return np.divide(
        r["componentIp_A"],
        current,
        out=np.zeros_like(r["componentIp_A"]),
        where=current != 0,
    )


def mirror(r, values):
    """在相同 |Ip| 处插值平衡分量或等离子体磁链，低于启动电流时按比例减到零。"""
    path = r.get("rampDown", {})
    if not path.get("active"):
        return values
    t, ip = r["time_s"], np.abs(r["Ip_A"])
    up = np.flatnonzero((t >= 0) & (t <= path["rise_s"]))
    up = up[np.r_[np.diff(ip[up]) > 1e-6, True]]
    levels = ip[up]
    down = (t > path["start_s"]) & (t <= path["end_s"])
    if levels[0] > 0:
        levels = np.r_[0, levels]
    for col in values.T:
        y = col[up]
        if len(levels) > len(y):
            y = np.r_[0, y]
        col[down] = np.interp(ip[down], levels, y)
    return values
