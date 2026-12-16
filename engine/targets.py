"""固定边界的几何输入。例 build_boundary(machine, read("divertor")["controls"])。
坐标单位 m。普通点和主 X 点依次围成 LCFS，打击点和次级 X 点只参加外场拟合。
"""

import numpy as np
import shapely as shp


def build_boundary(d, controls):
    """分段三次 Hermite 插值。普通节点共享切向量，X 点两侧分别取单侧切向量。"""
    points = [dict(p) for p in controls]
    nodes = [v for v in points if v["kind"] in ("lcfs", "x")]
    if len(nodes) < 4 or any(
        p["kind"] not in ("x", "lcfs", "strike", "secondary") or not p["weight"] > 0 for p in points
    ):
        raise ValueError("需要至少 4 个闭合边界点，各控制点权重必须为正")
    for p in points:
        if p["kind"] == "strike":
            plates = shp.MultiLineString(list(d["divertor"].values()))
            if plates.is_empty:
                raise ValueError("本装置没有偏滤器靶板")
            pt = shp.Point(p["r"], p["z"])
            target = min(plates.geoms, key=lambda line: line.distance(pt))
            p["r"], p["z"] = target.interpolate(target.project(pt)).coords[0]
    xy = np.array([[p["r"], p["z"]] for p in nodes])
    curve = []
    t = np.arange(20)[:, None] / 20
    for i, a in enumerate(xy):
        j = (i + 1) % len(xy)
        b = xy[j]
        m = b - a if nodes[i]["kind"] == "x" else (b - xy[i - 1]) / 2
        n = b - a if nodes[j]["kind"] == "x" else (xy[(j + 1) % len(xy)] - a) / 2
        curve.extend(a + (b - a) * t * t * (3 - 2 * t) + m * t * (1 - t) ** 2 - n * t * t * (1 - t))
    poly = shp.Polygon(curve)
    if not poly.is_valid or poly.area < 1e-4 or np.min(np.array(curve)[:, 0]) <= 0:
        raise ValueError("拟合曲线存在交叉、重合或半径越界，请调整控制点顺序")
    return np.array(curve), points


def iteration_frame(grid, number, psi, info, gs):
    """只传真实迭代的磁面折线及残差，避免逐帧传输完整二维磁通。"""
    from .field_views import inner_levels
    from .geometry import contours

    levels = info["axisPsi"] + inner_levels(preview=True) * (info["edgePsi"] - info["axisPsi"])
    lines = contours(grid, psi, levels)
    return {
        "step": int(number),
        "gs": gs,
        "axis": info["axis"],
        "xpoints": info.get("xpoints", []),
        "boundary": info.get("boundary"),
        "lines": [v[::2].round(5) for v in lines],
    }
