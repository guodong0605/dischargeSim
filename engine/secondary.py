"""核对时序中次级 X 点目标。只对已收敛的自由边界场做局部检查。

示例 checks = check_secondary(machine, grid, solution, stage["secondaryTargets"])
坐标用 m，磁场用 T，磁通差用 Wb/rad。只报告附近的独立鞍点，不改变主 LCFS 分类。
"""

import numpy as np
import shapely as shp
from scipy.interpolate import RectBivariateSpline

from .topology import stationary


def check_secondary(machine, grid, solution, targets):
    """返回各目标处的极向场、磁通差及附近的候选鞍点。找不到时保留空值。"""
    r, z = grid[0, :, 0], grid[:, 0, 1]
    sp = RectBivariateSpline(r, z, solution["psi"].T)
    h = np.array([r[1] - r[0], z[1] - z[0]])
    radius = 2 * np.linalg.norm(h)
    vessel = shp.Polygon(machine["vessel"]["inner"])
    plasma = shp.Polygon(solution["boundary"])
    rows = []
    for target in targets:
        a, b = target
        row = {"target_m": target, "radius_m": radius, "saddle_m": None}
        rows.append(row)
        if not (r[0] < a < r[-1] and z[0] < b < z[-1]):
            row["outsideGrid"] = True
            continue
        # B_R = -ψ_Z/R，B_Z = ψ_R/R。小场值本身不足以判断存在 X 点。
        row["Bp_T"] = np.hypot(sp.ev(a, b, dy=1), sp.ev(a, b, dx=1)) / a
        row["delta_Wb_rad"] = sp.ev(a, b) - solution["edgePsi"]
        # 从目标及相邻网格试探，排除主 X 点、磁岛内部和真空室外的驻点。
        # 搜索范围只随当前网格分辨率确定，不能据此判断偏滤器腿的磁面连接。
        for ij in [(0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)]:
            ok, p, hessian = stationary(sp, target + h * ij)
            if not ok or np.linalg.det(hessian) >= 0:
                continue
            if not (r[0] < p[0] < r[-1] and z[0] < p[1] < z[-1]):
                continue
            dist = np.linalg.norm(p - target)
            if dist > radius or dist >= row.get("distance_m", np.inf):
                continue
            if not shp.contains_xy(vessel, *p) or shp.intersects_xy(plasma, *p):
                continue
            if any(np.linalg.norm(p - x) < min(h) for x in solution["xpoints"]):
                continue
            row.update(saddle_m=p, distance_m=dist, saddleDelta_Wb_rad=sp.ev(*p) - solution["edgePsi"])
    return rows
