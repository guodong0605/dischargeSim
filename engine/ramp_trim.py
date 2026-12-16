"""离线估算放电波形中的对称 PF 补偿，并重新计算修正后的壁电流。

    delta, corrected, details = trim(d, case, k, q, r, wall, phi, anchors, amps)
    total = r["coilTraces_A"]  # 已计入补偿和相应的 CS 调整

delta 为时间 × 线圈的增量 A，corrected 为时间 × 原生壁段的电流 A。
调用方需用 total 和 corrected 逐帧重新求解 GS，才能判断位形是否满足要求。
"""

import numpy as np
from scipy.ndimage import gaussian_filter1d

from .geometry import filament


def _projection(d, k, wall, mask, pairs, factor):
    """返回涡流到 PF 增量的映射，以及 PF9/10 受限时其他线圈对的分担系数。"""
    coils = {c["name"]: c for c in d["coils"]}
    points = wall.grid[mask]
    response = []
    for pair in pairs:
        # 两只上下对称线圈各增加 1 A，因而同一列包含两只线圈的响应。
        source = np.vstack([filament(coils[name], factor) for name in pair])
        response.append(k.rings(points, source)[:, 2])
    matrix = np.column_stack(response)
    matrix -= matrix.mean(axis=0)
    # 接近线性相关的组合需要很大的电流才能稍微改变 ψ。舍弃低于最大奇异值 2% 的方向。
    rows = -np.linalg.pinv(matrix, rcond=0.02)
    rows -= rows.mean(axis=1, keepdims=True)

    # 利用互易性。每行投影权重作为虚拟网格电流，只需做一次网格到壁段的矩阵乘法。
    # plasma_flux 接受 A/m² 并返回整圈 Wb，这里要的是 ψ，需同时除以格面积和 2π。
    probes = np.zeros((len(pairs), *mask.shape))
    probes[:, mask] = rows / (2 * np.pi * wall.area)
    # 原设计只允许 PF9/10 负向供电。两路已到 0 A 时，剩余线圈对用同一
    # 等磁通准则分担无法提供的正向增量。只有这一对时没有其他可用线圈。
    share = np.zeros(len(pairs) - 1)
    if len(pairs) > 1 and pairs[-1] == ("PF9", "PF10"):
        share = np.linalg.pinv(matrix[:, :-1], rcond=0.02) @ matrix[:, -1]
    return wall.plasma_flux(probes), share


def trim(d, case, k, q, r, wall, phi, anchors, amps):
    """在已计算的壁流 amps 上估算补偿。补偿从 EC 开始时刻或纯感应启动的零时刻渐入。

    d、case、k、q 为装置、工况、数值核与时序选项，r 为 waveforms 结果。
    wall 为 RampWall，phi 是设计等离子体在各壁段的磁链 Wb 或 None。
    anchors 提供无涡流的限制器和偏滤器参考解。可选 trim_limit_A 限制各路增量，
    trim_smooth_ms 控制离线高斯平滑的标准差。平滑使用前后样本，不能用于实时控制。
    """
    t = np.asarray(r["time_s"])
    base = np.asarray(r["coilTraces_A"])
    names = r["coilNames"]
    limit = q.get("trim_limit_A", 2000.0)
    width = q.get("trim_smooth_ms", 4.0)
    if not (np.isfinite(limit) and limit > 0 and 0 < width <= 100):
        raise ValueError("补偿增量上限须为正数，平滑宽度须大于 0 且不超过 100 ms")

    # 按名称选择可独立供电的 PF 对，保留每对原有的差模电流。CS、PF11 至 PF14 不动。
    ratings = {c["name"]: c["max_A"] for c in d["coils"]}
    available = set(d["null_coils"]) - set(d.get("passive_coils", []))
    pairs = [(f"PF{i}", f"PF{i + 1}") for i in range(1, 10, 2)]
    pairs = [
        p for p in pairs if all(n in available and n in names and ratings.get(n, 0) > 0 for n in p)
    ]
    if not pairs:
        raise ValueError("没有可用的对称 PF 线圈对")
    mask = np.zeros(tuple(reversed(case["grid"])), dtype=bool)
    # 自定义位形和原有限制器、偏滤器一样参与投影。启动平衡单独处理。
    for key, solved in anchors.items():
        if key not in ("ecrh", "fixed/start") and solved["converged"]:
            mask |= solved["J"] != 0
    if not mask.any():
        raise ValueError("需要至少一个已收敛的限制器或偏滤器参考平衡才能估算 PF 补偿")
    mapping, share = _projection(d, k, wall, mask, pairs, q.get("factor", 1))

    # EC 建流时主岛更小，先在启动参考区域抵消涡流场，再随启动分量减小切换投影。
    ec_mapping = mapping
    ec_share = share
    ec_fraction = np.zeros_like(t)
    start_key = "fixed/start" if "fixed/start" in anchors else "ecrh"
    if start_key in anchors:
        ec_mapping, ec_share = _projection(
            d, k, wall, anchors[start_key]["J"] != 0, pairs, q.get("factor", 1)
        )
        column = r["componentKeys"].index(start_key)
        np.divide(r["componentIp_A"][:, column], r["Ip_A"], out=ec_fraction, where=r["Ip_A"] != 0)

    # 上下两路取共同可用的电流余量。沿用 EXL-50U 的 PF9、PF10 负向供电约定。
    expand = np.zeros((len(pairs), len(names)))
    lower = np.full((len(t), len(pairs)), -float(limit))
    upper = -lower
    for j, pair in enumerate(pairs):
        for name in pair:
            col = names.index(name)
            expand[j, col] = 1
            ceiling = 0 if name in ("PF9", "PF10") else ratings[name]
            lower[:, j] = np.maximum(lower[:, j], -ratings[name] - base[:, col])
            upper[:, j] = np.minimum(upper[:, j], ceiling - base[:, col])
    if np.any(lower > 0) or np.any(upper < 0):
        raise ValueError("原波形已超出参与补偿的 PF 电流范围，请先核对节点电流和极性")

    # 用户节点可落在毫秒之间。先在等间隔时间轴平滑，随后回到原始时刻。
    onset = -0.2 if q["timeline"].get("startup") == "ecrh" else 0.0
    regular = np.arange(onset, t[-1] + 0.001, 0.001)
    end = r["stages"][-1]["time_s"]
    phase = np.clip(np.minimum(t - onset, end - t) / max(0.02, 0.004 * width), 0, 1)
    envelope = (1 - np.cos(np.pi * phase)) / 2
    corrected = amps
    # 按伏秒反算时，PF 补偿会改变 CS 需求，CS 变化又会激发涡流。
    # 第一轮估计补偿量，后续只吸收新修正的 40%，减小相邻轮次的振荡。
    coupled = "cs" in r
    global_passes = 4 if coupled else 2
    # 小电流柱对残余垂直场更敏感。反向走到启动模板时，按它在当前
    # Ip 中的占比渐入局部修正，避免再次扰动已经算好的平顶与偏滤器段。
    path = r.get("rampDown", {})
    tail_weight = np.zeros_like(t)
    if coupled and path.get("active"):
        tail_weight = np.where(t > path["start_s"], ec_fraction, 0)
    tail_passes = 6 if tail_weight.any() else 0
    iterations = global_passes + tail_passes
    delta = np.zeros_like(base)
    for iteration in range(iterations):
        # 每轮重新估计相对原波形的总增量，不将同一涡流场重复补偿。
        target = corrected @ mapping.T
        target += ec_fraction[:, None] * (corrected @ (ec_mapping - mapping).T)
        for j in range(len(pairs)):
            values = np.interp(regular, t, target[:, j])
            smooth = gaussian_filter1d(values, width, mode="nearest")
            target[:, j] = np.interp(t, regular, smooth) * envelope
        if coupled and pairs[-1] == ("PF9", "PF10"):
            missing = np.maximum(target[:, -1] - upper[:, -1], 0)
            target[:, :-1] += missing[:, None] * (share + ec_fraction[:, None] * (ec_share - share))
        bounded = np.clip(target, lower, upper)
        proposal = bounded @ expand
        if coupled and iteration:
            gain = 0.4 if iteration < global_passes else 0.4 * tail_weight[:, None]
            delta = (1 - gain) * delta + gain * proposal
        else:
            delta = proposal
        if coupled:
            from .solenoid import design

            # 各轮都从同一条未补偿波形开始，避免把上一轮的 CS 或 PF 增量加两次。
            trial = dict(r, coilTraces_A=base + delta, zero_A=r["zero_A"].copy())
            cs = r["cs"]
            corrected = design(d, k, q, trial, r["stages"], cs["basis_A"], cs["point_m"], wall, phi)
        else:
            corrected = wall.replay(t, base + delta, names, phi)
    if coupled:
        # 保存最后一轮与涡流电流同一次求出的伏秒收支和总电流。
        r.update(zero_A=trial["zero_A"], coilTraces_A=trial["coilTraces_A"], cs=trial["cs"])
    else:
        r["coilTraces_A"] = base + delta

    details = {
        "pairs": pairs,
        "iterations": iterations,
        "tailIterations": tail_passes,
        "csCoupled": coupled,
        "peak_A": float(np.max(abs(delta))),
        "limited": bool(np.any(bounded != target)),
        "limitedPairs": [
            pair for i, pair in enumerate(pairs) if np.any(bounded[:, i] != target[:, i])
        ],
        "polarityLimited": any(
            "PF9" in pair and np.any((target[:, j] > upper[:, j]) & (upper[:, j] < limit))
            for j, pair in enumerate(pairs)
        ),
        "limit_A": limit,
        "smooth_ms": width,
        "note": "按参考磁面内的磁通变化估算对称 PF 补偿，已重算涡流。电压和电流变化率仍需校核。",
    }
    return delta, corrected, details
