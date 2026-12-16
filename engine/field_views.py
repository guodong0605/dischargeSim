"""准备截面绘图数据。场强输入 T，等高线值用 G，磁通始终为 Wb/rad。
例 null_maps(grid, field, local_grid, local_field) 或 flux_layers(grid, psi, info, limiter)。
函数只提取等值线，不修改迭代场、磁轴或 LCFS。
"""

import itertools

import contourpy
import numpy as np
import shapely as shp


def _bands(x, z, values, levels):
    """保留有孔等值带的内外环。前端按奇偶填充规则绘图，线条与色带共用同一组物理值。"""
    cg = contourpy.contour_generator(x, z, values, fill_type="OuterOffset")
    regions = []
    for i, (low, high) in enumerate(itertools.pairwise(levels)):
        # 色标只限制颜色。范围外的点并入首尾色带，原始场和等值线不截断。
        rings, offsets = cg.filled(-np.inf if i == 0 else low, np.inf if i == len(levels) - 2 else high)
        regions.append(
            [ring.round(7) for p, idx in zip(rings, offsets) for ring in np.split(p, idx[1:-1])]
        )
    lines = [
        {"value": v, "paths": [p.round(7) for p in cg.lines(v) if len(p) > 2]} for v in levels[1:-1]
    ]
    return {"levels": levels, "regions": regions, "isolines": lines}


def _step(span):
    """按数据跨度取约 12 个区间，使小场强的级差可读。"""
    raw = span / 12
    decade = 10.0 ** np.floor(np.log10(raw))
    return decade * min([1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10], key=lambda n: abs(n - raw / decade))


def display_levels(limits, inner, magnitude):
    """在色标上下限之间划分等值带。零点附近等间距，两端逐渐加宽。"""
    low, high = limits
    if not np.isfinite([low, high]).all() or high <= low or (magnitude and low < 0):
        raise ValueError("色标上限应大于下限，|Bp| 的下限须非负")
    if low > 0 or high < 0:
        return np.linspace(low, high, 17)

    def side(end):
        if end == 0:
            return np.array([])
        if 6 * inner >= end:
            return np.linspace(0, end, 13)[1:]
        return np.r_[inner * np.arange(1, 7), np.geomspace(6 * inner, end, 9)[1:]]

    return np.r_[-side(-low)[::-1], 0, side(high)]


def null_maps(grid, field, local_grid, local_field, range_G=(-100, 100), bp_range_G=(0, 100)):
    """用独立评价网格确定核心色阶，弱场区等间隔，强场区按几何级数向外延伸。
    全截面用用户选择的场点，放大图用原来校验 |Bp| 的 41×41 个直接计算值。
    """
    maps = {}

    def components(b):
        br, bz = b[:, :, 0] * 1e4, b[:, :, 1] * 1e4
        return {"Br": br, "Bz": bz, "Bp": np.hypot(br, bz)}

    local = components(local_field)
    for name, v in components(field).items():
        core = local[name]
        low, high = core.min(), core.max()
        peak = max(np.max(abs(v)), abs(low), abs(high))
        if peak == 0:
            levels = np.array([0.0])
            detail = {"levels": levels, "regions": [], "isolines": []}
            inner = 1
        else:
            # 局部图以实际最小、最大值为范围，兼顾带直流偏置及全正的分量。
            step = _step(max(high - low, abs(high) * 1e-8, peak * 1e-14))
            a, b = np.floor(low / step), np.ceil(high / step)
            levels = np.arange(a, max(a + 1, b) + 1) * step
            # contourpy 的第一个区间不包括下端点，向外扩一个浮点间隔以包含极小值。
            levels[0] = min(levels[0], np.nextafter(low, -np.inf))
            levels[-1] = max(levels[-1], high)
            detail = _bands(local_grid[0, :, 0], local_grid[:, 0, 1], core, levels)
            # 目标区内的典型场强决定全图中间各级。避免线圈附近的极值吞没零场结构。
            inner = _step(max(2 * np.percentile(abs(core), 88), peak * 1e-9))
        levels = display_levels(bp_range_G if name == "Bp" else range_G, inner, name == "Bp")
        whole = _bands(grid[0, :, 0], grid[:, 0, 1], v, levels)
        maps[name] = {
            **whole,
            "detail": {
                **detail,
                "min_G": low,
                "max_G": high,
                "bounds": [
                    local_grid[0, 0, 0],
                    local_grid[0, -1, 0],
                    local_grid[0, 0, 1],
                    local_grid[-1, 0, 1],
                ],
            },
        }
    return maps


def inner_levels(preview=False):
    """固定域和自由域共用同一组 ψN。以磁轴为 0、LCFS 为 1，在磁轴附近加密。"""
    return np.linspace(0.23, 0.974, 6 if preview else 12) ** 2


def flux_layers(grid, psi, info, limiter, preview=False, fixed_core=None):
    """沿归一化极向磁通取线。只有围绕主磁轴的内侧闭合曲线归入主磁面。
    接触限制器或伸出计算域的线单独绘制。外侧小闭环保留为背景，不标为开放磁力线。
    fixed_core 是给定 LCFS 的域内解。传入时，闭合磁面用该解，其余分支仍用拟合后的全域场。
    """
    if "axisPsi" not in info or info["axisPsi"] == info["edgePsi"]:
        return None
    u = (psi - info["axisPsi"]) / (info["edgePsi"] - info["axisPsi"])
    cg = contourpy.contour_generator(grid[0, :, 0], grid[:, 0, 1], u)
    wall = shp.Polygon(limiter)
    axis = shp.Point(info["axis"])
    closed, closed_levels, opened, external = [], [], [], []
    # 轴附近适当加密，外侧从分离面附近向整个有效场域延伸。
    inside = inner_levels(preview)
    outer = np.linspace(1.025, 1.65, 5 if preview else 12)
    if not preview and np.max(u) > 1.65:
        outer = np.r_[outer, np.geomspace(1.65, np.max(u), 10)[1:]]
    for level in np.r_[inside, outer]:
        for path in cg.lines(level):
            if len(path) < 3:
                continue
            trace = shp.LineString(path)
            if not trace.is_ring or trace.intersects(wall.boundary):
                bucket = opened
            elif level < 1 and shp.Polygon(path).contains(axis):
                if fixed_core is None:
                    closed_levels.append(level)
                    closed.append(
                        np.asarray(trace.simplify(0.0015).coords) if preview else path.round(7)
                    )
                continue
            else:
                bucket = external
            # 简化量远小于网格和屏幕像素，迭代预览可减少传输量。
            tol = 0.0015 if preview else 0.0003
            bucket.append(np.asarray(trace.simplify(tol).coords).round(6))
    if fixed_core is not None:
        # 固定域的边界磁通为零，不能沿用拟合外场的轴、边界磁通或网格点的极大值。
        start = fixed_core["axisPsi"]
        span = fixed_core["edgePsi"] - start
        core = contourpy.contour_generator(grid[0, :, 0], grid[:, 0, 1], fixed_core["psi"])
        center = shp.Point(fixed_core["axis"])
        for level in inside:
            for path in core.lines(start + level * span):
                # 粗网格靠近边界时可能只截到一部分线段。跳过该层，保留其余层的真实 ψN。
                if (
                    len(path) >= 4
                    and shp.LineString(path).is_ring
                    and shp.Polygon(path).contains(center)
                ):
                    closed_levels.append(level)
                    closed.append(path.round(7))
                    break
    # 取真实临界磁通的等值线，单独保留通过 X 点邻域的分支（包括通往靶板的支腿）。
    branches = []
    h = np.linalg.norm(grid[1, 1] - grid[0, 0])
    xpoints = info.get("xpoints", [])
    if len(xpoints):
        for path in cg.lines(1.0):
            if len(path) >= 3 and any(
                np.linalg.norm(path - xpt, axis=1).min() <= 2 * h for xpt in xpoints
            ):
                branches.append(path)
    return {
        "closed": closed,
        "closedLevels": closed_levels,
        "open": opened,
        "external": external,
        "separatrix": [p.round(6) for p in branches],
    }
