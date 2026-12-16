"""放电设计中的真空室涡流与壁磁通。例 t、Ic、names 取自放电设计结果。

    wall = RampWall(machine, case, kernel)
    I = wall.replay(t, Ic, names)             # 时间 × 原生壁段，A
    psi = wall.wall_psi(I[i])               # 当前平衡网格的 ψ，Wb/rad
    delta = wall.plasma_flux(J1 - J0)       # 等离子体在各段的磁链增量，Wb
    state, I1 = wall.step(dt, Ic[1]-Ic[0], names, None, delta)

首时刻假定线圈已稳态、壁电流为零。预充磁实际爬升若也要计入，需从爬升前给出电流。
线圈电流与等离子体壁磁链在相邻输入点间按线性变化处理，不要求等间隔采样。
"""

import hashlib
from functools import cached_property

import h5py
import numpy as np

from . import greens
from .data import fingerprint, read
from .geometry import bands, mesh
from .shots import strip


def _saved_mutual(geometry, grid, radius, cells, strips):
    """只复用同一装置、数值核、平衡网格和原生壁段的等离子体到壁互感，单位 H。"""
    nz, nr = grid.shape[:2]
    for path in sorted(greens.OUTPUT_DIR.glob("greens_*.h5"), reverse=True):
        try:
            with h5py.File(path, "r") as h:
                a = h.attrs
                if (
                    not a.get("complete")
                    or a.get("schema") != greens.SCHEMA
                    or a.get("geometry_sha256") != geometry
                    or a.get("kernel_sha256") != greens.KERNEL_SHA256
                ):
                    continue
                ds = h["matrices/plasma_wall"]
                if ds.shape != (len(cells), nz * nr) or ds.attrs["unit"] != "H":
                    continue
                if (
                    not np.array_equal(h["plasma/r_m"][:], grid[0, :, 0])
                    or not np.array_equal(h["plasma/z_m"][:], grid[:, 0, 1])
                    or abs(h["plasma"].attrs["core_m"] - radius) > 1e-14
                    or not np.array_equal(h["wall/polygon"][:], [c["polygon"] for c in cells])
                    or not np.array_equal(h["wall/filaments"][:], np.vstack(strips))
                    or not np.array_equal(h["wall/offset"][:], np.cumsum([0] + [len(s) for s in strips]))
                ):
                    continue
                matrix = ds[:]
                digest = hashlib.sha256(np.ascontiguousarray(matrix.T, dtype="<f8")).hexdigest()
                if digest == ds.attrs["sha256"]:
                    return matrix, path.name
        except (OSError, KeyError, ValueError):
            # 文件夹中可并存不同剖分、只生成部分矩阵的文件。
            continue
    return None, None


class RampWall:
    """按名称接收线圈电流，按代理原生壁段排列电流和磁链。默认 64 模态、100 段。"""

    def __init__(self, d, case, k, model=None):
        """d 为装置字典，case 提供 grid、bounds，k 为本次计算的 Kernel 实例。"""
        m = read("proxy64") if model is None else model
        self.geometry = fingerprint(d)
        if m["geometry"] != self.geometry or m["coilNames"] != [c["name"] for c in d["coils"]]:
            raise ValueError("装置几何或线圈顺序与壁电流代理不匹配")
        # 代理按 0.1 m 上限生成。界面显示可重新剖分，计算耦合必须回到标定的原生壁段。
        self.cells = bands(d["vessel"], 0.1)
        self.centers_m = np.asarray([c["center"] for c in self.cells])
        a, b, c, e = np.array([cell["polygon"] for cell in self.cells]).transpose(1, 0, 2)
        self.dl_m = np.linalg.norm((b + c - a - e) / 2, axis=1)
        if (
            len(self.cells) != len(m["centers_m"])
            or not np.allclose(self.centers_m, m["centers_m"], rtol=0, atol=1e-12)
            or not np.allclose(self.dl_m, m["dl_m"], rtol=0, atol=1e-12)
        ):
            raise ValueError("真空室壁段的中心、长度或顺序与标定代理不一致")
        self.grid, self.area = mesh(case)
        self.k = k
        self.coil_names = m["coilNames"]
        if "fromCoil" not in m:
            m = greens.complete_proxy(d, m)
        self.from_coil = np.asarray(m["fromCoil"])
        self.from_flux = np.asarray(m["fromFlux"])
        self.to_wall = np.asarray(m["toWall"])
        self.tau = np.asarray(m["tau_s"])
        self.dt_ref = m["dt_s"]

    @cached_property
    def _coupling(self):
        """首次要求磁链或网格磁通时才读矩阵。仅算线圈驱动的壁电流无需网格互感。"""
        radius = 0.23 * min(self.grid[1, 1] - self.grid[0, 0])
        strips = [strip(cell) for cell in self.cells]
        matrix, source = _saved_mutual(self.geometry, self.grid, radius, self.cells, strips)
        if matrix is not None:
            return matrix, source
        # 互易性允许将每个壁段通 1 A，一次求整张网格的 ψ。整圈磁链为 2πψ。
        # 与 greens.generate 保持同一重合点处理半径，非重合时半径不参与计算。
        points = self.grid.reshape(-1, 2)
        matrix = np.empty((len(strips), len(points)))
        for i, src in enumerate(strips):
            src[:, 3] = radius
            matrix[i] = 2 * np.pi * self.k.rings(points, src)[:, 2]
        return matrix, "现场计算"

    @property
    def source(self):
        """互感矩阵来源，返回匹配的 HDF5 文件名或“现场计算”标记。"""
        return self._coupling[1]

    def plasma_flux(self, J):
        """输入 Jφ[Z,R]（A/m²）或一组这样的帧，输出各壁段的整圈磁链（Wb）。"""
        current = np.asarray(J, dtype=float)
        if current.shape[-2:] != self.grid.shape[:2] or not np.isfinite(current).all():
            raise ValueError("等离子体电流密度须按当前网格的 Z 行、R 列给出，且各点均有效")
        # 面积只乘一次，环向电流穿过的是 R-Z 截面，无需再乘 2πR。
        amps = current.reshape(*current.shape[:-2], -1) * self.area
        return amps @ self._coupling[0].T

    def wall_psi(self, Iwall_A):
        """输入一个时刻的原生壁段电流（A），返回可直接叠加到外场的 ψ[Z,R]（Wb/rad）。"""
        current = np.asarray(Iwall_A, dtype=float)
        if current.shape != (len(self.cells),) or not np.isfinite(current).all():
            raise ValueError("请按代理原生顺序提供一个时刻的全部壁段电流")
        flux = current @ self._coupling[0]
        return flux.reshape(self.grid.shape[:2]) / (2 * np.pi)

    def _gain(self, coilNames):
        """选取给定线圈对应的增益列。允许只给部分线圈，其余线圈视作电流不变。"""
        if len(set(coilNames)) != len(coilNames) or not set(coilNames) <= set(self.coil_names):
            raise ValueError("设计波形包含重名或未知的线圈")
        return self.from_coil[:, [self.coil_names.index(name) for name in coilNames]]

    def replay(self, time_s, coilTraces_A, coilNames, phi_Wb=None):
        """用 Rust 从稳态首帧递推。线圈电流和可选等离子体壁磁链均按时间排列，返回各段 A。"""
        t = np.asarray(time_s, dtype=float)
        drive = np.asarray(coilTraces_A, dtype=float)
        if t.ndim != 1 or len(t) < 2 or drive.shape != (len(t), len(coilNames)):
            raise ValueError("至少需要两个递增时刻和对应的线圈电流矩阵（时间 × 线圈）")
        gain = self._gain(coilNames)
        if phi_Wb is not None:
            if np.shape(phi_Wb) != (len(t), len(self.cells)):
                raise ValueError("等离子体壁磁链应按时间 × 原生壁段排列，单位 Wb")
            drive = np.column_stack([drive, phi_Wb])
            gain = np.column_stack([gain, self.from_flux])
        modes = self.k.replay(t, drive, self.tau, gain, self.dt_ref)
        return modes @ self.to_wall.T

    def step(self, dt_s, delta_coils_A, coilNames, state=None, delta_phi_Wb=None):
        """从上一已接受状态推进一个时间间隔，返回新模态状态和各壁段电流 A。

        增量均取当前值减前一时刻值。首步 state 可省略。同一物理时刻内迭代 J 时，
        始终传入上一个时刻的 state 和相对上一时刻的增量，收敛后才接受新状态。
        """
        if not np.isfinite(dt_s) or dt_s <= 0:
            raise ValueError("涡流递推的时间间隔必须为正数，单位 s")
        drive = self._gain(coilNames) @ np.asarray(delta_coils_A)
        if delta_phi_Wb is not None:
            drive += self.from_flux @ np.asarray(delta_phi_Wb)
        # 与 src/wall.rs 一致。标定增益含参考步长的积分因子 f(q)=(1-exp(-q))/q。
        # 实际时间步长只改变该积分因子及旧模态的指数衰减，不重新标定增益。
        q = dt_s / self.tau
        if abs(dt_s - self.dt_ref) >= 1e-12:
            q0 = self.dt_ref / self.tau
            drive *= (np.expm1(-q) / q) / (np.expm1(-q0) / q0)
        if state is not None:
            drive += np.exp(-q) * state
        return drive, self.to_wall @ drive
