"""EC 辅助启动的圆形等磁通参考。例 ref, info = ec_seed(d, case, k, q, zero_I)。

只做无涡流固定边界设计。调用方把电流增量与零场叠加，再独立求自由边界。
"""

import numpy as np
from shapely.geometry import LineString, Polygon

from .data import read
from .ec_resonance import resonance_circle, resonance_layers
from .equilibrium import fixed
from .geometry import mesh


def ec_seed(d, case, k, q, zero_I):
    """给定装置 d、工况网格 case、计算内核 k 和放电参数 q，设计 0 ms 启动参考。

    zero_I 按 d["coils"] 排列，单位 A。q["timeline"]["seed_A"] 是电流幅值，
    方向随放电目标。返回 ref 的 currents_A 是增量，诊断摘要 total_A 是总值。
    ec_reference="fit" 指定贴内侧限制器的启动圆半径，"resonance" 按最内共振层定位电流重心。
    例 q={"timeline":{"ec_reference":"resonance","ec_frequency_GHz":50,"ec_BtR_Tm":0.576}}。
    """
    old = read("ecrh")["plasma"]
    seed = q["timeline"].get("seed_A", 40000)
    ip = float(np.copysign(seed, q.get("target_A", case["plasma"]["Ip_A"])))
    if seed <= 0:
        raise ValueError("EC 启动电流幅值必须大于零")

    timeline = q["timeline"]
    limiter = Polygon(d["limiter"])
    z = old["Z0_m"]
    plasma = dict(old, Ip_A=ip, kappa=1, delta=0)
    resonance = {}
    source = "EC 圆形等磁通设计"
    if timeline.get("ec_reference") == "resonance":
        # 有效区域取限制器包围的截面与真空室内腔的交集，不使用整个网格矩形。
        region = limiter.intersection(Polygon(d["vessel"]["inner"]))
        frequency = timeline.get("ec_frequency_GHz", 28)
        btr = timeline.get("ec_BtR_Tm", 0.576)
        selected, layers = resonance_layers(region, z, frequency, btr)
        target = selected["R_m"]
        r, a, circle = resonance_circle(region, case, k, plasma, target)
        resonance = {
            "frequency_GHz": frequency,
            "BtR_Tm": btr,
            "harmonic": selected["harmonic"],
            "R_res_m": target,
            "layers": layers,
        }
        source = (
            f"{frequency:g} GHz EC · n={selected['harmonic']}，共振层 R={target:.4f} m"
        )
    else:
        # 从旧模板中心沿 R 向内找到当前限制器。保留内侧接触，启动柱半径默认 20 cm。
        cut = LineString([(old["R0_m"], z), (limiter.bounds[0], z)])
        inner = limiter.intersection(cut).bounds[0]
        a = timeline.get("seed_radius_m", 0.20)
        if a <= 0:
            raise ValueError("EC 启动圆半径须大于零")
        r = inner + a
        theta = np.linspace(0, 2 * np.pi, 160, endpoint=False)
        circle = np.column_stack([r + a * np.cos(theta), z + a * np.sin(theta)])
        if not np.isfinite(inner) or not limiter.buffer(1e-9).covers(Polygon(circle)):
            raise ValueError("EC 启动圆未贴合当前内侧限制器，请核对启动位置和半径")

    # 用零场总电流作为拟合参考，沿圆周要求等磁通，无 X 点或打击点约束。
    # 只调整固定边界默认的 PF 对，CS 不参加拟合，故其增量严格为零。
    plasma.update(R0_m=r, a_m=a)
    zero = {c["name"]: float(i) for c, i in zip(d["coils"], zero_I, strict=True)}
    node = dict(case, plasma=plasma, boundary=circle, currents_A=zero)
    options = dict(read("defaults")["fixed"], factor=q.get("factor", 1))
    solved = fixed(d, node, k, options)
    if resonance:
        # EXL-50U 的 PF9/10 是一组负向电源。若无极性约束的解要求正电流，
        # 就在可行端点 0 A 固定该组，重新拟合其余各组，不能直接截断结果。
        # 小启动圆的场响应相近，沿用过渡拟合的正则权重，避免单组电源顶到额定值。
        limit_pair = {"PF9", "PF10"}
        restricted = any(solved["currents_A"].get(name, 0) > 0 for name in limit_pair)
        if restricted:
            node["currents_A"] = dict(zero, PF9=0, PF10=0)
            options["groups"] = [
                pair for pair in options["groups"] if not limit_pair.intersection(pair)
            ]
            options["penalty"] = 0.01
            solved = fixed(d, node, k, options)
        resonance["pf9_10_at_limit"] = restricted
    if not solved["converged"]:
        raise ValueError("EC 启动圆的固定边界未收敛，无法生成平衡电流模板")
    total = {name: float(value) for name, value in solved["currents_A"].items()}
    delta = {name: total[name] - zero[name] for name in zero}

    # 当自由边界未收敛时，仍可用固定域的设计电流估计驱动壁涡流的磁链。
    # 每项是网格单元电流占 Ip 的份额，格式与 SE 归档一致，不作实测磁面输出。
    j = solved["J"]
    iz, ir = np.nonzero(j)
    fractions = np.column_stack([iz, ir, j[iz, ir] / j.sum()])
    if resonance:
        # 记录最终固定域 Jφ 的实际电流重心，不拿几何中心或理论共振半径代替。
        grid, _ = mesh(case)
        center = np.average(grid[iz, ir], axis=0, weights=j[iz, ir])
        resonance["centroid_m"] = center.tolist()
        resonance["centroidError_m"] = float(center[0] - resonance["R_res_m"])
    ref = {
        "plasma": plasma,
        "currents_A": delta,
        "seed_fixed": True,
        "source": f"{source} · 圆心 R={r:.3f} m，a={a:.3f} m，Ip={ip / 1000:g} kA。CS 保持零场电流。",
        "grid": case["grid"],
        "bounds": case["bounds"],
        "cell_fraction": fractions.tolist(),
    }
    diagnostics = {
        **resonance,
        "R0_m": r,
        "Z0_m": z,
        "a_m": a,
        "Ip_A": ip,
        "total_A": total,
        "fixedConverged": solved["converged"],
        "fixedSteps": len(solved["history"]),
        "fitType": solved["fitType"],
        "spread_Wb_rad": float(solved["spread_Wb_rad"]),
    }
    return ref, diagnostics


def polar_boundary(solved):
    """按相同极角采样两条限制器 LCFS，避免不同轮廓的起点和绕向使插值曲线扭转。"""
    x, y = (solved["boundary"] - solved["axis"]).T
    angle = np.arctan2(y, x)
    theta = np.linspace(0, 2 * np.pi, 160, endpoint=False)
    return np.column_stack(
        [
            np.interp(theta, angle, values, period=2 * np.pi)
            for values in solved["boundary"].T
        ]
    )


def transition_nodes(d, case, k, q, r, anchors, profiles):
    """从 EC 小电流磁面到限制器，补四个固定域解。输出拟合电流和涡流所需的 Jφ。

    中间目标只作为拟合条件，最终展示的磁面均由自由边界独立计算。
    PF9、PF10 保留原设计，防止固定域拟合把它们改为正电流。
    """
    initial = anchors.get("ecrh")
    final = anchors.get("limiter")
    if (
        not initial
        or not final
        or initial["type"] != "limiter"
        or final["type"] != "limiter"
    ):
        r["transitionNote"] = "缺少两端收敛的限制器参考，保留 SE 的单位 Ip 混合波形。"
        return []
    t = r["time_s"]
    start, end = r["ecWindow_s"]
    # 每个拟合点必须在实际电流采样轴上。短过渡的重复点只解一次。
    ids = np.unique([np.argmin(abs(t - ti)) for ti in np.linspace(start, end, 6)])
    if len(ids) < 3:
        return []
    small, large = polar_boundary(initial), polar_boundary(final)
    vessel = Polygon(d["limiter"]).buffer(1e-4)
    options = read("defaults")["fixed"]
    # 启动柱很窄时，各 PF 对小区域产生的磁通形状接近。若拟合触及额定电流，
    # 对整段一起增加偏离参考电流的惩罚，避免单个过渡点突然拉高相邻线圈的电流。
    options.update(factor=q.get("factor", 1), penalty=q.get("transition_penalty", 0.01))
    options["groups"] = [
        pair for pair in options["groups"] if not {"PF9", "PF10"}.intersection(pair)
    ]
    names = r["coilNames"]
    eq = r["equilibrium_A"]
    points = [eq[ids[0]]]
    density = [initial["J"] / initial["integral_A"]]
    for i in ids[1:-1]:
        fraction = (t[i] - start) / (end - start)
        curve = (1 - fraction) * small + fraction * large
        if not Polygon(curve).is_valid or not vessel.covers(Polygon(curve)):
            raise ValueError("EC 过渡边界超出限制器或自交，请改用 SE 单位 Ip 混合")
        seed = dict(zip(names, r["coilTraces_A"][i]))
        node = dict(case, plasma=profiles(i), boundary=curve, currents_A=seed)
        solved = fixed(d, node, k, options)
        if not solved["converged"]:
            raise ValueError(f"{t[i] * 1000:g} ms 的启动过渡固定域未收敛")
        if (
            q["timeline"].get("ec_reference") == "resonance"
            and "transition_penalty" not in q
        ):
            fitted = {name for pair in options["groups"] for name in pair}
            saturated = any(
                c["name"] in fitted
                and abs(solved["currents_A"][c["name"]]) >= c["max_A"] - 1e-6
                for c in d["coils"]
            )
            if saturated:
                r["transitionNote"] = (
                    "启动过渡拟合触及 PF 额定电流，已将过渡正则系数从 0.01 提至 0.05 后重新拟合。"
                )
                return transition_nodes(
                    d, case, k, dict(q, transition_penalty=0.05), r, anchors, profiles
                )
        points.append(
            np.array([solved["currents_A"][n] for n in names]) - r["zero_A"][i]
        )
        density.append(solved["J"] / solved["integral_A"])
    points.append(eq[ids[-1]])
    density.append(final["J"] / final["integral_A"])
    block = slice(ids[0], ids[-1] + 1)
    for col, values in enumerate(np.array(points).T):
        eq[block, col] = np.interp(t[block], t[ids], values)
    r["coilTraces_A"] = r["zero_A"] + eq
    r["transitionTimes_s"] = t[ids]
    return density
