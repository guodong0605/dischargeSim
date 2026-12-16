"""把 Ip 面板的关键时刻转换为可逐帧求解的波形。

timeline.keyframes 为完整的有序或无序列表，每项含 id、label、source、time_s、Ip_A。
未提供列表时使用 SE 六个原节点。source=base 从当前时序读值，fixed 读取已经
拟合的总电流，null 独立求零场，interpolate 按前后两个有设计的节点插值。
示例见 verification/keyframes_check.py。单位为 s、A、m。
"""

import itertools

import numpy as np

from .equilibrium import nullfield

BASE_IDS = ("pre", "start", "limiter", "divertor", "flat", "end")
BASE_REFS = {"start": "ecrh", "limiter": "limiter", "divertor": "divertor", "flat": "divertor"}


def design_nodes(q, timing):
    """合并侧栏的时序参数和关键点快照。显示名称允许修改，不能用于判断节点身份。"""
    a = q["timeline"]
    assisted = a.get("startup") == "ecrh"
    labels = [
        "预充磁",
        "辅助启动" if assisted else "击穿零场",
        "限制器",
        "偏滤器",
        "平顶结束",
        "降流结束",
    ]
    main, knots, ip = timing
    base = {
        key: {"id": key, "source": "base", "label": label, "time_s": t, "Ip_A": i}
        for key, label, t, i in zip(BASE_IDS, labels, main, np.interp(main, knots, ip))
    }
    if "keyframes" not in a:
        return list(base.values())
    frames = a["keyframes"]
    if not isinstance(frames, list):
        raise TypeError("关键时刻应为完整的节点列表")
    nodes = {}
    for f in frames:
        key = f.get("id")
        if not isinstance(key, str) or not key.strip() or key in nodes:
            raise ValueError("每个关键时刻都需要独立的 id")
        source = f.get("source", "base")
        label = str(f.get("label") or base.get(key, {}).get("label", key)).strip()
        if source == "base":
            if key not in base:
                raise ValueError(f"{label} 不在默认时序中，请指定该点的平衡来源")
            nodes[key] = dict(base[key], label=label)
            continue
        if source not in ("fixed", "null", "interpolate"):
            raise ValueError(f"{label} 的来源应为 base、fixed、null 或 interpolate")
        if key in ("pre", "start", "end"):
            t = base[key]["time_s"]
            if source == "interpolate":
                raise ValueError("预充、启动和结束是时序锚点，不能仅取插值")
        else:
            if not np.isfinite(f.get("time_s", np.nan)):
                raise ValueError(f"{label} 缺少有效时刻")
            t = round(f["time_s"], 12)
            if not main[0] < t < main[-1]:
                raise ValueError(f"{label} 必须位于预充起点和降流终点之间")
        current = f.get("Ip_A", 0 if source == "null" else np.nan)
        if not np.isfinite(current) or current * q["target_A"] < 0:
            raise ValueError(f"{label} 的 Ip 需为有限数，且方向与目标一致")
        if key in ("pre", "start", "end") and abs(current - base[key]["Ip_A"]) > 1e-6:
            raise ValueError(f"{label} 的 Ip 与侧栏不一致，请重新编辑此点")
        if current and t <= (-0.2 if assisted else 0):
            raise ValueError(f"{label} 在建流开始前，Ip 必须为零")
        if source == "fixed":
            ref = f.get("case", {})
            ip_fixed = ref.get("plasma", {}).get("Ip_A", np.nan)
            if not current or not np.isclose(current, ip_fixed, atol=1e-6, rtol=0):
                raise ValueError(f"{label} 的 Ip 必须与非零固定边界结果一致，请重新拟合")
        if source == "null" and current != 0:
            raise ValueError(f"{label} 为零场节点，Ip 必须为零")
        nodes[key] = dict(f, source=source, label=label, time_s=t, Ip_A=current)
    if not {"pre", "start", "end"}.issubset(nodes):
        raise ValueError("关键时刻需要保留预充起点、0 ms 和降流终点")
    result = sorted(nodes.values(), key=lambda node: node["time_s"])
    times = [node["time_s"] for node in result]
    if min(np.diff(times)) <= 0:
        raise ValueError("关键时刻重合，请调整节点时间")
    return result


def resolve_nulls(d, case, k, zero, nodes):
    """预充节点可重设公共零场基准，其他零场节点各自保留一套配置和计算结果。"""
    from .tasks import validate

    def solve(node):
        options = dict(zero, **node.get("null_params", {}))
        options["factor"] = zero.get("factor", 1)
        validate(d, case, options, "null")
        return options, nullfield(d, case, k, options)

    params, basis = solve(nodes[0]) if nodes[0]["source"] == "null" else solve({})
    nulls = {"pre": (params, basis), "start": (params, basis)}
    for f in nodes[1:]:
        if f["source"] == "null":
            nulls[f["id"]] = solve(f)
    return nulls


def apply_nodes(q, r, refs, nodes, nulls):
    """按相邻关键点编辑波形，返回是否保留原 EC 过渡和各时刻的剖面权重。

    r 已包含 SE 原波形和所有新增时刻。只替换受编辑影响的区间，使平顶的改动
    不影响先前的 EC 启动。每个固定边界独占一列 Ip 分量，涡流磁链据此求和。
    """
    t, ip = r["time_s"], r["Ip_A"]
    names = r["coilNames"]
    z, eq = r["zero_A"], r["equilibrium_A"]
    knots = set(r["knotTimes_s"])
    assisted = q["timeline"].get("startup") == "ecrh"
    fixed_nodes = [f for f in nodes if f["source"] == "fixed"]
    parts = np.pad(r["componentIp_A"], ((0, 0), (0, len(fixed_nodes))))
    keys = ["ecrh", "limiter", "divertor"]
    for f in nodes:
        key = f["id"]
        i = f["index"] = int(np.searchsorted(t, f["time_s"]))
        if f["source"] == "fixed":
            ref = f["case"]
            if set(ref.get("currents_A", {})) != set(names):
                raise ValueError(f"{f['label']} 的固定边界电流与装置线圈不一致")
            total = np.array([ref["currents_A"][name] for name in names], dtype=float)
            if not np.isfinite(total).all():
                raise ValueError(f"{f['label']} 的线圈电流无效")
            # 固定边界返回总电流。0 ms 的零场分量按原预充基准拆出，避免把 CS 加两次。
            if key != "start":
                z[i] = 0
            eq[i] = total - z[i]
            ip[i] = f["Ip_A"]
            parts[i] = 0
            parts[i, len(refs)] = ip[i]
            keys.append("fixed/" + key)
            refs.append(ref)
        elif f["source"] == "null" and key != "pre":
            amps = nulls[key][1]["currents_A"]
            z[i] = [amps[name] for name in names]
            eq[i] = 0
            ip[i] = 0
            parts[i] = 0

    # 两个独立设计的平衡之间，允许放置多个只指定时刻和 Ip 的插值点。
    # 先按时间得到线圈分量和各模板分量，再按指定 Ip 等比例调整平衡项。
    known = [i for i, f in enumerate(nodes) if f["source"] != "interpolate"]
    for a, b in itertools.pairwise(known):
        left, right = nodes[a]["index"], nodes[b]["index"]
        for f in nodes[a + 1 : b]:
            i = f["index"]
            ratio = (t[i] - t[left]) / (t[right] - t[left])
            z[i] = (1 - ratio) * z[left] + ratio * z[right]
            linear_ip = (1 - ratio) * ip[left] + ratio * ip[right]
            ip[i] = f["Ip_A"]
            if not linear_ip and ip[i]:
                raise ValueError(f"{f['label']} 两端均无等离子体电流，请先给出固定边界平衡")
            gain = ip[i] / linear_ip if linear_ip else 0
            for arr in (eq, parts):
                arr[i] = gain * ((1 - ratio) * arr[left] + ratio * arr[right])

    active_base = {f["id"] for f in nodes if f["source"] == "base"}
    hold = round(q["timeline"].get("hold_s", 0), 12)
    original_pairs = set(itertools.pairwise(BASE_IDS))
    keep_ec = False
    for left, right in itertools.pairwise(nodes):
        lkey, rkey = left["id"], right["id"]
        i, j = left["index"], right["index"]
        pair = (lkey, rkey)
        keep = (
            (left["source"] == "base" or lkey == "pre")
            and right["source"] == "base"
            and pair in original_pairs
        )
        # SE 降流时会切回限制器。删除或替换限制器后，不应继续使用它的电流模板。
        if pair == ("flat", "end") and "limiter" not in active_base:
            keep = False
        if keep:
            keep_ec |= pair == ("start", "limiter")
            continue
        knots = {x for x in knots if not t[i] < x < t[j]}
        knots.update([t[i], t[j]])
        # 预充电流和等离子体电流在不同时间开始。编辑启动平衡时，仍保留 −200 ms
        # 开始建流的定义及用户给定的保持时长，除非保持段中另有明确的关键时刻。
        pos = slice(i, j + 1)
        begin = t[i]
        if assisted and t[i] < -0.2 < t[j]:
            begin = -0.2
        if lkey == "start" and 0 < hold < t[j]:
            begin = hold
        knots.add(begin)
        u = np.clip((t[pos] - begin) / (t[j] - begin), 0, 1)
        for arr in (eq, parts):
            arr[pos] = (1 - u[:, None]) * arr[i] + u[:, None] * arr[j]
        ip[pos] = (1 - u) * ip[i] + u * ip[j]
        if pair != ("pre", "start") or right["source"] != "fixed":
            # 负时间内的独立零场从前一个节点直接插值，不等待 EC 建流。
            v = (t[pos] - t[i]) / (t[j] - t[i]) if t[i] < 0 else u
            z[pos] = (1 - v[:, None]) * z[i] + v[:, None] * z[j]

    r["componentKeys"] = keys
    r["componentIp_A"] = parts
    r["coilTraces_A"] = z + eq
    r["knotTimes_s"] = np.array(sorted(knots))
    r["knotIp_A"] = ip[np.searchsorted(t, r["knotTimes_s"])]
    weights = np.divide(parts, ip[:, None], out=np.zeros_like(parts), where=ip[:, None] != 0)
    return keep_ec, weights
