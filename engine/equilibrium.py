"""平衡与线圈设计。示例 free(machine,case,Kernel(),{})。ψ 为 Wb/rad，Jφ 为 A/m²。
同一组外场格林函数用于拟合 LCFS 和零场。通过独立自由边界回代才能检验设计位形。
"""

from functools import lru_cache

import numpy as np
from scipy import sparse
from scipy.optimize import lsq_linear

from .core import Kernel
from .field_views import flux_layers, inner_levels, null_maps
from .geometry import coils, contours, filament, mesh
from .targets import build_boundary, iteration_frame
from .topology import Topology


class PlasmaFlux:
    """固定矩形上构造 Δ* 的五点差分和外边界格林矩阵。每轮只更新源项和边界值。"""

    def __init__(self, g, area, k):
        nz, nr = g.shape[:2]
        dr, dz = g[1, 1] - g[0, 0]
        indices = np.arange(nr * nz).reshape(nz, nr)
        ids = indices[1:-1, 1:-1].ravel()
        edge = np.setdiff1d(indices, ids)
        r = g.reshape(-1, 2)[ids, 0]
        self.rhs = -4e-7 * np.pi * r
        diags = [
            np.full_like(r, -2 / dr**2 - 2 / dz**2),
            (1 + dr / (2 * r)) / dr**2,
            (1 - dr / (2 * r)) / dr**2,
            np.full_like(r, 1 / dz**2),
            np.full_like(r, 1 / dz**2),
        ]
        A = sparse.coo_matrix(
            (
                np.concatenate(diags),
                (np.tile(ids, 5), np.concatenate([ids, ids - 1, ids + 1, ids - nr, ids + nr])),
            ),
            shape=(nr * nz, nr * nz),
        ).tocsr()
        self.A = A[ids]
        self.solve = sparse.linalg.splu(self.A[:, ids].tocsc()).solve
        self.side = self.A[:, edge]
        self.ids, self.edge = ids, edge
        n, m = len(edge), len(ids)
        src = np.column_stack([g.reshape(-1, 2)[ids], np.full(m, area), np.full(m, 0.23 * min(dr, dz))])
        start = 2 * n + 4 * m
        self.G = k.call("transfer", [g.reshape(-1, 2)[edge], src], start + n * m, start, n, m).reshape(
            n, m
        )

    def field(self, J):
        I = J.ravel()[self.ids]
        out = np.empty(J.size)
        out[self.edge] = self.G @ I
        out[self.ids] = self.solve(self.rhs * I - self.side @ out[self.edge])
        return out.reshape(J.shape)

    def residual(self, field, J, span, *, solved=None):
        """核对当前磁通是否对应当前电流。若本轮已算出线性解，直接复用它的格林边界值。"""
        I = J.ravel()[self.ids]
        target = self.rhs * I
        inside = np.linalg.norm(self.A @ field.ravel() - target) / np.linalg.norm(target)
        boundary = self.G @ I if solved is None else solved.ravel()[self.edge]
        edge = np.sqrt(np.mean((field.ravel()[self.edge] - boundary) ** 2)) / span
        return inside, edge


@lru_cache(maxsize=1)
def grid_operator(size, bounds):
    """同一矩形网格共用差分矩阵、LU 分解和外边界格林矩阵。只保留最近的一套。
    不保存线圈电流、等离子体剖面或迭代状态。临时 Wasm 实例在建矩阵后即可释放。
    """
    grid, area = mesh({"grid": size, "bounds": bounds})
    kernel = Kernel()
    try:
        return PlasmaFlux(grid, area, kernel)
    finally:
        kernel.store.close()


def profile(g, area, p, psi, info, mask):
    """两项权重分别对应 R p′ 与 FF′/(μ₀R)。归一化保证总电流为指定 Ip。"""
    x = np.clip((psi - info["axisPsi"]) / (info["edgePsi"] - info["axisPsi"]), 0, 1)
    a = p["profile"]
    f = a["fp_ratio"]
    r = g[:, :, 0] / p["R0_m"]
    shape = mask * (
        f * r * (1 - x ** a["alpha_p"]) ** a["beta_p"]
        + (1 - f) / r * (1 - x ** a["alpha_f"]) ** a["beta_f"]
    )
    if shape.sum() <= 0:
        raise ValueError("主磁岛内没有有效电流网格")
    return shape * p["Ip_A"] / (shape.sum() * area)


def _mix_flux(recent, psi, defect):
    """用最近六轮的磁通残差作 Anderson 混合，返回候选 ψ（Wb/rad）。

    自由边界长截面存在垂直位移不稳定。仅把普通 Picard 步长减小，有时仍会向上或
    向下漂移。这里求和为 1 的一组系数，让各轮残差的线性组合尽量小。输入只有场
    和方程残差，不引入目标边界或额外的稳定线圈电流。
    """
    recent.append((psi, defect))
    del recent[:-6]
    residuals = np.array([r.ravel() for _, r in recent])
    gram = residuals @ residuals.T
    # 相邻两步非常接近时 Gram 矩阵会病态。小的对角项只用于求混合系数。
    penalty = max(1e-25, 1e-7 * np.trace(gram))
    w = np.linalg.solve(gram + penalty * np.eye(len(gram)), np.ones(len(gram)))
    w /= w.sum()
    trial = sum(c * (field + 0.6 * r) for c, (field, r) in zip(w, recent))
    if np.linalg.norm(trial - psi) > 8 * np.linalg.norm(defect):
        recent.clear()
        return psi + 0.3 * defect
    return trial


@lru_cache(maxsize=32)
def _unit_coil_psi(size, bounds, filaments):
    """按 1 A 计算一只线圈的网格磁通。缓存键含坐标、匝数及细分后的所有细丝。

    连续帧只需重做电流加权。未通电线圈不建缓存，不保存时间序列或用户的工况电流。
    """
    grid, _ = mesh({"grid": size, "bounds": bounds})
    source = np.frombuffer(filaments, dtype=np.float64).reshape(-1, 4)
    kernel = Kernel()
    try:
        field = kernel.rings(grid.reshape(-1, 2), source)
        return field[:, 2].reshape(grid.shape[:2]).copy()
    finally:
        kernel.store.close()


def free(d, case, k, q, *, previous=None, wall_psi=None):
    """给定线圈电流求自由边界，返回磁面、Jφ、迭代历史及可选的目标边界误差。

    连续帧示例 result = free(d, case, k, {"compact": True}, previous=last, wall_psi=wall)。
    previous 为同网格上一收敛解。wall_psi 是当前帧真空室电流产生的磁通增量，
    形状为 (nz, nr)，单位 Wb/rad。compact 跳过绘图轮廓，仍返回 ψ、J 和收敛诊断。
    默认在出现 X 点或 Picard 停滞时加速。可用参数 accelerate=False 对照普通松弛。
    compare_target 只在迭代结束后比较 LCFS 和同一 ψN 的内磁面，不参与初值、拓扑或收敛判断。
    """
    g, area = mesh(case)
    p = case["plasma"]
    size, bounds = tuple(case["grid"]), tuple(case["bounds"])
    compact = q.get("compact", False)
    factor = q.get("factor", 1)
    if compact:
        vac = np.zeros(g.shape[:2])
        for coil in d["coils"]:
            amps = case["currents_A"][coil["name"]]
            if amps != 0:
                unit = filament(coil, factor).astype(np.float64, copy=False)
                vac += amps * _unit_coil_psi(size, bounds, unit.tobytes())
    else:
        sources = coils(d, case["currents_A"], factor)
        vac = k.rings(g.reshape(-1, 2), sources)[:, 2].reshape(g.shape[:2])
    if wall_psi is not None:
        wall = np.asarray(wall_psi, dtype=float)
        if wall.shape != vac.shape or not np.isfinite(wall).all():
            raise ValueError("涡流磁通须与 (nz, nr) 网格一致且全部为有限值，单位 Wb/rad")
        # 该帧的涡流场和 PF 场共同构成外场。迭代只更新等离子体的自场。
        vac = vac + wall
    top = Topology(g, d["limiter"], refine_x=True)
    op = grid_operator(size, bounds)
    if previous is None:
        y = (g[:, :, 1] - p["Z0_m"]) / (p["a_m"] * p["kappa"])
        x = (g[:, :, 0] - p["R0_m"]) / p["a_m"] + p["delta"] * y**2
        seed = np.maximum(0, 1 - x * x - y * y) * top.inside
        hint = [p["R0_m"], p["Z0_m"]]
    else:
        # 上一帧总 ψ 含当时的 PF 和涡流场，不能直接缩放。只传递电流密度形状和
        # 寻轴起点，按本帧 Ip 重新归一化后计算自场，不修改上一帧的数组。
        if not previous["converged"]:
            raise ValueError("上一帧未收敛，不能作为自由边界初值")
        seed = np.asarray(previous["J"], dtype=float)
        if seed.shape != vac.shape or tuple(previous.get("bounds", bounds)) != bounds:
            raise ValueError("前后两帧的自由边界网格或计算范围不同")
        hint = previous["axis"]
    integral = area * seed.sum()
    if not np.isfinite(integral) or integral == 0:
        raise ValueError("初始电流区域与限制器无交集")
    psi = vac + op.field(seed * p["Ip_A"] / integral)

    def update(field, axis):
        info, mask = top.trace(field, axis, np.sign(p["Ip_A"]), 1.5 * p["a_m"])
        return info, profile(g, area, p, field, info, mask)

    info, J = update(psi, hint)
    frames = []
    history, omega, previous_gs = [], 0.3, np.inf
    passed, reason = False, "达到迭代上限"
    recent = []
    accelerate = q.get("accelerate", previous is not None)
    automatic = "accelerate" not in q
    method = "picard"
    defect = vac + op.field(J) - psi
    for _ in range(q.get("steps", 160)):
        if automatic and info["type"] != "limiter":
            accelerate = True
        if accelerate:
            method = "anderson"
            trial = _mix_flux(recent, psi, defect)
        else:
            trial = psi + omega * defect
        # 加速步可能越过闭合磁面的存在范围。退回至普通松弛再试，
        # 未通过拓扑跟踪的尝试不记入迭代历史，也不沿用旧电流密度。
        for retry in range(4):
            try:
                new, current = update(trial, info["axis"])
                break
            except ValueError as exc:
                recent.clear()
                trial = psi + (0.25 / 2**retry) * defect
                if retry == 3:
                    reason = str(exc)
        else:
            break
        span = abs(new["axisPsi"] - new["edgePsi"])
        step = np.sqrt(np.mean((trial - psi) ** 2)) / span
        dj = np.linalg.norm(current - J) / np.linalg.norm(current)
        solved = op.field(current)
        gs, b = op.residual(trial - vac, current, span, solved=solved)
        history.append([step, dj, gs, b])
        psi, J, info = trial, current, new
        defect = vac + solved - psi
        if q.get("trace") and (len(history) - 1) % max(1, (q.get("steps", 160) + 159) // 160) == 0:
            frame = iteration_frame(g, len(history), psi, info, gs)
            frame["layers"] = flux_layers(g, psi, info, d["limiter"], preview=True)
            frames.append(frame)
            if q.get("_progress"):
                q["_progress"](frames[-1])
        # 混合系数可能令相邻两步几乎相等。再将本轮 Jφ 代回全域算子检查真实残差。
        residual = np.sqrt(np.mean(defect**2)) / span
        if (
            max(step, dj, b, residual) < 1e-5
            and gs < (1e-4 if accelerate else 1e-3)
            and info["type"] != "unresolved"
        ):
            passed, reason = True, "四项误差与边界几何均通过"
            break
        if automatic and len(history) >= 6 and gs >= previous_gs:
            accelerate = True
        omega = max(0.03, 0.7 * omega) if gs > previous_gs * 1.05 else min(0.6, 1.03 * omega)
        previous_gs = gs
    levels = info["axisPsi"] + inner_levels() * (info["edgePsi"] - info["axisPsi"])
    layers = None if compact else flux_layers(g, psi, info, d["limiter"])
    comparison = {}
    if q.get("compare_target"):
        from .reference import boundary_error, surface_errors

        comparison["target"] = case["boundary"]
        if passed:
            comparison["difference"] = boundary_error(info["boundary"], case["boundary"])
            if layers and q.get("target_surfaces"):
                comparison["surfaceErrors"] = surface_errors(layers, q["target_surfaces"])
    return dict(
        **info,
        **comparison,
        grid=list(size),
        bounds=list(bounds),
        converged=passed,
        reason=reason,
        iterationMethod=method,
        fixedPointResidual=np.sqrt(np.mean(defect**2)) / abs(info["axisPsi"] - info["edgePsi"]),
        history=history,
        frames=frames,
        integral_A=J.sum() * area,
        psi=psi,
        J=J,
        lines=[] if compact else contours(g, psi, levels),
        layers=layers,
    )


def fit(
    d,
    k,
    points,
    background,
    reference,
    groups,
    factor,
    penalty,
    minimum=0,
    maximum=np.inf,
    weights=None,
    x_constraints=None,
):
    """减去各列均值，消去未知常数磁通。共用一列的线圈电流相等。只对违反最小电流的变量分支。"""
    table = {c["name"]: c for c in d["coils"]}
    G = {name: k.rings(points, filament(c, factor))[:, 2] for name, c in table.items()}
    used = [name for group in groups for name in group]
    if any(not gr for gr in groups) or len(used) != len(set(used)) or not set(used) <= set(table):
        raise ValueError("可调线圈组为空、重名或不存在")
    base = background + sum(G[c] * reference[c] for c in table if c not in used)
    if not groups:
        return reference.copy(), base
    scale = np.array([min(maximum, *[table[c]["max_A"] for c in gr]) for gr in groups])
    if min(scale) <= minimum:
        raise ValueError("启用线圈的有效上限应高于最小电流，请核对装置额定值")
    mat = np.column_stack([sum(G[c] for c in gr) for gr in groups]) * scale
    # 消去共同边界磁通时同样使用权重。乘 sqrt(w) 表示最小化 Σ w_i Δψ_i²。
    w = np.ones(len(points)) if weights is None else np.asarray(weights)
    A = (mat - np.average(mat, axis=0, weights=w)) * np.sqrt(w[:, None])
    y = (np.average(base, weights=w) - base) * np.sqrt(w)
    if x_constraints:
        xpts, source, importance = x_constraints
        # R·B 是 ψ 的空间导数。乘 0.1 m 将 X 点场残差转换到磁通量纲。
        scale_x = (0.1 * xpts[:, 0] * np.sqrt(importance))[:, None]
        fields = {n: k.rings(xpts, filament(c, factor))[:, :2] for n, c in table.items()}
        bx = k.rings(xpts, source)[:, :2] + sum(fields[n] * reference[n] for n in table if n not in used)
        ax = np.column_stack([(sum(fields[n] for n in gr) * scale_x).ravel() for gr in groups]) * scale
        A = np.vstack([A, ax])
        y = np.r_[y, (-bx * scale_x).ravel()]
    ref = np.array([np.mean([reference[c] for c in gr]) for gr in groups]) / scale
    reg = penalty * np.linalg.norm(A)
    lhs = np.vstack([A, reg * np.eye(len(groups))])
    rhs = np.r_[y, reg * ref]
    best = None
    # 先放宽 |I| 下限。若某个解落在禁区，分别搜索该线圈的正、负支。
    # 父节点的最小残差是子节点的下界，已有更优可行解时无需再细分。
    lower = minimum / scale
    stack = [(-np.ones(len(groups)), np.ones(len(groups)))]
    while stack:
        lo, hi = stack.pop()
        res = lsq_linear(lhs, rhs, bounds=(lo, hi), method="bvls", tol=1e-13)
        if not res.success or (best is not None and res.cost >= best.cost):
            continue
        gap = lower - abs(res.x)
        idx = np.argmax(gap)
        if gap[idx] <= 1e-12:
            best = res
            continue
        pos, neg = lo.copy(), hi.copy()
        pos[idx], neg[idx] = lower[idx], -lower[idx]
        stack.extend([(pos, hi), (lo, neg)])
    if best is None:
        raise ValueError("电流约束下的最小二乘求解失败")
    current = reference.copy()
    for gr, i in zip(groups, best.x * scale):
        current.update(dict.fromkeys(gr, i))
    return current, base + mat @ best.x


def fixed(d, case, k, q):
    """固定域内求解后，沿目标边界等弧长取点拟合外场。分开报告 GS 收敛和边界误差。"""
    targets = []
    if q.get("controls"):
        curve, targets = build_boundary(d, q["controls"])
        case = {**case, "boundary": curve}
    result = k.fixed(case, q.get("steps", 160), q.get("trace", False))
    g, area = mesh(case)
    frames = []
    for row in result.pop("snapshots"):
        info = {"axis": row[1:3], "axisPsi": row[3], "edgePsi": 0}
        frames.append(
            iteration_frame(
                g, row[0], row[4:].reshape(g.shape[:2]), info, result["history"][int(row[0]) - 1, 2]
            )
        )
        if q.get("_progress"):
            q["_progress"]({**frames[-1], "boundary": case["boundary"]})
    result.update(frames=frames, controls=targets)
    j = result["J"]
    mask = j != 0
    src = np.column_stack([g[mask], j[mask] * area, np.full(mask.sum(), 0.23 * min(g[1, 1] - g[0, 0]))])
    poly = np.array(case["boundary"])
    poly = np.vstack([poly, poly[0]])
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(poly, axis=0), axis=1))]
    points = np.column_stack(
        [np.interp(np.linspace(0, arc[-1], 160, endpoint=False), arc, v) for v in poly.T]
    )
    weights = np.ones(len(points))
    x_constraints = None
    if targets:
        # 等弧长基准点保证整条 LCFS 参与拟合，指定点在此基础上单独加权。
        xy = np.array([[v["r"], v["z"]] for v in targets])
        importance = np.array([v["weight"] for v in targets])
        # 主 X 点既在分离面上，又要求 Br、Bz 为零。次级 X 点允许位于另一磁面，
        # 只约束 Br、Bz。后面仍按原顺序对所有目标点计算磁通差，供用户核对。
        isoflux = [i for i, v in enumerate(targets) if v["kind"] != "secondary"]
        points = np.vstack([points, xy[isoflux]])
        weights = np.r_[weights, importance[isoflux]]
        ix = [i for i, v in enumerate(targets) if v["kind"] in ("x", "secondary")]
        if ix:
            x_constraints = xy[ix], src, importance[ix]
    background = k.rings(points, src)[:, 2]
    current, levels = fit(
        d,
        k,
        points,
        background,
        case["currents_A"],
        [[name] for group in q["groups"] for name in group] if q.get("independent") else q["groups"],
        q.get("factor", 1),
        q.get("penalty", 0.002),
        weights=weights,
        x_constraints=x_constraints,
    )
    driven = coils(d, current, q.get("factor", 1))
    edge = np.average(levels, weights=weights)
    if targets:
        measured = k.rings(xy, np.vstack([src, driven]))
        for v, (br, bz, psi) in zip(targets, measured):
            v.update(Br_T=br, Bz_T=bz, delta_Wb_rad=psi - edge)
    # 固定域只给出目标边界内部的 ψ。先将 Jφ 和拟合得到的 PF 电流叠加，
    # 再以全域磁通识别 X 点和开放分支。目标位置不能直接当成求解得到的 X 点。
    vacuum = k.rings(g.reshape(-1, 2), driven).reshape(*g.shape[:2], 3)
    total = grid_operator(tuple(case["grid"]), tuple(case["bounds"])).field(j) + vacuum[:, :, 2]
    dz, dr = np.gradient(total, g[:, 0, 1], g[0, :, 0])
    result.update(
        field=np.dstack([-dz / g[:, :, 0], dr / g[:, :, 0], total]),
        fieldColumns=["Br_T", "Bz_T", "psi_Wb_rad"],
    )
    try:
        info, _ = Topology(g, d["limiter"], refine_x=True).trace(
            total, result["axis"], np.sign(j.sum()), 1.5 * case["plasma"]["a_m"]
        )
        result["fitType"] = info["type"]
    except ValueError:
        idx = np.unravel_index(np.argmin(np.linalg.norm(g - result["axis"], axis=2)), total.shape)
        info = {"axis": result["axis"], "axisPsi": total[idx], "edgePsi": edge, "xpoints": []}
        result["fitType"] = "unresolved"
    result["xpoints"] = info["xpoints"]
    result["layers"] = flux_layers(g, total, info, d["limiter"], fixed_core=result)
    if targets:
        result["fittedLines"] = contours(g, total, [edge])
    result.update(
        currents_A=current,
        spread_Wb_rad=np.ptp(levels),
        boundary=poly,
        lines=result["layers"]["closed"] if result["layers"] else [],
    )
    return result


def null_groups(d, q):
    """由启用名单生成独立电源组。成对约束要求两路同时启用，固定电流不参与拟合。"""
    if "groups" in q:  # 兼容原有显式分组请求
        return q["groups"], q["fixed_A"]
    enabled = set(q["enabled"])
    if not enabled or not enabled <= {c["name"] for c in d["coils"]}:
        raise ValueError("请至少启用一个有效线圈")
    fixed = {k: v for k, v in q["fixed_A"].items() if k in enabled}
    free = enabled - fixed.keys()
    groups = []
    if q["symmetric"]:
        for pair in q["pairs"]:
            if free.intersection(pair):
                if not set(pair) <= free:
                    raise ValueError("对称线圈须同时启用 " + " = ".join(pair))
                groups.append(pair)
                free.difference_update(pair)
    groups.extend([[c["name"]] for c in d["coils"] if c["name"] in free])
    return groups, fixed


def nullfield(d, case, k, q):
    """在矩形四边拟合相等的磁通，再用独立的 41×41 点检查残余极向场。"""
    center = np.array(q["center"])
    half = np.array([q["width_m"], q["height_m"]]) / 2
    corners = center + np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * half
    # 各边按长度分配采样点，每个角只计一次。
    edges = []
    for a, b in zip(corners, np.roll(corners, -1, axis=0)):
        count = max(2, round(24 * np.linalg.norm(b - a) / half.sum()))
        edges.append(np.linspace(a, b, count, endpoint=False))
    points = np.vstack(edges)
    groups, fixed = null_groups(d, q)
    factor = q.get("factor", 1)
    reference = {c["name"]: fixed.get(c["name"], 0) for c in d["coils"]}
    current, psi = fit(
        d,
        k,
        points,
        np.zeros(len(points)),
        reference,
        groups,
        factor,
        q.get("penalty", 0),
        q["min_A"],
        q["max_A"],
    )
    src = coils(d, current, factor)
    g, _ = mesh(case)
    v = k.rings(g.reshape(-1, 2), src).reshape(*g.shape[:2], 3)
    local = np.stack(np.meshgrid(*[np.linspace(-h, h, 41) for h in half]), -1)
    local_grid = center + local
    b = k.rings(local_grid.reshape(-1, 2), src)
    bp = np.linalg.norm(b[:, :2], axis=1)
    return {
        "currents_A": current,
        "groups": groups,
        "spread_Wb_rad": np.ptp(psi),
        "maps": null_maps(g, v, local_grid, b.reshape(41, 41, 3), q["range_G"], q["bp_range_G"]),
        "rms_T": np.sqrt(np.mean(bp**2)),
        "peak_T": bp.max(),
        "boundary": np.vstack([corners, corners[0]]),
        "field": v,
        "lines": contours(
            g, v[:, :, 1], np.r_[-0.05, -0.02, -0.01, -0.005, -0.001, 0, 0.001, 0.005, 0.01, 0.02, 0.05]
        ),
    }
