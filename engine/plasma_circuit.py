"""电源与等离子体之间的集总电路，单位 s、A、H、Ω、Wb。

例：circuit = PlasmaCircuit(ip_request, design, kernel)
    circuit.advance(0, i, coil_output[:i+1])
    ip, wall = circuit.ip[i], circuit.wall_at(i)

以设计的伏秒参考环为回路，电源给出绕组电流。零时刻以前沿用 EC 启动初值，
之后联立求解等离子体电流和真空室模态。磁轴位置由另一模块的 GS 平衡计算。
"""

import numpy as np

from .axis_feedback import frame_inputs
from .geometry import filament
from .ramp_wall import RampWall
from .shots import strip


class PlasmaCircuit:
    def __init__(self, request, design, kernel):
        """准备固定参考环与 11 路电源的互感。设计状态只提供几何、剖面和初值。"""
        d, case, q, names, t, _ = frame_inputs(request, design)
        self.t = t
        self.names = names
        self.start = int(np.searchsorted(t, 0))
        self.end = design["stages"][-1]["index"]
        if self.start >= self.end or abs(t[self.start]) > 1e-10:
            raise ValueError("动态 Ip 需要包含 0 ms 至降流结束的完整波形")
        self.L = q["L_H"]
        self.R = q["R_ohm"]
        if not np.isfinite([self.L, self.R]).all() or self.L <= 0 or self.R < 0:
            raise ValueError("动态 Ip 要求 Lp 为正，Rp 非负")
        self.ip = np.zeros(len(t))
        target = np.asarray(design["Ip_A"])
        self.ip[: self.start + 1] = target[: self.start + 1]
        self.balance = np.zeros(len(t))
        self.wall = None
        self.amps = None
        self.state = None
        self.unit = None
        self.previous_flux = None
        cs = design.get("cs") or {}
        center = cs.get("point_m", q.get("null", {}).get("center", [0.75, 0.0]))
        self.point = np.asarray(center, dtype=float)
        ring = self.point[None, :]
        coils = {v["name"]: v for v in d["coils"]}
        self.m_coil = np.array(
            [
                2
                * np.pi
                * kernel.rings(ring, filament(coils[n], q.get("factor", 1)))[0, 2]
                for n in names
            ]
        )
        if design.get("wall"):
            self.wall = RampWall(d, case, kernel)
            self.amps = np.zeros((len(t), len(self.wall.cells)))
            self.m_wall = np.array(
                [
                    2 * np.pi * kernel.rings(ring, strip(cell))[0, 2]
                    for cell in self.wall.cells
                ]
            )
            if design["wall"]["drive"] == "combined":
                # 从 J/I 的设计模板取得各段单位电流磁链。实际驱动由仿真电流逐步乘回去。
                flux = design["wall"].get("plasmaFlux_Wb")
                if flux is None:
                    raise ValueError("缺少等离子体对涡流回路的磁链，请重新计算 Ip 设计")
                self.unit = np.zeros_like(self.amps)
                valid = np.abs(target) > 1e-7
                self.unit[valid] = np.asarray(flux)[valid] / target[valid, None]
                # 降流到零的端点保留上一刻的形状，允许此刻仍有电流残差。
                if not valid[self.end]:
                    self.unit[self.end] = self.unit[self.end - 1]
                self.previous_flux = self.unit[0] * self.ip[0]

    def wall_at(self, i):
        return None if self.amps is None else self.amps[i]

    def advance(self, start, end, coils):
        """coils 含块首与块末，块首是上一块已接受的状态，避免边界重复积分。"""
        for i in range(start + 1, end + 1):
            dt = self.t[i] - self.t[i - 1]
            di = coils[i - start] - coils[i - start - 1]
            # 先假定本步 Ip 为零，得到线圈驱动、旧壁电流衰减和前一刻等离子体磁链的贡献。
            external = self.m_coil @ di
            mutual = 0.0
            if self.wall is not None:
                change = None if self.unit is None else -self.previous_flux
                state, amps = self.wall.step(dt, di, self.names, self.state, change)
                external += self.m_wall @ (amps - self.amps[i - 1])
                if self.unit is not None:
                    # 1 A 等离子体在这一时间步引起的模态响应，不能再次传入旧状态。
                    ds, da = self.wall.step(
                        dt, np.zeros(len(di)), self.names, None, self.unit[i]
                    )
                    mutual = self.m_wall @ da

            if self.start < i <= self.end:
                # L·ΔIp + Rp·(Ip旧+Ip新)·dt/2 = -ΔΦ外。把壁电流中依赖 Ip新 的部分移到左边。
                half = self.R * dt / 2
                coeff = self.L + half + mutual
                if coeff <= 0:
                    raise ValueError(
                        "等离子体与真空室耦合后有效电感非正，请核对 Lp 和互感"
                    )
                self.ip[i] = ((self.L - half) * self.ip[i - 1] - external) / coeff
                self.balance[i] = (
                    self.L * (self.ip[i] - self.ip[i - 1])
                    + half * (self.ip[i] + self.ip[i - 1])
                    + external
                    + mutual * self.ip[i]
                )

            if self.wall is not None:
                if self.unit is not None:
                    state += ds * self.ip[i]
                    amps += da * self.ip[i]
                    self.previous_flux = self.unit[i] * self.ip[i]
                self.state = state
                self.amps[i] = amps
