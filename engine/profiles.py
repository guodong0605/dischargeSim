"""由 GS 解恢复 p′、FF′、极向比压及经过磁轴的径向电流密度剖面。

例 curves = source_profiles(case, result)，curves["betap"] 为无量纲极向比压。
适用于工作台 power 模型。归一化磁通 x=0 在磁轴，x=1 在边界。未收敛时返回 None。
"""

import numpy as np

from .geometry import mesh


def _next_weight(history, target):
    """在 [0, 1] 内用割线估计下次权重。跨过目标或遇到失败点后改为区间内搜索。"""
    valid = [(item["weight"], item["betap"] - target) for item in history if item["converged"]]
    if not valid:
        # 初值未收敛时先尝试中间值。失败解没有可用的 βp，不能参与割线计算。
        tried = {item["weight"] for item in history}
        for candidate in (min(target, 1.0), 0.5, 0.25, 0.75, 0.0, 1.0):
            if candidate not in tried:
                return candidate
        return None

    # 从误差最小的已收敛解出发。通常 βp 随压力项权重增加而上升。
    w, error = min(valid, key=lambda pair: abs(pair[1]))
    direction = 1 if error < 0 else -1
    limit = 1.0 if direction > 0 else 0.0
    other = None
    for item in history:
        gap = direction * (item["weight"] - w)
        if 0 < gap <= abs(limit - w):
            limit = item["weight"]
            other = item
    if abs(limit - w) < 1e-10:
        return None

    # 优先选相邻的有效解估算局部斜率。跨位形时远端斜率会把迭代拉回另一分支。
    # 只有一个点时用 βp(0)=0 估计首步，若当前 f=0 则以斜率 1 起步。
    neighbors = [(v, e) for v, e in valid if v != w and e != error]
    if neighbors:
        v, e = min(neighbors, key=lambda pair: abs(pair[0] - w))
    else:
        v, e = 0.0, -target
    slope = (e - error) / (v - w) if v != w else 1.0
    candidate = w - error / slope if slope > 0 else (w + limit) / 2
    if other is None:
        return float(np.clip(candidate, 0, 1))
    # 已接近目标时仍允许小步修正。只有割线越界或与试过的端点重合才退回二分。
    left, right = sorted((w, limit))
    if left + 1e-10 < candidate < right - 1e-10:
        return candidate
    if other["converged"]:
        opposite = other["betap"] - target
        if error * opposite < 0:
            return w - error * (limit - w) / (opposite - error)
    return (w + limit) / 2


def fit_betap(case, params, solve):
    """调节 fp_ratio 以满足目标极向比压。solve(trial) 每次都独立求解 GS。

    初值是当前工况的压力项权重。最多试六次，保留实际 βp 最接近目标的收敛解。
    betaFit.matched 标识目标是否达到，与单次 GS 的 converged 分开判断。
    """
    target = params["target_betap"]
    plasma = case["plasma"]
    profile = plasma["profile"]
    weight = profile["fp_ratio"]
    history = []
    best = None
    best_error = np.inf
    first_error = None
    for step in range(1, 7):
        if params.get("_progress"):
            params["_progress"](
                {
                    "kind": "beta",
                    "step": step,
                    "message": f"匹配 βp {target:.4g} · 第 {step}/6 次求解 · f = {weight:.5g}",
                }
            )
        trial = {**case, "plasma": {**plasma, "profile": {**profile, "fp_ratio": weight}}}
        row = {"weight": weight, "betap": None, "converged": False}
        history.append(row)
        try:
            result = solve(trial)
        except ValueError as exc:
            # 某一权重下可能找不到闭合磁面。已有收敛解时保留它，并缩小下一步范围。
            row["reason"] = str(exc)
            if first_error is None:
                first_error = exc
        else:
            result["profiles"] = source_profiles(trial, result)
            if best is None:
                best, selected = result, weight
            if result["converged"]:
                beta = result["profiles"]["betap"]
                if np.isfinite(beta) and beta >= 0:
                    row.update(betap=beta, converged=True)
                    error = abs(beta - target)
                    if error < best_error:
                        best, selected, best_error = result, weight, error
                    if best_error <= 0.001:
                        break
            else:
                row["reason"] = result.get("reason", "GS 未收敛")
        weight = _next_weight(history, target)
        if weight is None:
            break
    if best is None:
        raise first_error
    best["betaFit"] = {
        "target": target,
        "matched": best_error <= 0.001,
        "weight": selected,
        "history": history,
    }
    return best


def _pressure_integral(x, alpha, beta):
    """返回 ∫ₓ¹(1−s^α)^β ds 在磁轴和各网格点的值。这里的 β 是幂指数。

    按 SE 的做法从边界向内积累梯形面积。与浏览器预览共用 4096 个等宽区间，
    避免直接用绘图的 101 个点积分而低估尖峰剖面的轴压。
    """
    n = 4096
    nodes = np.linspace(0, 1, n + 1)
    values = (1 - nodes**alpha) ** beta
    trapezoids = (values[:-1] + values[1:]) / (2 * n)
    integral = np.zeros(n + 1)
    integral[:-1] = np.cumsum(trapezoids[::-1])[::-1]
    return integral[0], np.interp(x, nodes, integral)


def _radial_current(grid, z_axis, current, active, jp, jf):
    """在 Z=Z轴 处取一条水平线，按原始 R 网格输出三条电流密度曲线，单位 A/m²。"""
    # 磁轴往往落在两行之间。先将分项在 LCFS 之外置零，再对相邻两行按高度插值。
    z = grid[:, 0, 1]
    upper = np.clip(np.searchsorted(z, z_axis), 1, len(z) - 1)
    lower = upper - 1
    t = (z_axis - z[lower]) / (z[upper] - z[lower])

    def sample(values):
        return (1 - t) * values[lower] + t * values[upper]

    pressure = np.zeros_like(current)
    toroidal = np.zeros_like(current)
    pressure[active] = jp
    toroidal[active] = jf
    return {
        "r_m": grid[0, :, 0],
        "z_m": z_axis,
        "total_A_m2": sample(current),
        "pressure_A_m2": sample(pressure),
        "toroidal_A_m2": sample(toroidal),
    }


def source_profiles(case, result):
    """输入工况与已收敛的固定或自由边界解，按实际格点归一化并计算剖面及 βp。"""
    if not result["converged"]:
        return None
    p = case["plasma"]
    a = p["profile"]
    r0, weight = p["R0_m"], a["fp_ratio"]
    g, area = mesh(case)
    active = result["J"] != 0
    r = g[:, :, 0][active] / r0
    axis, edge = result["axisPsi"], result["edgePsi"]
    x = np.clip((result["psi"][active] - axis) / (edge - axis), 0, 1)

    def terms(x):
        return (
            weight * (1 - x ** a["alpha_p"]) ** a["beta_p"],
            (1 - weight) * (1 - x ** a["alpha_f"]) ** a["beta_f"],
        )

    pressure, toroidal = terms(x)
    # Jφ = C [ (R/R₀) P + (R₀/R) T ]，积分后须恰好等于本工况 Ip。
    pressure_at_cells = pressure * r
    toroidal_at_cells = toroidal / r
    shape = pressure_at_cells + toroidal_at_cells
    amplitude = p["Ip_A"] / (area * shape.sum())
    # SE_cal_qpj.m 以 p边=0 为基准。ψ 已为 Wb/rad，无需再乘 2π。
    # Ip 反向时 C 与 ψ轴−ψ边同时变号，二者的乘积仍给出正的压强。
    at_axis, at_cells = _pressure_integral(x, a["alpha_p"], a["beta_p"])
    pressure_scale = (axis - edge) * amplitude * weight / r0
    # dV = 2πR dR dZ。均匀网格中 2π、格点面积和参考半径 R₀ 在平均值中约掉。
    mean_pressure = pressure_scale * np.average(at_cells, weights=r)
    # SE_sets.m 和 SE_cal_betali.m 使用 LCFS 的极向周长。无论首尾是否重复，
    # 都要包含最后一段，打击点、分离面外支和绕装置一周的环向长度不计入。
    boundary = np.asarray(result["boundary"])
    perimeter = np.linalg.norm(boundary - np.roll(boundary, 1, axis=0), axis=1).sum()
    # 电流重心按极向截面的 Jφ dR dZ 加权。与压强的体积平均不同，这里没有额外的 R。
    centroid = np.average(g[active], axis=0, weights=result["J"][active])
    center_r = (boundary[:, 0].min() + boundary[:, 0].max()) / 2
    mu0 = 4 * np.pi * 1e-7
    bp = mu0 * abs(p["Ip_A"]) / perimeter
    radial = _radial_current(
        g,
        result["axis"][1],
        result["J"],
        active,
        amplitude * pressure_at_cells,
        amplitude * toroidal_at_cells,
    )
    u = np.linspace(0, 1, 101)
    pressure, toroidal = terms(u)
    return {
        "betap": 2 * mu0 * mean_pressure / bp**2,
        "currentCentroid_m": centroid,
        "lcfsCenterR_m": center_r,
        "axisShift_m": result["axis"][0] - center_r,
        "meanPressure_Pa": mean_pressure,
        "axisPressure_Pa": pressure_scale * at_axis,
        "perimeter_m": perimeter,
        "edgePoloidal_T": bp,
        "radial": radial,
        "psiN": u,
        "pPrime_Pa_per_Wb_rad": amplitude * pressure / r0,
        "FFPrime_T2m2_per_Wb_rad": mu0 * r0 * amplitude * toroidal,
        "amplitude_A_m2": amplitude,
        "IpPressure_A": amplitude * area * pressure_at_cells.sum(),
        "IpToroidal_A": amplitude * area * (shape - pressure_at_cells).sum(),
        "relativeJError": np.linalg.norm(result["J"][active] - amplitude * shape)
        / np.linalg.norm(result["J"][active]),
    }
