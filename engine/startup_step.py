"""启动反演的单步线性化。只计算试探方向，不替代完整网格的 GS 求解。

示例见 startup_inverse.py 的 fit_stage。传入当前总磁通、等离子体电流、涡流模态，
返回剖面基函数、考虑磁面移动后的剖面响应和涡流响应，单位分别为 A、A、A/kA。
"""

import numpy as np
from scipy import sparse
from scipy.interpolate import RectBivariateSpline
from scipy.ndimage import map_coordinates


class FluxTangent:
    """用稀疏插值估计电流变化引起的磁面移动。14×25 辅助格点只用于生成迭代方向。"""

    def __init__(self, grid, kernel, nr=14, nz=25):
        """grid 为完整 [Z,R,2] 网格，kernel 提供单位圆环格林函数，磁通为 Wb/rad。"""
        self.origin = grid[0, 0]
        self.size = np.array([nr, nz])
        self.h = (grid[-1, -1] - self.origin) / (self.size - 1)
        axes = [np.linspace(lo, hi, n) for lo, hi, n in zip(self.origin, grid[-1, -1], self.size)]
        nodes = np.stack(np.meshgrid(*axes), -1).reshape(-1, 2)
        core = 0.29 * self.h.mean()
        self.green = np.array([kernel.rings(nodes, [[r, z, 1, core]])[:, 2] for r, z in nodes])
        self.interp = self.interpolate(grid.reshape(-1, 2))

    def interpolate(self, points):
        """双线性插值。转置作用在细网格电流上，保持环向总电流。"""
        pos = (points - self.origin) / self.h
        cells = np.clip(pos.astype(int), 0, self.size - 2)
        x, z = (pos - cells).T
        nr = self.size[0]
        cols = (cells[:, 1] * nr + cells[:, 0])[:, None] + [0, 1, nr, nr + 1]
        values = np.column_stack(((1 - x) * (1 - z), x * (1 - z), (1 - x) * z, x * z))
        return sparse.csr_matrix(
            (values.ravel(), cols.ravel(), 4 * np.arange(len(pos) + 1)),
            shape=(len(pos), int(np.prod(self.size))),
        )

    def response(self, top, field, info, active, currents, mode_psi, powers, fractions):
        """对当前主磁岛线性化，保持实测总 Ip。currents 是完整网格每格的安培数。"""
        ip = currents.sum()
        r = top.R[active]
        span = info["axisPsi"] - info["edgePsi"]
        u = np.clip((field[active] - info["edgePsi"]) / span, 1e-12, 1)
        # u = 1-ψN。两组基对应 R p′ 和 FF′/(μ₀R)，每列归一到同一实测 Ip。
        order = np.tile(powers, 2)
        shape = 1 - (1 - u[:, None]) ** order
        B = np.column_stack([ratio for ratio in (r, 1 / r) for _ in powers]) * shape**1.5
        B *= ip / B.sum(axis=0)
        derivative = B * 1.5 * order * (1 - u[:, None]) ** (order - 1) / (shape * span)

        # 在接触点或 X 点取边界磁通增量。磁轴位置的一阶移动不改变驻点处磁通。
        if info["xpoints"]:
            edge = info["xpoints"][0]
        else:
            spline = RectBivariateSpline(top.r, top.z, field.T)
            edge = top.wall[np.argmin(abs(spline.ev(*top.wall.T) - info["edgePsi"]))]
        edge_values = self.interpolate(np.array([edge])).toarray()[0]
        edge_index = ((edge - self.origin) / top.h)[::-1, None]
        wall_edge = np.array([map_coordinates(m, edge_index, order=1)[0] for m in mode_psi])

        def change(diff):
            """diff 已减去边界增量。再减去跨度变化和归一化项，故每列电流增量之和为零。"""
            du = diff - u[:, None] * diff[np.argmax(u)]
            return (derivative @ fractions)[:, None] * du - B @ (
                fractions[:, None] * (derivative.T @ du)
            ) / ip

        local = self.interp[active.ravel()]
        cols = np.unique(np.r_[local.indices, np.flatnonzero(edge_values)])
        T = local[:, cols]
        D = change(T.toarray() - edge_values[cols])
        W = change(mode_psi[:, active].T - wall_edge)
        # 线性化后 δI = δI源 + D δψ，δψ = G δI。在辅助网格解小矩阵，
        # 旧电流仍按完整掩膜投影，避免丢掉刚刚移出磁面的电流。
        G = self.green[np.ix_(cols, cols)]
        direct = np.column_stack([B, W])
        rhs = G @ (T.T @ direct)
        rhs[:, : len(fractions)] -= (self.green[cols] @ (self.interp.T @ currents.ravel()))[:, None]
        increment = np.linalg.solve(np.eye(len(cols)) - G @ (T.T @ D), rhs)
        total = direct + D @ increment
        return B, total[:, : len(fractions)], total[:, len(fractions) :]
