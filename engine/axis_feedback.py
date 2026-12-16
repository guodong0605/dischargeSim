"""离线电源外环使用的磁轴测量。每次调用求一次自由边界 GS 平衡。

示例：
    sensor = AxisSensor(ip_request, design, kernel, wall)
    sample = sensor.measure(i, Ip_A, coil_A, wall_A)
    if sample["valid"]:
        error_m = target_R - sample["R_m"]

输入电流单位为 A。设计给出剖面形状，电路仿真的 Ip 决定电流密度积分。
只有收敛解才返回磁轴和 LCFS 内外半径。反馈周期属于仿真时间。
"""

import numpy as np
from scipy.interpolate import RectBivariateSpline
from threadpoolctl import threadpool_limits

from .data import fingerprint, read
from .discharge import profile_at
from .evolution import solve_frame
from .geometry import mesh


def frame_inputs(ip_request, design):
    """反馈测量和单帧复核共用同一份装置、剖分、起算电流和电源接线。"""
    from .power import currents, parameters

    defaults = read("defaults")
    q = {**defaults["ip"], **ip_request.get("params", {})}
    if "mesh" in ip_request:
        q["factor"] = ip_request["mesh"].get("factor", defaults["mesh"]["factor"])
    d = ip_request.get("machine") or read("machine")
    if "coilTraces_A" not in design or "componentIp_A" not in design:
        raise ValueError("请先生成含关键平衡的 Ip 设计波形")
    if design.get("geometry") != fingerprint(d):
        raise ValueError("装置几何与 Ip 设计不一致，请重新计算波形")
    case = dict(
        ip_request.get("case") or read("case"),
        grid=design["grid"],
        bounds=design["bounds"],
    )
    threshold = q.get("min_ip_A", 20000)
    if not np.isfinite(threshold) or threshold < 0:
        raise ValueError("平衡起算电流应为非负有限值（A）")
    supplies = parameters()["coilNames"]
    times, traces = currents(design, supplies)
    return d, case, q, supplies, times, traces


def frame_plasma(plan, index, case, q, ip):
    """剖面权重按设计 Ip 归一化，电流幅值取本次求解的 Ip。返回剖面及跳过原因。"""
    threshold = q.get("min_ip_A", 20000)
    if not np.isfinite(ip):
        return None, "Ip 无效"
    if ip == 0:
        return None, "Ip 为零，不计算等离子体平衡"
    if abs(ip) + 1e-7 < threshold:
        return None, f"|Ip| 低于起算值 {threshold / 1000:g} kA，跳过自由边界回算"
    target = plan["Ip_A"][index]
    if target == 0:
        return None, "该时刻设计 Ip 为零，缺少电流剖面"
    references = {s["expected"]: s for s in plan["stages"] if s.get("expected")}
    timeline = q["timeline"]
    references.setdefault("limiter", timeline.get("limiter_case", case))
    references.setdefault("divertor", timeline.get("divertor_case", case))
    weights = np.asarray(plan["componentIp_A"][index]) / target
    refs = []
    for key, weight in zip(plan["componentKeys"], weights):
        if weight and key not in references:
            raise ValueError(f"Ip 设计缺少 {key} 的电流剖面，请重新计算波形")
        refs.append(references.get(key, case))
    return profile_at(refs, weights, ip), ""


class AxisSensor:
    """按时间顺序测量磁轴，复用调用者的 Kernel、涡流代理和前一收敛帧。"""

    def __init__(self, ip_request, design, k, wall):
        self.d, self.case, self.q, self.supplies, self.times, _ = frame_inputs(
            ip_request, design
        )
        self.design = design
        self.k = k
        self.wall = wall
        self.previous = None
        # 真空室高度约为径向宽度的两倍。只缩减默认网格的径向点数，使两方向
        # 步长接近，并保持上下偏滤器附近的垂直分辨率。最终复核仍用原设计网格。
        nr, nz = design["grid"]
        self.grid = [min(nr, 64), min(nz, 128)]
        self.case["grid"] = self.grid
        self.points = mesh(self.case)[0]

    def _wall_psi(self, amps):
        """涡流磁通先在代理的原网格上计算，再映射到反馈网格。"""
        if self.wall is None:
            if amps is not None:
                raise ValueError("给出了涡流，但未提供涡流代理")
            return None
        psi = self.wall.wall_psi(amps)
        source = self.wall.grid
        if source.shape == self.points.shape and np.array_equal(source, self.points):
            return psi
        spline = RectBivariateSpline(source[:, 0, 1], source[0, :, 0], psi)
        return spline(self.points[:, 0, 1], self.points[0, :, 0])

    @threadpool_limits.wrap(limits=1, user_api="blas")
    def measure(self, index, ip_A, currents_A, wall_A):
        """输入设计时标下标、模拟 Ip、11 路 CS/PF 电流及各涡流回路电流。

        currents_A 可为按接线顺序排列的数组或线圈名到电流的字典。
        输出 valid、磁轴 R_m/Z_m、LCFS 的 Rmin_m/Rmax_m 及求解状态。
        """
        sample = {
            "time_s": float(self.times[index]),
            "Ip_A": float(ip_A) if np.isfinite(ip_A) else None,
            "valid": False,
            "converged": False,
            "type": "unresolved",
            "R_m": None,
            "Z_m": None,
            "Rmin_m": None,
            "Rmax_m": None,
            "steps": 0,
            "warm": False,
            "grid": self.grid,
        }
        # 无效帧不能作为控制量，也不能用上一次位置代替。下次测量将独立起算。
        previous, self.previous = self.previous, None
        plasma, reason = frame_plasma(self.design, index, self.case, self.q, ip_A)
        if reason:
            sample.update(reason=reason, type="off" if ip_A == 0 else "startup")
            return sample
        if isinstance(currents_A, dict):
            currents_A = [currents_A.get(name) for name in self.supplies]
        values = np.asarray(currents_A, dtype=float)
        if values.shape != (len(self.supplies),) or not np.isfinite(values).all():
            sample["reason"] = "磁轴测量需要 CS 和 PF1 至 PF10 的 11 路电流"
            return sample
        coils = dict.fromkeys(self.design["coilNames"], 0.0)
        coils.update(zip(self.supplies, values))
        node = dict(self.case, currents_A=coils, plasma=plasma)
        # EC 小电流的截面较窄，迭代慢。限制单帧开销时仍沿用原有收敛标准。
        budget = 160 if abs(ip_A) <= 40000 else 48
        options = dict(self.q, steps=min(budget, self.q.get("steps", budget)))
        try:
            psi = self._wall_psi(wall_A)
            sol, tries = solve_frame(self.d, node, self.k, options, previous, psi)
        except (ValueError, np.linalg.LinAlgError) as exc:
            sample["reason"] = str(exc)
            return sample
        sample.update(
            steps=sum(attempt["steps"] for attempt in tries),
            warm=tries[-1]["warm"],
            reason=tries[-1]["reason"],
        )
        if sol is None:
            return sample
        radius = sol["boundary"][:, 0]
        sample.update(
            valid=True,
            converged=True,
            type=sol["type"],
            R_m=float(sol["axis"][0]),
            Z_m=float(sol["axis"][1]),
            Rmin_m=float(radius.min()),
            Rmax_m=float(radius.max()),
        )
        self.previous = sol
        return sample
