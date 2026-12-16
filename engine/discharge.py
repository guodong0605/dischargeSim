"""分段放电设计。示例 run({"task":"ip","mesh":{},"params":{"staged":True,"evolution":True}})。

先按毫秒生成线圈波形，再按指定帧距求自由边界。所有时间为 s、电流为 A。
旧接口未选择 SE 过渡时，仍在相邻设计节点之间直接线性插值。
"""

import numpy as np
from threadpoolctl import threadpool_limits

from . import ramp_down
from .data import read
from .equilibrium import free
from .field_views import flux_layers
from .geometry import mesh
from .keyframes import BASE_REFS, apply_nodes, design_nodes, resolve_nulls
from .reference import boundary_error
from .secondary import check_secondary


def schedule(q):
    """返回六个主节点、Ip 折点和各过渡的时间。SE 模式按 XL 的相对时序缩放。"""
    a = q["timeline"]
    rise, flat, fall = q["rise_s"], q["flat_s"], q["fall_s"]
    start, lim = a["start_s"], a["limiter_s"]
    end_flat = rise + flat
    main = np.round([start, 0, lim, rise, end_flat, end_flat + fall], 12)
    ratio = a["limiter_fraction"]
    if not np.all(np.diff(main) > 0) or not 0 < ratio < 1 or not q["target_A"]:
        raise ValueError(
            "需满足预充起点 < 0 < 限制器时刻 < 平顶起点，平顶及降流时长为正，限制器 Ip 比例在 0 和 1 之间"
        )
    if min(q["R_ohm"], q["L_H"]) < 0 or np.ptp(main) > 30:
        raise ValueError("请检查电感、电阻和时间范围（限 30 秒）")
    for key, modes in (
        ("startup", ("ohmic", "ecrh")),
        ("premag", ("hold", "ramp")),
        ("transition", ("linear", "se", "shaped")),
        ("ramp_down", ("legacy", "reverse")),
    ):
        if a.get(key, modes[0]) not in modes:
            raise ValueError("未知的时序选项 " + key)
    assisted = a.get("startup", "ohmic") == "ecrh"
    se = a.get("transition", "linear") in ("se", "shaped")
    seed = a.get("seed_A", 40000) if assisted else 0
    hold = a.get("hold_s", 0)
    if assisted and start > -0.2:
        raise ValueError("EC 建流从 −200 ms 开始，预充起点需早于或等于 −200 ms")
    if assisted and not 0 < seed < abs(q["target_A"]) * ratio:
        raise ValueError("ECRH 初始 Ip 幅值需大于零且小于限制器节点电流")
    if not 0 <= hold < lim:
        raise ValueError("击穿保持时长应非负且小于限制器时刻")
    # 对应 global_fit.m 中 XL 的 0,15,60,120,180,300,800,905,965,1095 ms。
    # 将限制器、平顶和降流各段独立缩放，用户给的限制器节点始终精确保留。
    rise_end = lim + (rise - lim) / 3
    transfer_end = lim / 2 if hold < lim / 2 else (hold + lim) / 2
    down_start = end_flat + fall * 105 / 295
    down_end = end_flat + fall * 165 / 295
    seed_fraction = seed / abs(q["target_A"])
    times = [start]
    fractions = [0.0]
    if assisted and start < -0.2:
        times.append(-0.2)
        fractions.append(0.0)
    times.append(0.0)
    fractions.append(seed_fraction)
    if hold:
        times.append(hold)
        fractions.append(seed_fraction)
    if se:
        times.extend(
            [
                transfer_end,
                lim,
                rise_end,
                rise,
                end_flat,
                down_start,
                down_end,
                main[-1],
            ]
        )
        fractions.extend(
            [
                max(0.6 * ratio, seed_fraction),
                ratio,
                ratio + 0.4 * (1 - ratio),
                1,
                1,
                0.7,
                0.5,
                0,
            ]
        )
    else:
        times.extend(main[2:])
        fractions.extend([ratio, 1, 1, 0])
    knots = np.round(times, 12)
    if min(np.diff(knots)) <= 0:
        raise ValueError("Ip 节点时间重合，请调整保持时间和预充起点")
    return main, knots, np.array(fractions) * q["target_A"]


def waveforms(q, names, zero_I, references, timing, sample_times=()):
    """设计毫秒级波形。返回波形字典和三个参考位形分别承担的 Ip，后者也用于涡流驱动。"""
    a = q["timeline"]
    main, knots, values = timing
    start, _, lim, rise, end_flat, end = main
    hold = a.get("hold_s", 0)
    # SE 的预充系数已相对用户设置的零场电流归一化，CS=30 kA 时不要再乘 0.75。
    pre = np.round(start * np.array([1, 0.8, 0.4, 0.2, 0]), 12)
    ramp = a.get("premag", "hold") == "ramp"
    grid_ms = np.arange(np.ceil(start * 1000), np.floor(end * 1000) + 1) * 0.001
    t = np.unique(
        np.round(np.r_[grid_ms, knots, pre if ramp else [], sample_times], 12)
    )
    ip = np.interp(t, knots, values)
    post = np.interp(
        t,
        [hold, lim, rise, end_flat, end],
        [1, a["limiter_null"], a["flat_null"], a["flat_null"], 0],
    )
    if ramp:
        post[t < 0] = np.interp(t[t < 0], pre, [0, 0.4, 0.8, 1, 1])
    zero = post[:, None] * zero_I

    # 参考的每安培 Ip 所需线圈电流。顺序为辅助启动、限制器、偏滤器。
    units = []
    for key, ref in zip(("ecrh", "limiter", "divertor"), references):
        if not ref["plasma"]["Ip_A"]:
            raise ValueError("平衡参考 Ip 不能为零")
        gain = a.get(key + "_scale", 1) / ref["plasma"]["Ip_A"]
        units.append([ref["currents_A"][n] * gain for n in names])
    assisted = a.get("startup") == "ecrh"
    if a.get("transition") in ("se", "shaped"):
        # SE 在位形切换时线性混合两种单位 Ip 参考，再乘当时的 Ip。
        # 乘积在过渡区通常不是直线。普通爬升段与 Ip 成正比。
        # 末八点分别为 EC 过渡结束、限制器、偏滤器、平顶起止、回切起止和归零。
        ec_end, _, div_start, _, _, back_start, back_end, _ = knots[-8:]
        ec = np.interp(t, [hold, ec_end], [1, 0]) if assisted else np.zeros_like(t)
        div = np.interp(t, [lim, div_start, back_start, back_end], [0, 1, 1, 0])
        weights = np.column_stack([ec, 1 - ec - div, div])
        parts = weights * ip[:, None]
    else:
        # 直接插值各节点的平衡电流。剖面权重在插入与删除节点后统一计算。
        ec = np.interp(t, [hold, lim], [1, 0]) if assisted else np.zeros_like(t)
        div = np.interp(t, [lim, rise], [0, 1])
        weights = np.column_stack([ec, 1 - ec - div, div])
        at_knots = weights[np.searchsorted(t, knots)] * values[:, None]
        parts = np.column_stack([np.interp(t, knots, col) for col in at_knots.T])
    equilibrium = parts @ np.array(units)
    return {
        "time_s": t,
        "Ip_A": ip,
        "coilNames": names,
        "zero_A": zero,
        "equilibrium_A": equilibrium,
        "knotTimes_s": knots,
        "componentIp_A": parts,
    }


def loop_voltage(q, r):
    """节点插入、删除和插值全部结束后，按最终 Ip 波形计算环压和伏秒。"""
    t, ip = r["time_s"], r["Ip_A"]
    # 分段线性的右导数。辅助阶段含非感应电流，集总估算只描述零时刻后的等效需求。
    derivative = np.r_[np.diff(ip) / np.diff(t), 0.0]
    voltage = q["L_H"] * derivative + q["R_ohm"] * ip
    voltage[t < 0] = 0  # 负时间为占位值，图上只从 0 ms 开始。
    phi = np.r_[
        0,
        np.cumsum(
            np.where(
                t[:-1] >= 0,
                q["L_H"] * np.diff(ip)
                + q["R_ohm"] * 0.5 * (ip[1:] + ip[:-1]) * np.diff(t),
                0,
            )
        ),
    ]
    r.update(
        slope_A_s=derivative, Vloop_V=voltage, voltSeconds=phi, peak_V=max(abs(voltage))
    )


def profile_at(references, weights, ip):
    """按位形比例插值初始几何和幂函数参数。各帧 J 的积分仍由该帧 Ip 单独归一化。"""
    params = [r["plasma"] for r in references]
    p = dict(params[1], Ip_A=ip)
    for key in ("R0_m", "Z0_m", "a_m", "kappa", "delta"):
        p[key] = sum(w * v[key] for w, v in zip(weights, params))
    p["profile"] = dict(p["profile"])
    for key in ("fp_ratio", "alpha_p", "beta_p", "alpha_f", "beta_f"):
        p["profile"][key] = sum(w * v["profile"][key] for w, v in zip(weights, params))
    return p


@threadpool_limits.wrap(limits=1, user_api="blas")
def discharge(d, case, k, q, zero):
    """输入装置、工况、核函数、时序参数和零场配置。先求无涡流参考节点，再按需推进。"""
    a = q["timeline"]
    timing = schedule(q)  # 在计算零场和启动平衡之前确认时序有效。
    names = [c["name"] for c in d["coils"]]
    limits = np.array([c["max_A"] for c in d["coils"]])
    nodes = design_nodes(q, timing)
    nulls = resolve_nulls(d, case, k, zero, nodes)
    _, null = nulls["pre"]
    start = next(f for f in nodes if f["id"] == "start")
    basis = np.array([null["currents_A"][n] for n in names])
    lim = a.get("limiter_case", case)
    ec = lim
    seed_info = None
    if a.get("startup") == "ecrh" and start["source"] == "base":
        if a.get("ecrh_case"):
            ec = a["ecrh_case"]
        elif a.get("ec_reference") in ("fit", "resonance"):
            from .ec_seed import ec_seed

            ec, seed_info = ec_seed(d, case, k, q, basis)
        elif a.get("ec_reference", "archive") == "archive":
            ec = read("ecrh")
        else:
            raise ValueError("启动平衡请选择 resonance、fit 或 archive")
    refs = [ec, lim, a.get("divertor_case", case)]
    r = waveforms(q, names, basis, refs, timing, [f["time_s"] for f in nodes])
    keep_ec, weights = apply_nodes(q, r, refs, nodes, nulls)
    weights = ramp_down.plan(q, r, nodes, timing, weights)
    use_cs = q.get("cs_mode", "nodes") == "flux"
    if use_cs:
        from .solenoid import design, extend_reset

        if nodes[-1]["source"] == "null":
            raise ValueError(
                "降流终点已指定零场，请使用节点系数或先恢复降流终点的原始参考"
            )
        extend_reset(r, q.get("cs_reset_s", 0.4))
    loop_voltage(q, r)
    if use_cs:
        design(d, k, q, r, nodes, basis, nulls["pre"][0]["center"])
    currents = r["coilTraces_A"]

    def exceeded(amps):
        return [n for n, x, limit in zip(names, abs(amps), limits) if x > limit + 1e-6]

    r["stages"] = []
    r["startupSource"] = (
        ec.get("source", "自定义启动参考") if ec is not lim else "零场击穿"
    )
    if start["source"] == "fixed":
        r["startupSource"] = "0 ms 采用单独拟合的固定边界总电流。"
    anchors = {}
    base_frames = {}
    for node in nodes:
        idx = node["index"]
        key = node["id"]
        source = node["source"]
        ip = r["Ip_A"][idx]
        current = dict(zip(names, currents[idx]))
        expected = BASE_REFS.get(key) if source == "base" else None
        if source == "fixed":
            expected = "fixed/" + key
        if (
            expected in base_frames
            and current == base_frames[expected]["currents_A"]
            and ip == base_frames[expected]["Ip_A"]
        ):
            # 只有两个节点仍使用同一个默认偏滤器参考时，才可共用平衡解。
            frame = dict(base_frames[expected])
        elif ip != 0:
            plasma = profile_at(refs, weights[idx], ip)
            try:
                if q.get("_progress"):
                    q["_progress"](
                        {
                            "kind": "evolution",
                            "message": f"求无涡流参考 · {node['label']} {node['time_s'] * 1000:g} ms",
                        }
                    )
                solved = free(
                    d,
                    dict(case, plasma=plasma, currents_A=current),
                    k,
                    {
                        "steps": 300
                        if key == "start" and a.get("ec_reference") == "resonance"
                        else 160,
                        "factor": q.get("factor", 1),
                        "accelerate": True,
                        "compact": True,
                    },
                )
                frame = {
                    "converged": solved["converged"],
                    "reason": solved["reason"],
                    "steps": len(solved["history"]),
                    "type": "unresolved",
                }
                if solved["converged"]:
                    if expected:
                        anchors[expected] = solved
                    for attr in ("type", "axis", "boundary", "xpoints"):
                        frame[attr] = solved[attr]
                    if key == "start":
                        frame["centroid_m"] = np.average(
                            mesh(case)[0].reshape(-1, 2),
                            axis=0,
                            weights=solved["J"].ravel(),
                        )
                    frame["layers"] = flux_layers(
                        mesh(case)[0], solved["psi"], solved, d["limiter"]
                    )
            except ValueError as exc:
                frame = {"type": "unresolved", "converged": False, "reason": str(exc)}
            frame.update(plasma=plasma, expected=expected)
            if source == "base":
                goal = (
                    ("single-null", "double-null")
                    if expected == "divertor"
                    else ("limiter",)
                )
                frame["matched"] = frame["converged"] and frame["type"] in goal
                base_frames[expected] = frame
            elif not frame["converged"]:
                frame["matched"] = False
            if source == "fixed":
                # 固定边界是用户的设计目标。它不能代替自由边界求出的实际磁面。
                frame["targetBoundary"] = node["case"].get("boundary")
                targets = [
                    [point["r"], point["z"]]
                    for point in node.get("fixed_params", {}).get("controls", [])
                    if point["kind"] == "secondary"
                ]
                if targets:
                    frame["secondaryTargets"] = targets
                    if frame["converged"]:
                        frame["secondaryChecks"] = check_secondary(
                            d, mesh(case)[0], solved, targets
                        )
                if frame["converged"] and frame["targetBoundary"] is not None:
                    frame["difference"] = boundary_error(
                        frame["boundary"], frame["targetBoundary"]
                    )
                    if node.get("fitType") and node["fitType"] != frame["type"]:
                        frame["matched"] = False
        elif key in nulls and (
            np.any(currents[idx]) or key == "start" or source == "null" and key != "pre"
        ):
            frame = {
                name: nulls[key][1][name] for name in ("boundary", "maps", "rms_T")
            }
            frame["type"] = "null"
        else:
            frame = {"type": "off"}
        frame.update(
            id=key,
            source=source,
            label=node["label"],
            index=int(idx),
            time_s=node["time_s"],
            Ip_A=ip,
            currents_A=current,
            zero_A=dict(zip(names, r["zero_A"][idx])),
            equilibrium_A=dict(zip(names, r["equilibrium_A"][idx])),
            exceeded=exceeded(currents[idx]),
        )
        r["stages"].append(frame)
    if seed_info is not None:
        seed_info["verified"] = base_frames["ecrh"]["type"] == "limiter"
        if "R_res_m" in seed_info and "centroid_m" in base_frames["ecrh"]:
            centroid = base_frames["ecrh"]["centroid_m"]
            seed_info.update(
                freeCentroid_m=centroid, freeError_m=centroid[0] - seed_info["R_res_m"]
            )
        r["ecSeed"] = seed_info
    densities = []
    if (
        keep_ec
        and a.get("startup") == "ecrh"
        and a.get("transition") in ("se", "shaped")
    ):
        r["ecWindow_s"] = [a.get("hold_s", 0), timing[1][-8]]
        if a["transition"] == "shaped":
            from .ec_seed import transition_nodes

            def profile_for(index):
                return profile_at(refs, weights[index], r["Ip_A"][index])

            densities = transition_nodes(d, case, k, q, r, anchors, profile_for)
            if len(densities):
                ramp_down.mirror(r, r["equilibrium_A"])
                r["coilTraces_A"] = r["zero_A"] + r["equilibrium_A"]
            if use_cs and len(densities):
                design(d, k, q, r, nodes, basis, nulls["pre"][0]["center"])
    if q.get("evolution"):
        from .evolution import evolve

        evolve(d, case, k, q, r, refs, weights, anchors, nulls, densities)
    elif q.get("wall_preview") and q.get("wall_drive", "combined") != "off":
        from .evolution import replay_wall

        # 只预览波形时也推进涡流，关键磁面仍是未叠加涡流的设计参考。
        replay_wall(d, case, k, r, q, refs, anchors, nulls["pre"][0], densities)
    r["exceeded"] = exceeded(np.max(abs(r["coilTraces_A"]), axis=0))
    return r
