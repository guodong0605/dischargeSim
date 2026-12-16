"""装置几何与诊断投影。输入为 machine.json 字典，长度 m，角度 °。无文件访问。
例 grid, dA = mesh(case)；signal(machine, kernel, coils(machine, currents), 5)。
"""

import itertools

import contourpy
import numpy as np


def mesh(case):
    """返回 Z×R 的网格与单元面积，数组最后一维依次为 R、Z。"""
    a, b, c, d = case["bounds"]
    nr, nz = case["grid"]
    return np.stack(np.meshgrid(np.linspace(a, b, nr), np.linspace(c, d, nz)), -1), (b - a) * (d - c) / (
        nr - 1
    ) / (nz - 1)


def samples(item, nx, ny, outline=False):
    """生成局部矩形采样点或轮廓。PF 的斜切和磁探针的刚体旋转是两种几何变换。"""
    if outline:
        x, y = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]).T / 2
    else:
        x, y = np.meshgrid((np.arange(nx) + 0.5) / nx - 0.5, (np.arange(ny) + 0.5) / ny - 0.5)
    x, y = x.ravel() * item["width"], y.ravel() * item["height"]
    if "theta_deg" in item:
        a = np.deg2rad(item["theta_deg"])
        x, y = x * np.cos(a) - y * np.sin(a), x * np.sin(a) + y * np.cos(a)
    else:
        a = np.deg2rad(item["shear_deg"])
        if a > 0:
            x += y / np.tan(a)
        elif a < 0:
            y += x * np.tan(a)
    return np.column_stack([x + item["r"], y + item["z"]])


def filament(c, factor=1):
    """每根细丝按匝数分摊。增加采样密度不改变总安匝。"""
    nx, ny = c["nx"] * factor, c["ny"] * factor
    n = nx * ny
    return np.column_stack(
        [samples(c, nx, ny), np.full(n, c["turns"] / n), np.full(n, 0.23 * c["width"] / nx)]
    )


def coils(d, currents, factor=1):
    """用按名称索引的电流 A 生成所有通电的细丝。"""
    items = []
    for c in d["coils"]:
        i = currents[c["name"]]
        if i != 0:
            src = filament(c, factor)
            src[:, 2] *= i
            items.append(src)
    return np.vstack(items) if items else np.empty((0, 4))


def names(d):
    return [s["name"] for s in d["probes"] + d["loops"]]


def receivers(d, n):
    """测点及敏感轴。MPT、MPN 均由 +R 逆时针转 θ，不再额外旋转。"""
    angle = np.deg2rad([p["theta_deg"] for p in d["probes"]])
    pts = [samples(p, n, n) for p in d["probes"]]
    loops = [[p["r"], p["z"]] for p in d["loops"]]
    return np.vstack(pts + [np.array(loops).reshape(-1, 2)]), np.column_stack(
        [np.cos(angle), np.sin(angle)]
    )


def project(result, directions, n):
    """先对探针矩形内各点取平均，再沿敏感轴投影。磁通环输出整圈 Wb。"""
    k = len(directions) * n * n
    b = result[:k, :2].reshape(len(directions), n * n, 2).mean(axis=1)
    return np.r_[(b * directions).sum(axis=1), 2 * np.pi * result[k:, 2]]


def signal(d, kernel, src, n):
    pts, axes = receivers(d, n)
    return project(kernel.rings(pts, src), axes, n)


def bands(vessel, length):
    """等分每对内外壁边，四边形面积决定环向电阻，材料按中心半径选取。"""
    a, b = [np.array(vessel[s]) for s in ["inner", "outer"]]
    mid = (a + b) / 2
    cells = []
    for j in range(len(a)):
        k = (j + 1) % len(a)
        count = int(np.ceil(np.linalg.norm(mid[k] - mid[j]) / length))
        for i in range(count):
            x, y = i / count, (i + 1) / count
            poly = np.array(
                [
                    a[j] + x * (a[k] - a[j]),
                    a[j] + y * (a[k] - a[j]),
                    b[j] + y * (b[k] - b[j]),
                    b[j] + x * (b[k] - b[j]),
                ]
            )
            r, z = poly.mean(axis=0)
            u, v = poly.T
            area = abs(u @ np.roll(v, 1) - v @ np.roll(u, 1)) / 2
            mat = next(m for m in vessel["materials"] if m["r_max_m"] is None or r < m["r_max_m"])
            cells.append(
                {
                    "polygon": poly,
                    "center": [r, z],
                    "area_m2": area,
                    "material": mat["name"],
                    "resistance_ohm": 2 * np.pi * r * mat["rho_ohm_m"] / area,
                }
            )
    return cells


def field_grid(vessel, nx, nz):
    """在真空室内、外壁的包围矩形生成场点，X 即大半径 R，Z 为竖直坐标。

    nx、nz 是含首末端点的格点数。返回两个一维坐标向量以避免重复存储。
    例如 X,Z = np.meshgrid(result["x_m"], result["z_m"]) 得到 (nz,nx) 的二维网格。
    """
    if not all(type(n) is int and 2 <= n <= 4096 for n in (nx, nz)):
        raise ValueError("X 和 Z 方向的格点数须为 2 到 4096 的整数")
    contour = np.vstack([vessel["inner"], vessel["outer"]])
    xmin, zmin = contour.min(axis=0)
    xmax, zmax = contour.max(axis=0)
    x, dx = np.linspace(xmin, xmax, nx, retstep=True)
    z, dz = np.linspace(zmin, zmax, nz, retstep=True)
    return {
        "grid": [nx, nz],
        "bounds": [xmin, xmax, zmin, zmax],
        "x_m": x,
        "z_m": z,
        "dx_m": dx,
        "dz_m": dz,
    }


def wall_resistance(cells):
    """各段绕环一周，承受相同环电压。按并联电导求环向等效电阻，单位 Ω。"""
    return 1 / sum(1 / c["resistance_ohm"] for c in cells)


def subdivision(d, q):
    """由装置几何和剖分参数生成涡流单元、磁场网格及探针、线圈的局部采样点。

    例 subdivision(machine, {"nx":128, "nz":128, "probe_n":5})。
    所有轮廓和点均以 [X,Z] 米为单位。切换局部视图不影响涡流单元和场点。
    """
    cells = bands(d["vessel"], q.get("segment_m", 0.1))
    grid = field_grid(d["vessel"], q.get("nx", 128), q.get("nz", 128))
    n = q.get("probe_n", 5)
    probes = {p["name"]: p for p in d["probes"]}
    magnets = {c["name"]: c for c in d["coils"]}
    item = probes[q.get("probe", d["probes"][0]["name"])]
    coil = magnets[q.get("coil", d["coils"][0]["name"])]
    # 全截面与局部放大共用同一套轮廓。宽沿敏感轴，高垂直于敏感轴，绕中心旋转 θ。
    outlines = {name: samples(p, 1, 1, outline=True) for name, p in probes.items()}
    return dict(
        **grid,
        cells=cells,
        total_resistance_ohm=wall_resistance(cells),
        probeOutlines=outlines,
        probeOutline=outlines[item["name"]],
        probePoints=samples(item, n, n),
        coilOutline=samples(coil, 1, 1, True),
        coilPoints=filament(coil, q.get("factor", 1))[:, :2],
    )


def contours(grid, field, levels):
    """等值线在服务端生成，界面和脚本使用同一组 R,Z 折线。"""
    cg = contourpy.contour_generator(grid[0, :, 0], grid[:, 0, 1], field)
    return [p for lev in levels for p in cg.lines(lev) if len(p) > 2]


def electromagnetic(d, case, kernel, q):
    """外场和诊断读数。电流静止时仅求直接场，涡流需另给时间序列。"""
    src = coils(d, case["currents_A"], q.get("factor", 1))
    grid, _ = mesh(case)
    field = kernel.rings(grid.reshape(-1, 2), src).reshape(*grid.shape[:2], 3)
    psi = field[:, :, 2]
    lines = contours(grid, psi, np.linspace(*np.percentile(psi, [6, 94]), 24))
    return {
        "names": names(d),
        "signal": signal(d, kernel, src, q.get("probe_n", 5)),
        "field": field,
        "lines": lines,
        "fieldColumns": ["Br_T", "Bz_T", "psi_Wb_rad"],
        "filaments": len(src),
    }


def component_maps(case, field):
    """Br、Bz 共用物理网格。等值带采用关于零对称的 asinh 分级，保留弱场细节。
    输入场为 T，输出色阶为 G。每个多边形按偏移量分成外环和孔，界面按奇偶规则填色。
    """
    grid, _ = mesh(case)
    maps = {}
    for j, name in enumerate(["Br", "Bz"]):
        v = field[:, :, j] * 1e4
        peak = np.max(abs(v))
        if peak == 0:
            maps[name] = {"levels": [0], "regions": []}
            continue
        scale = max(np.median(abs(v)) / 3, peak / 1e5)
        extent = np.arcsinh(peak / scale)
        levels = scale * np.sinh(np.linspace(-extent, extent, 21))
        levels[0], levels[-1] = -np.nextafter(peak, np.inf), peak
        cg = contourpy.contour_generator(grid[0, :, 0], grid[:, 0, 1], v, fill_type="OuterOffset")
        regions = []
        for low, high in itertools.pairwise(levels):
            paths, offsets = cg.filled(low, high)
            regions.append(
                [
                    np.round(ring, 6)
                    for path, offset in zip(paths, offsets)
                    for ring in np.split(path, offset[1:-1])
                ]
            )
        maps[name] = {"levels": levels, "regions": regions}
    return maps
