"""单帧偏滤器磁拓扑复核。输入 R、Z (m)、ψ[Z,R] (Wb/rad) 和已求出的主边界。

示例 result.update(divertor_view(r, z, psi, solution, machine))。反演与 EFIT 各用自己的网格和
磁通归一化。结果只用于绘图和比较，绝不把偏滤器内的外部鞍点送回 GS 电流掩膜。
"""

import contourpy
import numpy as np
import shapely as shp
from scipy import ndimage as nd
from scipy.interpolate import RectBivariateSpline
from shapely.ops import substring

from .topology import stationary


def find_saddles(r, z, spline, vessel):
    """在整个真空室内找 ∇ψ=0、Hessian 行列式为负的点。限制器外也可能有磁零点。"""
    candidates = np.ones((len(z), len(r)), dtype=bool)
    for derivative in (spline(r, z, dx=1).T, spline(r, z, dy=1).T):
        candidates &= (nd.minimum_filter(derivative, 3) <= 0) & (nd.maximum_filter(derivative, 3) >= 0)
    step = np.array([r[1] - r[0], z[1] - z[0]])
    points = []
    for i, j in np.argwhere(candidates):
        guess = np.array([r[j], z[i]])
        ok, p, hessian = stationary(spline, guess)
        if not ok or np.linalg.det(hessian) >= 0 or np.linalg.norm((p - guess) / step) > 2:
            continue
        if not (r[0] < p[0] < r[-1] and z[0] < p[1] < z[-1] and shp.intersects_xy(vessel, *p)):
            continue
        if any(np.linalg.norm(p - old) < 1e-5 for old in points):
            continue
        points.append(p)
    return sorted(points, key=lambda p: -p[1])


def _refine(axis, positions):
    """在每个零点附近添加局部坐标，减少等值线算法把交叉支误画成两条圆弧的误差。"""
    step = axis[1] - axis[0]
    extra = (positions[:, None] + step * np.arange(-24, 25) / 12).ravel()
    half_steps = (axis[1:] + axis[:-1]) / 2
    return np.unique(np.r_[axis, half_steps, extra[(extra > axis[0]) & (extra < axis[-1])]])


def _branches(generator, level, point, region, tolerance):
    """只取经过指定鞍点的等磁通线，截取当前偏滤器区域，排除同磁通的远端磁面。"""
    paths = []
    for coords in generator.lines(level):
        if len(coords) < 2:
            continue
        line = shp.LineString(coords)
        if line.distance(point) > tolerance:
            continue
        for part in shp.get_parts(line.intersection(region)):
            if part.length > tolerance and part.distance(point) <= tolerance:
                paths.append(np.asarray(part.simplify(0.0001).coords).round(7))
    return paths


def plate_branches(paths, point, plates):
    """沿每条局部等磁通线从鞍点走到第一次与实体靶板相交处，返回 R、Z 折线（m）。

    同一条等值线可能穿过鞍点，也可能在该点终止。分别向两端查找，避免重复画回到
    主等离子体的分支。没有交点时不外推到靶板，也不把计算包络上的虚拟连线当成靶板。
    """
    branches = []
    for path in paths:
        line = shp.LineString(path)
        start = line.project(point)
        for end in (0, line.length):
            arm = substring(line, start, end)
            if not arm.length:
                continue
            hits = arm.intersection(plates)
            if hits.is_empty:
                continue
            # 按沿支线的弧长选第一个交点，避免把背面或另一块板的交点当成终点。
            stop = min(arm.project(shp.Point(p)) for p in shp.get_coordinates(hits))
            if stop > 0:
                branches.append(np.asarray(substring(arm, 0, stop).coords).round(7))
    return branches


def divertor_view(r, z, psi, info, machine):
    """返回临界点、局部等磁通线 paths、到靶板的分支 plateBranches 和全室边界等值线。"""
    span = info["edgePsi"] - info["axisPsi"]
    if not span:
        return {"divertorNulls": [], "edgeContours": []}
    # 归一化兼容 EFIT 和工作台相反的 ψ 符号。私有磁通区的次级点也可有 ψN < 1。
    spline = RectBivariateSpline(r, z, ((psi - info["axisPsi"]) / span).T)
    vessel = shp.Polygon(machine["vessel"]["inner"])
    limiter = shp.Polygon(machine["limiter"])
    axis_z = info["axis"][1]
    lcfs = shp.Polygon(info["boundary"])
    lo, bottom, hi, top = vessel.bounds
    rows = []
    for p in find_saddles(r, z, spline, vessel):
        level = float(spline.ev(*p))
        active = any(np.linalg.norm(p - x) < 1e-4 for x in info.get("xpoints", []))
        side = 1 if p[1] > axis_z else -1
        height = abs(lcfs.bounds[3 if side > 0 else 1] - axis_z)
        # 只展示靠近分离面磁通、位于上下端部的点。2% 是绘图窗口，与主岛判据分开。
        if not active and (abs(level - 1) > 0.02 or abs(p[1] - axis_z) < 0.75 * height):
            continue
        distance = lcfs.exterior.distance(shp.Point(p))
        rows.append(
            {
                "point_m": p,
                "psiN": level,
                "deltaPsi_Wb_rad": (level - 1) * span,
                "insideLimiter": shp.intersects_xy(limiter, *p),
                "side": "upper" if side > 0 else "lower",
                "role": "active" if active else "near" if distance < 0.1 * height else "outer",
            }
        )
    if not rows:
        return {"divertorNulls": [], "edgeContours": []}

    # 对每侧分别选出近边界点。远端鞍点只有位于同侧近边界点以外才标为次级候选。
    points = np.array([row["point_m"] for row in rows])
    rr, zz = _refine(r, points[:, 0]), _refine(z, points[:, 1])
    generator = contourpy.contour_generator(rr, zz, spline(rr, zz).T)
    # 取 VV 内所有 ψN=1 的分支，最近距离是几何下界，不假定它们与主岛连通。
    edge_lines = [
        shp.LineString(path).intersection(vessel) for path in generator.lines(1.0) if len(path) > 1
    ]
    tolerance = np.hypot(r[1] - r[0], z[1] - z[0]) / 12
    plates = shp.MultiLineString(list(machine.get("divertor", {}).values()))
    for row in rows:
        p = row["point_m"]
        point = shp.Point(p)
        row["edgeGap_m"] = min(
            (path.distance(point) for path in edge_lines if not path.is_empty), default=None
        )
        if row["role"] == "outer" and any(
            other["side"] == row["side"]
            and other["role"] in ("near", "active")
            and abs(other["point_m"][1] - axis_z) < abs(p[1] - axis_z)
            for other in rows
        ):
            row["role"] = "secondary"
        # 局部支线止于 LCFS 半高的 75% 处，避免同一条外层磁面在另一侧重复覆盖主边界。
        if row["side"] == "upper":
            cut = axis_z + 0.75 * (lcfs.bounds[3] - axis_z)
            region = shp.box(lo, cut, hi, top)
        else:
            cut = axis_z + 0.75 * (lcfs.bounds[1] - axis_z)
            region = shp.box(lo, bottom, hi, cut)
        row["paths"] = _branches(generator, row["psiN"], point, vessel.intersection(region), tolerance)
        row["plateBranches"] = plate_branches(row["paths"], point, plates)
    # 同一批折线供前端和距离计算使用。只做低于屏幕分辨率的简化。
    contours = [
        np.asarray(part.simplify(0.0001).coords).round(7)
        for line in edge_lines
        for part in shp.get_parts(line)
        if part.length > 0
    ]
    return {"divertorNulls": rows, "edgeContours": contours}


def compare_saddles(rows, reference):
    """同帧按上、下和近、远分别配对。缺点或同组有多个候选时不强配。"""

    def group(item):
        role = item["role"]
        return item["side"], "primary" if role in ("near", "active") else role

    for row in rows:
        same = [x for x in reference if group(x) == group(row)]
        if len(same) == 1 and sum(group(x) == group(row) for x in rows) == 1:
            row["efitDistance_m"] = np.linalg.norm(row["point_m"] - same[0]["point_m"])
            row["efitPoint_m"] = same[0]["point_m"]
            row["efitPsiN"] = same[0]["psiN"]
            row["efitEdgeGap_m"] = same[0]["edgeGap_m"]
