"""给定总磁通，在实际限制器内识别主磁岛。例 finder=Topology(grid,limiter)；
finder.trace(psi,[R0,Z0],sign,radius) 返回磁轴、LCFS、有效 X 点和几何质量标志。
"""

import numpy as np
import shapely as shp
from scipy import ndimage as nd
from scipy.interpolate import RectBivariateSpline
from scipy.optimize import root

from .geometry import contours


def component(mask, position):
    labels, _ = nd.label(mask)
    index = labels[position]
    return (labels == index) & mask


def stationary(spline, guess):
    """在网格极值附近用磁通一阶导数定位驻点，以 Hessian 区分 O 点和鞍点。"""

    def grad(x):
        return [spline.ev(*x, dx=1), spline.ev(*x, dy=1)]

    pt = root(grad, guess)
    r, z = pt.x
    h = np.array(
        [
            [spline.ev(r, z, dx=2), spline.ev(r, z, dx=1, dy=1)],
            [spline.ev(r, z, dx=1, dy=1), spline.ev(r, z, dy=2)],
        ]
    )
    return pt.success, pt.x, h


class Topology:
    def __init__(self, grid, limiter, refine_x=False):
        # 固定域外场复核和自由边界在临界点附近细分等值线。反演保留原网格选项。
        self.refine_x = refine_x
        self.grid = grid
        self.R, self.Z = grid[:, :, 0], grid[:, :, 1]
        self.r, self.z = self.R[0], self.Z[:, 0]
        self.h = np.array([np.diff(self.r)[0], np.diff(self.z)[0]])
        self.vessel = shp.Polygon(limiter)
        self.inside = shp.intersects_xy(self.vessel, self.R, self.Z)
        self.inside[[0, -1], :] = False
        self.inside[:, [0, -1]] = False
        p = np.array(self.vessel.exterior.coords)
        self.wall = np.vstack(
            [
                np.linspace(a, b, int(np.ceil(np.linalg.norm(b - a) * 3 / min(self.h))), endpoint=False)
                for a, b in zip(p, p[1:])
            ]
        )
        self.indices = ((self.wall - grid[0, 0]) / self.h).T[::-1]

    def _x_grid(self, spline, saddles):
        """在鞍点附近插入局部坐标线，按求驻点所用的同一磁通样条取值。

        等值线算法在单元内作线性插值。若 X 点位于两行之间，粗网格上的临界
        等值线可能连通到私有磁通区。加入鞍点本身和其附近两格的细分坐标，
        避免直接改用距离 X 点数厘米的内磁面。GS 差分网格和电流积分面积不变。
        """
        def refine(axis, points, step):
            local = (points[:, None] + step * np.arange(-12, 13) / 6).ravel()
            return np.unique(np.r_[axis, local[(local > axis[0]) & (local < axis[-1])]])

        x = np.array(saddles)
        r = refine(self.r, x[:, 0], self.h[0])
        z = refine(self.z, x[:, 1], self.h[1])
        return np.stack(np.meshgrid(r, z), -1), spline(r, z).T

    def trace(self, psi, hint, sign, radius):
        """从磁轴逐步降低带符号的磁通，优先选主岛可达的第一处限制器接触或 X 点。"""
        s = psi * sign
        sp = RectBivariateSpline(self.r, self.z, s.T)
        dist = np.hypot(self.R - hint[0], self.Z - hint[1])
        choices = np.argwhere((s == nd.maximum_filter(s, 3)) & self.inside & (dist <= radius))
        for ij in sorted(choices, key=lambda ij: dist[tuple(ij)]):
            pos = tuple(ij)
            # 与 srt.findAxis 一致，用相邻九点拟合二次曲面，避免样条与二次拟合混用。
            i, j = pos
            xy = self.grid[i - 1 : i + 2, j - 1 : j + 2].reshape(9, 2) - self.grid[pos]
            x, y = xy.T
            design = np.column_stack([np.ones(9), x, y, x * x / 2, x * y, y * y / 2])
            c = np.linalg.lstsq(design, s[i - 1 : i + 2, j - 1 : j + 2].ravel(), rcond=None)[0]
            h = np.array([[c[3], c[4]], [c[4], c[5]]])
            if np.linalg.eigvalsh(h)[1] < 0:
                shift = np.linalg.solve(h, -c[1:3])
                if np.all(abs(shift) <= self.h):
                    axis = self.grid[pos] + shift
                    peak = c[0] + 0.5 * c[1:3] @ shift
                    break
        else:
            raise ValueError("限制器内未找到主磁轴，请核对外场与 Ip")
        span = peak - s[self.inside].min()
        lo, hi = s.min(), s[pos]
        for _ in range(22):
            lev = (lo + hi) / 2
            if component(s >= lev, pos)[~self.inside].any():
                lo = lev
            else:
                hi = lev
        region = component(s >= hi, pos)
        near = nd.map_coordinates(region.astype(float), self.indices, order=1) > 0.02
        contact = np.max(sp.ev(*self.wall[near].T)) if near.any() else -np.inf
        # 仅在梯度两个分量都变号的网格单元求鞍点。独立的线圈岛不参与边界分类。
        changes = self.inside & nd.maximum_filter(region, 7)
        for g in np.gradient(s):
            changes &= (nd.minimum_filter(g, 3) <= 0) & (nd.maximum_filter(g, 3) >= 0)
        saddles = []
        for guess in self.grid[changes]:
            ok, p, h = stationary(sp, guess)
            if not ok or np.linalg.norm((p - guess) / self.h) > 2 or np.linalg.det(h) >= 0:
                continue
            if not shp.intersects_xy(self.vessel, *p):
                continue
            if any(np.linalg.norm(p - v) <= 1e-5 for _, v in saddles):
                continue
            level = float(sp.ev(*p))
            tol = max(0.002 * span, 3 * abs(np.diag(h)) @ (self.h**2))
            if level >= peak or level < contact - 1e-10 * span or abs(level - hi) > tol:
                continue
            # hi 是粗网格上主岛刚好不再触壁的磁通。由于网格离散，鞍点处的
            # 连续磁通可能略小于 hi。只在检查连通性时从两者中较高的一侧靠近，
            # 真实的分离面磁通仍取样条驻点值，不能直接以 hi 代替。
            inner = max(level, hi) if self.refine_x else level
            island = component(s >= inner + max(0.02 * tol, 1e-6 * span), pos)
            if island[~self.inside].any() or not np.any(
                island & (np.hypot(self.R - p[0], self.Z - p[1]) < 2 * np.linalg.norm(self.h))
            ):
                continue
            saddles.append((level, p))
        edge = max((v for v, p in saddles), default=contact)
        active_span = peak - edge if self.refine_x else span
        active = [p for v, p in saddles if edge - v < 0.002 * active_span]
        kind = "limiter"
        if active:
            heights = [p[1] for p in active]
            kind = "double-null" if min(heights) < axis[1] < max(heights) else "single-null"
        if not np.isfinite(edge):
            edge, kind = hi, "unresolved"
        if edge >= peak:
            raise ValueError("磁通跨度不足，无法区分磁轴和边界")
        grid, field = self.grid, s
        inner_step = 1e-5 if active else 0
        if active and self.refine_x:
            grid, field = self._x_grid(sp, active)
            inner_step = 1e-9
        for j in range(12):
            offset = (inner_step + j * 0.0004) * span
            lines = contours(grid, field, [edge + offset])
            closed = [
                l
                for l in lines
                if len(l) > 4
                and np.linalg.norm(l[0] - l[-1]) < 1e-7
                and shp.contains_xy(shp.Polygon(l), *axis)
            ]
            # 离散等值线在鞍点可能连到私有磁通区，甚至绕远处线圈闭合。
            # 穿墙的分支不能用来更新 Jφ，向轴侧移动一小步后重新追踪。
            if active:
                closed = [
                    p
                    for p in closed
                    if shp.distance(self.vessel, shp.points(p)).max() <= min(self.h) / 4
                ]
            if closed:
                break
        else:
            raise ValueError("临界磁面未形成包围主磁轴的闭合曲线")
        line = max(closed, key=lambda l: shp.Polygon(l).area)
        pts = shp.points(line)
        gap = shp.distance(self.vessel.exterior, pts).min()
        penetration = shp.distance(self.vessel, pts).max()
        tol = min(self.h) / 4
        valid = kind != "unresolved" and penetration <= tol and (active or gap <= tol)
        if not valid:
            kind = "unresolved"
        mask = shp.intersects_xy(shp.Polygon(line), self.R, self.Z) & self.inside
        info = dict(
            axis=axis,
            axisPsi=peak * sign,
            edgePsi=edge * sign,
            boundary=line,
            type=kind,
            xpoints=active,
            contact_m=gap,
            penetration_m=penetration,
            traceOffset=offset,
        )
        return info, mask
