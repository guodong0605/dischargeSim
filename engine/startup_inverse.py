"""EXL-50U 启动期的二维涡流模态联合反演，参考 Shousha 等 NF 65 (2025) 116009 §3.3–3.4。

输入为实测 Ip、CS/PF、磁测量和代理模型。
输出含电流分布、涡流模态改变量和分阶段残差。只有全网格 GS 复核通过才输出 LCFS。
保留全阶代理作为先验，不需要 EFIT 电流历史。未使用 LTX-β 分段壳、三维场或抗磁约束。
"""

import numpy as np

from .geometry import signal as response
from .measurement import report
from .shots import strip, wall_mesh
from .startup_step import FluxTangent


def wall_basis(machine, model, data, q, kernel, grid, wall_psi):
    """模态按各段绝对电流之和 1 kA 归一。返回段电流、诊断响应、磁通和衰减时间。"""
    ids = np.asarray(q.get("startup_modes", [1, 2, 3]))
    if (
        ids.ndim != 1
        or ids.dtype.kind not in "iu"
        or not 1 <= len(ids) <= 6
        or len(set(ids)) != len(ids)
        or ids.min() < 1
        or ids.max() > len(model["tau_s"])
    ):
        raise ValueError("请提供 1 至 6 个不重复的有效涡流模态序号，从 1 开始")
    v = np.asarray(model["toWall"])[:, ids - 1]
    v = v * (1000 / abs(v).sum(axis=0))
    if data["remapped"]:
        _, _, transfer = wall_mesh(machine, model, q.get("segment_m", q.get("wall_length_m", 0.1)))
        v = transfer @ v
    field, signals = [], []
    for mode in v.T:
        src = np.vstack([strip(cell, a) for cell, a in zip(data["cells"], mode)])
        if wall_psi:
            field.append(wall_psi(mode))
        else:
            field.append(kernel.rings(grid.reshape(-1, 2), src)[:, 2].reshape(grid.shape[:2]))
        signals.append(response(machine, kernel, src, q.get("probe_n", 3)))
    return ids, v, np.array(signals).T, np.array(field), np.array(model["tau_s"])[ids - 1]


def background(data, model, i, direct, signal, sigma, q):
    """用低 Ip 时间窗的残差估计通道系统误差。仅在显式选择 cs 时才作背景修正。"""
    style = q.get("startup_background", "weight")
    if style == "none":
        return np.zeros_like(sigma), np.ones_like(sigma)
    low, high = q.get("startup_window_ms", [-105, -85])
    t = data["t"][: i + 1] * 1000
    pick = (t >= low - 1e-6) & (t <= high + 1e-6)
    if pick.sum() < 3 or high >= t[-1] or np.median(abs(data["ip"][: i + 1][pick])) > q["min_ip_A"]:
        raise ValueError("请选择早于目标帧、有至少三次采样且实测 |Ip| 中位数低于起算值的背景窗")
    j = model["coilNames"].index("CS")
    ref = np.median(data["Ic"][: i + 1, j][pick])
    if abs(ref) < 1000:
        raise ValueError("背景窗 CS 小于 1 kA，不适合按 CS 缩放。可选不使用背景窗。")
    residual = data["Y"][: i + 1][pick] - direct[pick] - signal[pick]
    # 这只是以 CS 为主的通电背景假设，并不把低 Ip 当作真空。
    template = np.nan_to_num(np.median(residual, axis=0)) * data["Ic"][i, j] / ref
    if style == "weight":
        return np.zeros_like(sigma), 1 / np.hypot(1, template / sigma)
    if style == "cs":
        return template, 1 / np.hypot(1, 0.25 * template / sigma)
    raise ValueError("未知启动背景选项")


def joint_fit(A, W, y, prior, penalty, smooth, weights):
    """消去有正负号的模态幅值后，拟合非负、和为 1 的电流份额。prior 为修正尺度 kA。"""
    n = W.shape[1]
    matrix = np.vstack([W, np.eye(n) / prior])
    plasma = np.vstack([A, np.zeros((n, A.shape[1]))])
    observations = np.r_[y, np.zeros(n)]
    project = np.linalg.solve(matrix.T @ matrix, matrix.T)
    fractions = weights(
        plasma - matrix @ (project @ plasma),
        observations - matrix @ (project @ observations),
        penalty,
        smooth,
    )
    return fractions, project @ (observations - plasma @ fractions)


def solve(
    machine,
    model,
    data,
    i,
    direct,
    signal,
    wall,
    obs,
    train,
    sigma,
    top,
    op,
    kernel,
    H,
    vac,
    area,
    blobs,
    smooth,
    q,
    weights,
    wall_psi,
):
    """给定本帧外场和诊断格林矩阵，联合拟合等离子体与涡流。留出通道不参与求解。"""
    ip = float(data["ip"][i])
    domain = top.inside
    points = top.grid[domain]
    ids, V, S, mode_psi, tau = wall_basis(machine, model, data, q, kernel, top.grid, wall_psi)
    offset, quality = background(data, model, i, direct, signal, sigma, q)
    y = (obs - direct[i] - signal[i] - offset) / sigma
    H = H / sigma[:, None]
    D = S / sigma[:, None]
    prior = q.get("startup_prior_kA", 8.0)
    if not np.isfinite(prior) or prior <= 0:
        raise ValueError("模态修正尺度须为正数，单位 kA")
    # 先做磁测量反演，在真实测量空间迭代降权。保留这一步作为 GS 失败时的独立结果。
    design = (H @ blobs) * ip
    sw = quality.copy()
    cutoff = q.get("robust_scale", 0)
    for step in range(4):
        a = sw[train]
        x, amp = joint_fit(
            design[train] * a[:, None],
            D[train] * a[:, None],
            y[train] * a,
            prior,
            q["smoothing"],
            smooth,
            weights,
        )
        if step < 3 and cutoff:
            residual = design @ x + D @ amp - y
            sw[train] = quality[train] / np.hypot(1, quality[train] * residual[train] / cutoff)
    sw[~train] = 0
    initial = np.zeros_like(vac)
    initial[domain] = (blobs @ x) * ip / area
    centroid = points.T @ (initial[domain] * area) / ip
    history = []
    stages = []
    weak = abs(ip) < q["min_ip_A"]
    reason = "低电流磁测核对，未判定闭合磁面" if weak else "联合反演达到迭代上限"
    start = (initial, amp, centroid)
    tangent = None if weak else FluxTangent(top.grid, kernel)

    def total(J, amps):
        return vac + np.tensordot(amps, mode_psi, axes=1) + op.field(J)

    def fit_stage(seed, powers, flux_only, budget):
        """固定形状预解或全诊断拟合。阻尼项限制一步电流变化，不放宽 GS 判据。"""
        nonlocal reason
        J, amps, hint = seed
        field = total(J, amps)
        use = train.copy()
        if flux_only:
            use[: len(machine["probes"])] = False
        scale = sw[use]
        coeff = np.ones(2 * len(powers)) / (2 * len(powers))
        for step in range(budget):
            if step % 10 == 0:
                name = "磁通环预解" if flux_only else "联合拟合"
                report(q.get("_progress"), f"启动反演 · {name} 第 {step + 1} 轮")
            info, mask = top.trace(field, hint, np.sign(ip), q["search_m"])
            hint = info["axis"]
            span = abs(info["axisPsi"] - info["edgePsi"])
            active = mask & ((field - info["edgePsi"]) * ip > 0)
            if active.sum() < 8:
                raise ValueError("闭合区域可用网格过少")
            loc = active[domain]
            B, P, W = tangent.response(top, field, info, active, J * area, mode_psi, powers, coeff)
            # 从相对当前幅值的增量改写成拟合绝对幅值。各剖面系数之和为 1。
            P -= (W @ amps)[:, None]
            local = H[use][:, loc]
            damping = 5 / np.linalg.norm(J * area)
            A = np.vstack([(local @ P) * scale[:, None], P * damping])
            E = np.vstack([(local @ W + D[use]) * scale[:, None], W * damping])
            target = np.r_[y[use] * scale, J[active] * area * damping]
            if flux_only:
                # 启动时只靠磁通环很难定垂直位置。用磁测初解的重心作 5 cm 软约束。
                center = points[loc].T / ip / 0.05
                A = np.vstack([A, center @ P])
                E = np.vstack([E, center @ W])
                target = np.r_[target, centroid / 0.05]
            coeff1, amps1 = joint_fit(
                A, E, target, prior, 0.25 * q["ridge"], np.eye(len(coeff)), weights
            )
            # 线性预测只用于更新。最终面积积分和残差都用原始网格上的非线性源项重算。
            trial = np.zeros_like(J)
            trial[active] = (P @ coeff1 + W @ amps1) / area
            source = np.zeros_like(J)
            source[active] = (B @ coeff1) / area
            external = vac + np.tensordot(amps, mode_psi, axes=1)
            solved = op.field(source)
            gs, edge = op.residual(field - external, source, span, solved=solved)
            change = np.sqrt(np.mean((solved + external - field) ** 2)) / span
            dj = np.linalg.norm(source - J) / np.linalg.norm(source)
            movement = np.linalg.norm(trial - J) / np.linalg.norm(source)
            history.append([change, dj, gs, edge])
            if (
                max(change, dj, edge) < 1e-4
                and gs < 1e-3
                and movement < 3e-4
                and np.linalg.norm(amps1 - amps) < 0.02
                and info["type"] != "unresolved"
            ):
                return source, amps, hint, field, info, coeff1
            fraction = min(0.55, 0.35 / max(movement, 1e-12))
            J = J + fraction * (trial - J)
            amps = amps + fraction * (amps1 - amps)
            coeff = coeff + fraction * (coeff1 - coeff)
            field = total(J, amps)
        reason = "联合反演达到迭代上限"
        return None

    answer = None
    if not weak:
        top.refine_x = True
        seed = start
        for first in (True, False):
            before = len(history)
            budget = min(32, q["steps"] // 3) if first else q["steps"] - before
            if first and (not budget or train[len(machine["probes"]) :].sum() < 4):
                continue
            try:
                answer = fit_stage(seed, (4.0,) if first else (1.0, 2.0, 4.0), first, budget)
            except (ValueError, np.linalg.LinAlgError) as err:
                answer = None
                reason = str(err)
            stages.append(
                {
                    "stage": "flux" if first else "joint",
                    "steps": len(history) - before,
                    "converged": answer is not None,
                }
            )
            if first and answer is not None:
                seed = answer[:3]
    if answer is not None:
        J, amp, _, field, info, coeff = answer
        reason = "联合反演通过 GS 与边界检查，仍需独立验证"
    else:
        J, amp, _ = start
        field = total(J, amp)
        info, coeff = {}, None
    extra = {
        "modeIds": ids,
        "tau_ms": tau * 1000,
        "delta_kA": amp,
        "prior_kA": prior,
        "wall_A": wall[i] + V @ amp,
        "priorNet_A": wall[i].sum(),
        "background": q.get("startup_background", "weight"),
        "offset": offset,
        "centroid_m": points.T @ (J[domain] * area) / ip,
        "stages": stages,
        "power": [1, 2, 4],
    }
    return J, field, info, history, answer is not None, reason, coeff, sw**2, signal[i] + S @ amp, extra
