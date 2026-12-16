"""沿给定 Ip 和线圈波形逐时刻求准静态自由边界。

输入采用 s、A、m。输出包括每毫秒的涡流和
各采样帧的 LCFS、磁轴、X 点、电流中心、迭代信息。未收敛帧不输出磁面。
"""

from time import perf_counter

import numpy as np
from scipy.interpolate import RegularGridInterpolator

from . import ramp_down
from .discharge import profile_at
from .equilibrium import free
from .field_views import flux_layers, null_maps
from .geometry import coils, filament, mesh
from .ramp_wall import RampWall
from .reference import boundary_error
from .secondary import check_secondary
from .shots import strip


def archived_density(ref, wall):
    """把 SE 归档的网格电流份额映射到当前网格，重新归一化到总电流 1 A。"""
    nr, nz = ref["grid"]
    r0, r1, z0, z1 = ref["bounds"]
    data = np.zeros((nz, nr))
    iz, ir, fraction = np.array(ref["cell_fraction"]).T
    data[iz.astype(int), ir.astype(int)] = fraction
    interp = RegularGridInterpolator(
        (np.linspace(z0, z1, nz), np.linspace(r0, r1, nr)),
        data,
        bounds_error=False,
        fill_value=0.0,
    )
    j = interp(wall.grid[:, :, ::-1])
    if not j.sum():
        raise ValueError("启动电流模板与当前网格无交集")
    return j / (wall.area * j.sum())


def replay_wall(d, case, k, r, q, refs, anchors, zero, densities):
    """用全时间轴推进涡流。按 SE 的位形权重组合单位 Ip 对涡流回路的整圈磁链。
    线圈和等离子体都能产生感应电流。驱动取设计电流分布，不把未收敛的试探解带入下一步。
    """
    drive = q.get("wall_drive", "combined")
    if drive == "off":
        if q.get("eddy_trim"):
            raise ValueError("启用 PF 补偿时请选择涡流驱动方式")
        return None
    if drive not in ("coil", "combined"):
        raise ValueError("涡流驱动请选择 off、coil 或 combined")
    wall = RampWall(d, case, k)
    phi = None
    sources = {}
    if drive == "combined":
        phi = np.zeros((len(r["time_s"]), len(wall.cells)))
        for i, key in enumerate(r["componentKeys"]):
            ip = r["componentIp_A"][:, i]
            if not np.any(ip):
                continue
            if key in anchors:
                solved = anchors[key]
                density = solved["J"] / solved["integral_A"]
                sources[key] = "无涡流节点平衡"
            elif key.startswith("fixed/") and "boundary" in refs[i]:
                # 自由边界未收敛时，只用用户给定的固定域估计磁链，不能把目标几何充当实际 LCFS。
                ref = refs[i]
                target = dict(case, plasma=ref["plasma"], boundary=ref["boundary"])
                solved = k.fixed(target, 160)
                if not solved["converged"]:
                    raise ValueError(
                        f"{key} 参考和固定边界均未收敛，请修改节点或选择仅线圈驱动"
                    )
                density = solved["J"] / solved["integral_A"]
                sources[key] = "固定边界目标模板"
            elif "cell_fraction" in refs[i]:
                density = archived_density(refs[i], wall)
                sources[key] = (
                    "EC 固定域模板" if refs[i].get("seed_fixed") else "SE 历史模板"
                )
            else:
                name = {"ecrh": "启动", "limiter": "限制器", "divertor": "偏滤器"}.get(
                    key, key
                )
                raise ValueError(
                    name
                    + "参考节点未收敛，缺少等离子体磁链。请修改节点或选择仅线圈驱动"
                )
            # 格林函数是线性的，只需对每个独立模板做一次大矩阵乘法。
            phi += np.outer(ip, wall.plasma_flux(density))
        if len(densities):
            # 中间位形采用固定域的单位 Ip 电流分布，按时间插值单位磁链后再乘当时的 Ip。
            unit_flux = wall.plasma_flux(np.array(densities))
            nodes = r["transitionTimes_s"]
            t = r["time_s"]
            active = (t >= nodes[0]) & (t <= nodes[-1])
            for col, values in enumerate(unit_flux.T):
                phi[active, col] = (
                    np.interp(t[active], nodes, values) * r["Ip_A"][active]
                )
            sources["transition"] = "中间固定域模板"
            ramp_down.mirror(r, phi)

    def drive_wall():
        if "cs" not in r:
            return wall.replay(r["time_s"], r["coilTraces_A"], r["coilNames"], phi)
        from .solenoid import design

        basis = r["cs"]["basis_A"]
        return design(d, k, q, r, r["stages"], basis, zero["center"], wall, phi)

    amps = drive_wall()
    if q.get("eddy_trim"):
        from .ramp_trim import trim

        original_amps = amps
        delta, amps, details = trim(d, case, k, q, r, wall, phi, anchors, amps)
        r["trim_A"] = delta
        r["trim"] = details
    # 在同一固定点比较各源的垂直场，净涡流接近零时局部磁场仍可能非零。
    ref = np.array([zero["center"]], dtype=float)
    bz_unit = [k.rings(ref, strip(cell))[0, 1] for cell in wall.cells]
    bz_coils = [k.rings(ref, filament(c, q.get("factor", 1)))[0, 1] for c in d["coils"]]
    net = amps.sum(axis=1)
    r["wall"] = {
        "drive": drive,
        "point_m": ref[0],
        "coilBz_T": r["coilTraces_A"] @ bz_coils,
        "eddyBz_T": amps @ bz_unit,
        "trimBz_T": r["trim_A"] @ bz_coils if "trim_A" in r else None,
        "originalEddyBz_T": original_amps @ bz_unit if "trim_A" in r else None,
        "net_A": net,
        "currents_A": amps,
        "centers_m": wall.centers_m,
        "peak_A": np.max(abs(net)),
        "source": wall.source,
        "plasmaSource": sources,
        # 外环重算 Ip 时沿用这里的几何模板，磁链幅度由仿真 Ip 决定。
        "plasmaFlux_Wb": phi,
        "modes": len(wall.tau),
    }
    return wall


def frame_indices(r, q):
    """取间隔帧并补齐所有主节点、过渡点和预充折点，不在稀疏帧上对电流另作插值。"""
    t = r["time_s"]
    dt = q.get("frame_dt_s", 0.05)
    if not 0.001 <= dt <= 30:
        raise ValueError("平衡帧间隔请设在 1 至 30000 ms 之间")
    # EC 建流在零时刻之前。保留预充折点，并从 0 ms 向前排帧以便同正时间对齐。
    start_ec = max(-0.2, t[0]) if q["timeline"].get("startup") == "ecrh" else 0.0
    samples = np.r_[
        r["knotTimes_s"], np.arange(-dt, start_ec, -dt), np.arange(0, t[-1], dt)
    ]
    if "ecWindow_s" in r:
        # 在 EC 过渡区补 5 ms 的核对点，避免常用的 50 ms 帧距跳过整段。
        start, end = r["ecWindow_s"]
        samples = np.r_[
            samples, np.arange(start, end, 0.005), r.get("transitionTimes_s", [])
        ]
    if q["timeline"].get("premag") == "ramp":
        samples = np.r_[samples, t[0] * np.array([0.8, 0.4, 0.2])]
    hi = np.searchsorted(t, samples).clip(1, len(t) - 1)
    result = np.unique(np.where(samples - t[hi - 1] < t[hi] - samples, hi - 1, hi))
    return result


def solve_frame(d, case, k, q, previous, psi_wall):
    """优先沿用前一收敛帧的电流分布。热启动跟踪失败时用当前位形初值独立重试。"""
    tries = [previous, None] if previous is not None else [None]
    attempts = []
    for seed in tries:
        cold_steps = 160 if abs(case["plasma"]["Ip_A"]) <= 40000 else 64
        if q.get("cs_mode") == "flux":
            # 小电流窄截面和降流时的位形转换需要更多迭代，保留原有收敛判据。
            cold_steps = 400 if abs(case["plasma"]["Ip_A"]) <= 40000 else 160
        warm_steps = 60 if q.get("cs_mode") == "flux" else 28
        options = {
            "compact": True,
            "accelerate": True,
            "factor": q.get("factor", 1),
            "steps": min(warm_steps, q.get("steps", 64))
            if seed is not None
            else q.get("steps", cold_steps),
        }
        try:
            sol = free(d, case, k, options, previous=seed, wall_psi=psi_wall)
            attempts.append(
                {
                    "warm": seed is not None,
                    "steps": len(sol["history"]),
                    "reason": sol["reason"],
                }
            )
            if sol["converged"]:
                return sol, attempts
        except ValueError as exc:
            attempts.append({"warm": seed is not None, "steps": 0, "reason": str(exc)})
    return None, attempts


def ignition_map(d, k, wall, r, stage, zero):
    """Ip=0 时核对击穿窗口。全域由涡流磁通求导，目标区用 41×41 个场点直接计算 Br、Bz。"""
    if wall is None:
        return {name: stage[name] for name in ("maps", "boundary", "rms_T")}
    index = stage["index"]
    amps = r["wall"]["currents_A"][index]
    g = wall.grid
    dz, dr = np.gradient(wall.wall_psi(amps), g[:, 0, 1], g[0, :, 0], edge_order=2)
    # 补偿后线圈电流也有变化，重新计算实际直达场，不能直接使用静态零场图。
    currents = dict(zip(r["coilNames"], r["coilTraces_A"][index]))
    windings = coils(d, currents, zero.get("factor", 1))
    field = k.rings(g.reshape(-1, 2), windings).reshape(*g.shape[:2], 3)
    field[:, :, 0] -= dz / g[:, :, 0]
    field[:, :, 1] += dr / g[:, :, 0]
    radii, heights = np.array(stage["boundary"]).T
    local = np.stack(
        np.meshgrid(
            np.linspace(min(radii), max(radii), 41),
            np.linspace(min(heights), max(heights), 41),
        ),
        -1,
    )
    src = np.vstack([windings] + [strip(cell, i) for cell, i in zip(wall.cells, amps)])
    b = k.rings(local.reshape(-1, 2), src).reshape(41, 41, 3)
    maps = null_maps(g, field, local, b, zero["range_G"], zero["bp_range_G"])
    return {
        "boundary": stage["boundary"],
        "maps": maps,
        "rms_T": np.sqrt(np.mean(b[:, :, 0] ** 2 + b[:, :, 1] ** 2)),
    }


def evolve(d, case, k, q, r, refs, weights, anchors, nulls, densities):
    """逐帧叠加涡流外场并重算平衡。进度回调供 Web 预览，所有帧也可直接由 JSON 读取。"""
    started = perf_counter()
    indices = frame_indices(r, q)
    callback = q.get("_progress")
    if callback:
        callback({"kind": "evolution", "message": "准备涡流与毫秒波形…"})
    wall = replay_wall(d, case, k, r, q, refs, anchors, nulls["pre"][0], densities)
    stages = {stage["index"]: stage for stage in r["stages"]}
    g, _ = mesh(case)
    frames = []
    previous = None
    threshold = q.get("min_ip_A", 20000.0)
    if threshold < 0:
        raise ValueError("起算 Ip 幅值不能为负")
    for idx in indices:
        start = perf_counter()
        t, ip = r["time_s"][idx], r["Ip_A"][idx]
        currents = dict(zip(r["coilNames"], r["coilTraces_A"][idx]))
        frame = {
            "index": int(idx),
            "time_s": t,
            "Ip_A": ip,
            "currents_A": currents,
            "converged": False,
            "warm": False,
            "steps": 0,
            "type": "startup",
            "attempts": [],
        }
        stage = stages.get(idx)
        if stage:
            frame.update(id=stage["id"], source=stage["source"], label=stage["label"])
        if wall:
            frame["wall_A"] = r["wall"]["net_A"][idx]
        if ip == 0 or abs(ip) + 1e-7 < threshold:
            frame["type"] = "off" if t > 0 and ip == 0 else "startup"
            frame["reason"] = (
                "预充磁 · 尚无等离子体电流"
                if t < 0 and ip == 0
                else ("Ip 已归零" if frame["type"] == "off" else "Ip 为零或低于起算值")
            )
            if t < 0 and ip != 0:
                frame["reason"] = "EC 建流 · 低于平衡起算值"
            if (
                t >= r["stages"][-1]["time_s"]
                and ip == 0
                and any(abs(v) > 1e-6 for v in currents.values())
            ):
                frame["type"] = "reset"
                frame["reason"] = "Ip 已归零，CS 与配套 PF 正在复位"
            if stage and stage["type"] == "null":
                data = ignition_map(d, k, wall, r, stage, nulls[stage["id"]][0])
                if t == 0:
                    r["ignition"] = data
                if stage["source"] == "null":
                    frame.update(data, type="null")
                frame["reason"] = f"目标区残余场 RMS {data['rms_T'] * 1e4:.2f} G"
            previous = None
        else:
            psi_wall = wall.wall_psi(r["wall"]["currents_A"][idx]) if wall else None
            plasma = profile_at(refs, weights[idx], ip)
            node = dict(case, plasma=plasma, currents_A=currents)
            sol, attempts = solve_frame(d, node, k, q, previous, psi_wall)
            frame.update(
                plasma=plasma,
                attempts=attempts,
                steps=sum(a["steps"] for a in attempts),
                warm=attempts[-1]["warm"],
                reason=attempts[-1]["reason"],
                type="unresolved",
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
                if stage and stage.get("secondaryTargets"):
                    frame["secondaryChecks"] = check_secondary(
                        d, g, sol, stage["secondaryTargets"]
                    )
                if stage and stage.get("targetBoundary") is not None:
                    frame["difference"] = boundary_error(
                        sol["boundary"], stage["targetBoundary"]
                    )
                j = sol["J"]
                frame.update(
                    converged=True,
                    gs=sol["history"][-1][2],
                    centroid_m=(g * j[:, :, None]).sum(axis=(0, 1)) / j.sum(),
                    layers=flux_layers(g, sol["psi"], sol, d["limiter"], preview=True),
                )
            # 失败帧断开延拓，防止把前一帧磁面当成本时刻的计算结果。
            previous = sol if q.get("warm_start", True) else None
        frame["seconds"] = perf_counter() - start
        frames.append(frame)
        if callback:
            callback(
                {
                    "kind": "evolution",
                    "message": f"平衡 {len(frames)}/{len(indices)} · {t * 1000:g} ms",
                    "snapshot": frame,
                    "bounds": case["bounds"],
                }
            )
    r["evolution"] = {
        "frames": frames,
        "seconds": perf_counter() - started,
        "solved": sum(f["converged"] for f in frames),
        "failed": sum(f["type"] == "unresolved" for f in frames),
        "warm": sum(f["warm"] for f in frames),
        "steps": sum(f["steps"] for f in frames),
    }
