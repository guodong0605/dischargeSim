"""由目标 Ip 的伏秒需求设计 CS 和配套 PF 电流。只用整圈磁通，单位 Wb。

例：在 ip 请求中设置 staged=true、cs_mode="flux"、cs_reset_s=0.4。
设定电流不是电源指令。这里没有对电源电压或等离子体输运做闭环仿真。
"""

import numpy as np

from .geometry import filament
from .shots import strip


def extend_reset(r, duration):
    """在 Ip 归零后单独留出复位时间，返回的波形仍共用一根毫秒时间轴。"""
    t = r["time_s"]
    if not np.isfinite(duration) or duration < 0 or np.ptp(t) + duration > 30:
        raise ValueError("CS 复位时间须非负，含复位的总时长不能超过 30 s")
    if duration == 0:
        return
    end = round(t[-1] + duration, 12)
    tail = np.unique(np.round(np.r_[np.arange(t[-1] + 0.001, end, 0.001), end], 12))
    r["time_s"] = np.r_[t, tail]
    for key in ("Ip_A", "zero_A", "equilibrium_A", "componentIp_A"):
        values = r[key]
        r[key] = np.concatenate([values, np.zeros((len(tail), *values.shape[1:]))])
    r["coilTraces_A"] = r["zero_A"] + r["equilibrium_A"]
    r["knotTimes_s"] = np.r_[r["knotTimes_s"], end]
    r["knotIp_A"] = np.r_[r["knotIp_A"], 0.0]


def design(d, k, q, r, nodes, basis, center, wall=None, phi=None):
    """在固定参考环上匹配伏秒，修正 r 中的零场分量、总电流，返回各时刻涡流。

    basis 是预充零场解（A），center 是该区域中心 (R,Z)，单位 m。若给出 wall，
    同一时步联立 CS 增量和涡流响应。phi 是等离子体在各涡流回路的磁链（Wb）。
    """
    t, names = r["time_s"], r["coilNames"]
    start = int(np.searchsorted(t, 0.0))
    end = nodes[-1]["index"]
    cs = names.index("CS")
    if abs(basis[cs]) < 1e-6:
        raise ValueError("按伏秒设计需要预充零场中有非零 CS 电流，或改用节点系数")
    # 用零场解中 PF/CS 的比例一起调节，尽量避免 CS 漏场改变原设计。
    ratio = basis / basis[cs]
    point = np.array([center], dtype=float)
    mutual = (
        2
        * np.pi
        * np.array(
            [k.rings(point, filament(c, q.get("factor", 1)))[0, 2] for c in d["coils"]]
        )
    )
    gain = mutual @ ratio
    if abs(gain) < 1e-12:
        raise ValueError("当前零场组合对参考环的互感接近零，无法按伏秒反求 CS")
    base = r["coilTraces_A"]
    # 前一轮可能已按真空磁通求过 CS。用当前波形的总磁通反求增量，避免重复扣减。
    flux = base @ mutual
    required = r["voltSeconds"]
    delta = np.zeros_like(t)
    correction = flux[start] - required - flux
    if wall is not None:
        # 先算原波形产生的涡流。线性叠加允许只递推 CS 修正所激发的附加模态。
        m_wall = (
            2
            * np.pi
            * np.array([k.rings(point, strip(cell))[0, 2] for cell in wall.cells])
        )
        initial = wall.replay(t, base, names, phi) @ m_wall
        correction += initial[start] - initial
        mode_flux = m_wall @ wall.to_wall
        response = {}
        state = np.zeros_like(wall.tau)
    # 同时考虑 CS 和参与零场配比的 PF 额定电流。限幅后按实际波形重算伏秒缺口。
    active = ratio != 0
    ratings = np.array([c["max_A"] for c in d["coils"]])[active]
    middle = -base[:, active] / ratio[active]
    half = ratings / abs(ratio[active])
    lo, hi = (middle - half).max(axis=1), (middle + half).min(axis=1)
    # 初步插值可能已经超出 PF 限值。此时只约束 CS，保留冲突供过渡拟合和最终超限清单检查。
    conflict = lo > hi
    cs_limit = d["coils"][cs]["max_A"]
    lo[conflict] = -cs_limit - base[conflict, cs]
    hi[conflict] = cs_limit - base[conflict, cs]
    limited = False
    for i in range(start + 1, end + 1):
        if wall is None:
            change = correction[i] / gain
        else:
            # 若本步 CS 增量为 x，真空室额外磁链为 mode_flux · (旧模态衰减 + 响应 × x)。
            # 把 x 的系数移到左侧即可直接求解，不用对整条波形反复猜测。
            dt = round(t[i] - t[i - 1], 12)
            if dt not in response:
                unit, _ = wall.step(dt, ratio, names)
                response[dt] = np.exp(-dt / wall.tau), unit
            decay, unit = response[dt]
            state = state * decay - unit * delta[i - 1]
            effective = gain + mode_flux @ unit
            if abs(effective) < 1e-12:
                raise ValueError("CS 与涡流的有效互感接近零，请检查时间步长和代理参数")
            change = (correction[i] - mode_flux @ state) / effective
        delta[i] = min(hi[i], max(lo[i], change))
        limited |= abs(change - delta[i]) > 1e-6
        if wall is not None:
            state += unit * delta[i]

    # 用户单独拟合的节点锁定总电流。在相邻节点间逐渐撤去冲突的修正，保留并报告误差。
    anchors = [f["index"] for f in nodes if f["index"] >= start]
    fixed = {f["index"] for f in nodes if f["source"] in ("fixed", "null")}
    if end == len(t) - 1:
        fixed.add(end)
    offsets = [delta[j] if j in fixed else 0.0 for j in anchors]
    delta[start : end + 1] -= np.interp(t[start : end + 1], t[anchors], offsets)
    if end < len(t) - 1:
        delta[end:] = (t[-1] - t[end:]) / (t[-1] - t[end]) * delta[end]
    bounded = np.clip(delta, lo, hi)
    limited |= bool(np.any(abs(bounded - delta) > 1e-6))
    bounded[: start + 1] = 0
    for j in fixed:
        bounded[j] = 0
    extra = np.outer(bounded, ratio)
    r["zero_A"] += extra
    r["coilTraces_A"] = base + extra
    amps = None
    eddy = np.zeros_like(t)
    if wall is not None:
        amps = wall.replay(t, r["coilTraces_A"], names, phi)
        eddy = amps @ m_wall
    # 法拉第定律给出供给伏秒 = 初始外磁通 − 当前外磁通。自感项已在需求侧计算。
    cs_flux = mutual[cs] * r["coilTraces_A"][:, cs]
    pf_flux = r["coilTraces_A"] @ mutual - cs_flux

    def consumption(values):
        return values[start] - values

    supply = consumption(cs_flux + pf_flux + eddy)
    error = required - supply
    r["cs"] = {
        "point_m": center,
        "basis_A": basis,
        "mutual_H": gain,
        "coilMutual_H": mutual,
        "endIndex": end,
        "reset_s": t[-1] - t[end],
        "limited": bool(limited),
        "wallCoupled": wall is not None,
        "inductive_Wb": q["L_H"] * (r["Ip_A"] - r["Ip_A"][start]),
        "cs_Wb": consumption(cs_flux),
        "pf_Wb": consumption(pf_flux),
        "wall_Wb": consumption(eddy),
        "supply_Wb": supply,
        "error_Wb": error,
        "peakError_Wb": np.max(abs(error[start : end + 1])),
    }
    return amps
