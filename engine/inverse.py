"""单时刻磁反演。只在指定时刻拟合 Jφ，涡流从通电前递推。
先用平滑的分布电流找初值，再在同一磁面上拟合 p′、FF′ 基函数，独立留出通道验算。
"""

import numpy as np
import shapely
from scipy.optimize import nnls
from scipy.spatial import cKDTree
from threadpoolctl import threadpool_limits

from .divertor import compare_saddles, divertor_view
from .equilibrium import grid_operator
from .field_views import flux_layers
from .geometry import coils, contours, mesh, project, receivers
from .measurement import report
from .reference import efit_reference
from .shots import load_signals, strip
from .topology import Topology


def response_matrix(k, d, points, radius, n):
    """单位网格环电流对所有测点的响应。矩阵行对应探针 T/A 或磁通环 Wb/A。"""
    pts, axes = receivers(d, n)
    return np.column_stack([project(k.rings(pts, [[r, z, 1, radius]]), axes, n) for r, z in points])


def weights(A, b, reg, smooth):
    """拟合非负电流份额，最后一行要求份额和为 1；再归一化消除微小舍入偏差。"""
    mat = np.vstack([A, reg * smooth, np.full(A.shape[1], 1e4)])
    y = np.r_[b, np.zeros(len(smooth)), 1e4]
    x, _ = nnls(mat, y, maxiter=10 * A.shape[1])
    if x.sum() == 0:
        raise ValueError("该时刻没有可辨识的同向等离子体电流")
    return x / x.sum()


def basis(g, mask, info, field, r0):
    """在当轮主磁岛内分别展开 R p′ 和 FF′/(μ₀ R)，各列按单位总电流归一。"""
    u = np.clip((field - info["edgePsi"]) / (info["axisPsi"] - info["edgePsi"]), 0, 1)
    r = g[:, :, 0] / r0
    profiles = np.stack(
        [mask * ratio * u**power for ratio in [r, 1 / r] for power in [0.7, 1.5, 3]], axis=-1
    )
    return profiles / profiles.sum(axis=(0, 1))


# 单帧拟合反复求小规模 NNLS，固定 BLAS 归约顺序以减少病态问题中的迭代差异。
# 该上下文仅在本次反演期间生效，退出时恢复原线程配置。
@threadpool_limits.wrap(limits=1, user_api="blas")
def reconstruct(d, case, k, q, downloads=None):
    """从所选帧的校准观测扣除已知项。留出通道不进入拟合，未收敛时只报告初步磁反演。"""
    data, m, i, wall, direct, signal = load_signals(d, k, q, inverse=True, downloads=downloads)
    progress = q.get("_progress")
    if "ip" not in data or "Y" not in data:
        raise ValueError("单帧反演需要实测 Ip 和校准磁诊断时序")
    ip = float(data["ip"][i])
    # 早期电流弱时可单独核对磁测量。电流约束只读本炮，不借用 Ip 设计中的 EC 设定值。
    if not np.isfinite(ip) or ip == 0:
        raise ValueError("该帧没有有效的非零实测 Ip，无法约束等离子体电流")
    if q.get("startup_fit") and not q.get("compensate", True):
        raise ValueError("启动联合反演需要勾选扣除壁响应")
    weak = abs(ip) < q["min_ip_A"]
    if weak and not (q.get("ec_check") or q.get("startup_fit")):
        raise ValueError(f"该帧实测 Ip 为 {ip / 1000:.2f} kA，低于 GS 起算值。可勾选低电流磁测核对")
    obs = data["Y"][i]
    compensate = q.get("compensate", True)
    known = direct[i] + (signal[i] if compensate else 0)
    available = np.isfinite(obs)
    train = (np.arange(len(obs)) % 5 != 0) & available
    test = ~train & available
    if train.sum() < 20 or test.sum() < 2:
        raise ValueError("有效磁诊断不足，无法独立校验")
    sigma = np.r_[np.full(len(d["probes"]), q["sigma_T"]), np.full(len(d["loops"]), q["sigma_Wb"])]
    target = (obs - known)[train] / sigma[train]
    g, area = mesh(case)
    top = Topology(g, d["limiter"])
    op = grid_operator(tuple(case["grid"]), tuple(case["bounds"]))
    current = dict(zip(m["coilNames"], data["Ic"][i]))
    src = coils(d, current, q.get("factor", 1))
    wall_psi = None
    if q.get("startup_fit") and not data["remapped"] and q.get("reuse_green", True):
        # 同一个互感矩阵同时给出先验涡流和各模态增量的磁通，避免逐模态重复算圆环场。
        from .ramp_wall import RampWall

        wall_psi = RampWall(d, case, k, model=m).wall_psi
    elif compensate:
        # 与壁响应积分一致，把每一段电流均分到 24 个中线采样点。
        strips = [strip(cell, amps) for cell, amps in zip(data["cells"], wall[i])]
        src = np.vstack([src, *strips])
    vac = k.rings(g.reshape(-1, 2), src)[:, 2].reshape(g.shape[:2])
    if wall_psi:
        vac += wall_psi(wall[i])
    domain = top.inside
    points = g[domain]
    from .green_cache import plasma_response

    n = q.get("probe_n", 3)
    H, green_file = plasma_response(d, g, domain, n) if q.get("reuse_green", True) else (None, None)
    if H is None:
        report(progress, "正在计算等离子体网格到磁诊断的响应矩阵")
        H = response_matrix(k, d, points, 0.23 * min(top.h), n)
    else:
        report(progress, "复用已核对的格林函数 · " + green_file)
    A = H[train] * ip / sigma[train, None]
    # 初值由间距约 3 个网格的高斯电流团叠加。相邻团的差分惩罚降低病态性。
    centers = g[::3, ::3][domain[::3, ::3]]
    centers = centers[shapely.distance(top.vessel.boundary, shapely.points(centers)) > 0.1]
    dist = ((points[:, None] - centers) / (top.h * 2.2)) ** 2
    blobs = np.exp(-dist.sum(axis=2) / 2)
    blobs /= blobs.sum(axis=0)
    a, b = np.array(list(cKDTree(centers / top.h).query_pairs(3.2))).T
    smooth = np.eye(len(centers))[a] - np.eye(len(centers))[b]
    extra = {}
    wall_signal, net_wall = signal[i], wall[i].sum()
    if q.get("startup_fit"):
        from .startup_inverse import solve

        J, field, info, history, converged, reason, coeff, fit_weight, wall_signal, detail = solve(
            d,
            m,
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
            k,
            H,
            vac,
            area,
            blobs,
            smooth,
            q,
            weights,
            wall_psi,
        )
        extra["startupFit"] = detail
        net_wall = detail["wall_A"].sum()
        known = direct[i] + wall_signal + detail["offset"]
    else:
        J, field, info, history, converged, reason, coeff, fit_weight = fit_standard(
            top, op, area, case, q, obs, train, ip, weak, vac, A, target, blobs, smooth
        )
    prediction = known + H @ (J[domain] * area)

    def score(use, estimate):
        rows = []
        for part in [np.arange(len(obs)) < len(d["probes"]), np.arange(len(obs)) >= len(d["probes"])]:
            idx = use & part
            rows.append(np.sqrt(np.mean((obs[idx] - estimate[idx]) ** 2)) if idx.any() else None)
        return rows

    levels = (
        np.linspace(info["axisPsi"], info["edgePsi"], 10)[1:-1]
        if info
        else np.linspace(*np.percentile(field[domain], [10, 95]), 12)
    )
    result = dict(
        **info,
        **extra,
        psi=field,
        J=J,
        lines=contours(g, field, levels),
        layers=flux_layers(g, field, info, d["limiter"]),
        history=history,
        converged=converged,
        reason=reason,
        method="GS" if converged else "magnetic",
        # 实测值是拟合的总电流约束。另存网格积分值，方便显示两者和核对归一化。
        measuredIp_A=ip,
        integral_A=J.sum() * area,
        selected_s=data["t"][i],
        currents_A=current,
        compensated=compensate,
        names=m["sensorNames"],
        measured=obs,
        source=data.get("source", q["source"]),
        channels=data.get("channels"),
        parameterVersion=data.get("version"),
        wallSignal=wall_signal,
        netWall_A=net_wall,
        fitWeight=fit_weight,
        reused=data.get("reused", False),
        missing=[name for name, ok in zip(m["sensorNames"], available) if not ok],
        predicted=prediction,
        holdout=test,
        trainRMSE=score(train, prediction),
        testRMSE=score(test, prediction),
        lowCurrentCheck=weak,
        backgroundRMSE=score(test, known),
        background=known if weak else None,
        drive=data["drive"],
        fluxNote=data.get("fluxNote"),
        fluxFrame=data.get("fluxFrame"),
        greenFile=green_file,
        refinedX=top.refine_x,
        fractions=coeff if converged else None,
    )
    if weak:
        result["referenceNote"] = "低电流时不强配 EFIT 磁面。"
        return result
    # 主岛分类与全室磁场分析分开。只有收敛帧可显示偏滤器的额外鞍点。
    if converged:
        result.update(divertor_view(top.r, top.z, field, info, d))
    local = data.get("source") == "archive"
    if (local and "used" in data and data["used"][i]) or data.get("source") in (
        "database",
        "mds",
        "magfield",
    ):
        report(progress, "反演已结束，正在读取同炮同刻的 EFIT 归档")
        try:
            # Mag 时间戳在毫秒区间中心。EFIT 文件名使用请求的整毫秒，同时保留实际采样时间。
            t = data["t"][i]
            if data.get("source") == "magfield" and abs(t - q["time_s"]) <= 0.000501:
                t = q["time_s"]
            ref = efit_reference(int(q["shot"]), t, result, local, machine=d)
            result["reference"] = ref
            if converged and ref and ref.get("divertorNulls"):
                compare_saddles(result["divertorNulls"], ref["divertorNulls"])
        except (OSError, ValueError, IndexError):
            result["reference"] = None
            result["referenceNote"] = "EFIT 归档读取或格式校验失败，未做距离比较"
    return result


def fit_standard(top, op, area, case, q, obs, train, ip, weak, vac, A, target, blobs, smooth):
    """原单帧迭代。外场与涡流固定，输出电流、总磁通、拓扑、残差和拟合状态。"""
    g, domain = top.grid, top.inside
    points = g[domain]
    progress = q.get("_progress")
    design = A @ blobs
    x = weights(design, target, q["smoothing"], smooth)
    # 初值阶段用标准化残差估计各通道的 Cauchy 权重，减轻少数大残差对电流分布的牵引。
    # 只使用训练通道。进入 GS 迭代后固定权重，留出通道的 RMSE 永远按原始观测计算。
    cutoff = q.get("robust_scale", 0)
    fit_weight = np.zeros(len(obs))
    fit_weight[train] = 1
    if cutoff > 0:
        for _ in range(3):
            residual = design @ x - target
            sw = 1 / np.sqrt(1 + (residual / cutoff) ** 2)
            x = weights(design * sw[:, None], target * sw, q["smoothing"], smooth)
        fit_weight[train] = sw**2
        target = target * sw
        A = A * sw[:, None]
    initial = np.zeros(domain.shape)
    initial[domain] = (blobs @ x) * ip / area
    field = vac + op.field(initial)
    hint = (points.T @ (initial[domain] * area)) / ip
    history = []
    reason = "达到迭代上限"
    converged = False
    info = {}
    selected = initial, field, info
    # GS 迭代只使用训练通道，迭代失败时回到独立的磁诊断拟合，不把最后一轮误作平衡。
    previous_field = None
    recent = []
    prev = initial
    if weak:
        reason = f"实测 |Ip| 低于 {q['min_ip_A'] / 1000:g} kA。仅核对电流分布的磁测拟合，未求解 GS 或判定闭合磁面。"
    for step in range(0 if weak else q.get("steps", 100)):
        if step % 10 == 0:
            report(progress, f"反演 GS 磁面 · 第 {step + 1} 轮", step + 1, q["steps"])
        try:
            info, mask = top.trace(field, hint, np.sign(ip), q["search_m"])
        except ValueError as exc:
            # 加速步可能跳过一条可行的磁面。沿上一步回退，不用旧掩膜假装收敛。
            reason = str(exc)
            if previous_field is None:
                break
            recent.clear()
            for _ in range(5):
                field = 0.5 * (previous_field + field)
                try:
                    info, mask = top.trace(field, hint, np.sign(ip), q["search_m"])
                    reason = "达到迭代上限"
                    break
                except ValueError:
                    continue
            else:
                break
        if step == 0:
            selected = initial, field, info
        hint = info["axis"]
        B = basis(g, mask, info, field, case["plasma"]["R0_m"])
        coeff = weights(A @ B[domain], target, q["ridge"], np.eye(6))
        J = (B @ coeff) * ip / area
        span = abs(info["axisPsi"] - info["edgePsi"])
        gs, edge = op.residual(field - vac, J, span)
        dj = np.linalg.norm(J - prev) / np.linalg.norm(J)
        delta = vac + op.field(J) - field
        change = np.sqrt(np.mean(delta**2)) / span
        history.append([change, dj, gs, edge])
        if max(change, dj, edge) < 1e-4 and gs < 1e-3:
            # 粗网格上遇到私有磁通区时，追踪器可能退到稍靠内的闭合线，导致
            # LCFS 尖端离 X 点数厘米。此时也要局部加密，再按原精度核验 GS。
            inset = len(info["xpoints"]) > 0 and info["traceOffset"] > 1e-4 * span
            if info["type"] != "unresolved" and (top.refine_x or not inset):
                selected = J, field, info
                converged, reason = True, "剖面拟合与 GS 残差通过"
                break
            if not top.refine_x:
                # 磁通已稳定而粗网格未识别拓扑。在同一磁通场细分鞍点附近的等值线，
                # 再拟合 J 并重新检查四项残差。既不引用 EFIT 边界，也不放宽收敛条件。
                report(progress, "正在细分 X 点邻域并复核拓扑")
                top.refine_x = True
                recent.clear()
                prev = J
                continue
        # 自由边界垂直位移可能在普通 Picard 下放大。用最近几次的残差做 Anderson 混合。
        recent.append((field, delta))
        recent = recent[-7:]
        mix = np.array([d.ravel() for _, d in recent])
        gram = mix @ mix.T
        penalty = max(1e-20, 1e-6 * np.trace(gram))
        coef = np.linalg.solve(gram + penalty * np.eye(len(gram)), np.ones(len(gram)))
        coef /= coef.sum()
        candidate = sum(c * (f + 0.38 * r) for c, (f, r) in zip(coef, recent))
        if np.linalg.norm(candidate - field) > 4 * np.linalg.norm(delta):
            candidate = field + 0.25 * delta
            recent.clear()
        previous_field, prev, field = field, J, candidate
    J, field, info = selected
    return J, field, info, history, converged, reason, coeff if converged else None, fit_weight
