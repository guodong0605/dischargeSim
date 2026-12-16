"""按 EC 冷共振层定位 0 ms 启动电流柱。坐标采用 m，环向磁场采用 T。

例：在 gs-lab 目录运行 python -m verification.ec_resonance_check。
独立查层可调用 resonance_layers(Polygon(d["limiter"]), 0, 50, 0.576)。
几何筛选和固定域 GS 求解分开，方便单独核对频率、场强和装置轮廓。
"""

import numpy as np
from shapely.geometry import Point

from .geometry import mesh


def resonance_layers(region, z_m, frequency_GHz, BtR_Tm):
    """输入有效截面、启动高度、EC 频率和真空环向场 |RBφ|，返回最内有效层和各层信息。

    沿用 SE 的 src/ece/ECH_in_field_null_structure.m，考虑基频及二次谐波。
    冷共振近似 f[GHz] = 28 n |B|[T]，取 |B| ≈ |Bφ| = |RBφ| / R。
    只判定共振层与启动高度的交点，未计算波束可达性、吸收或电流驱动效率。
    """
    if frequency_GHz not in (28, 50):
        raise ValueError("EC 启动频率请选择 28 或 50 GHz")
    if not np.isfinite(BtR_Tm) or BtR_Tm <= 0:
        raise ValueError("EC 启动所用的 |RBφ| 必须为正数，单位 T·m")
    layers = []
    for harmonic in (1, 2):
        field = frequency_GHz / (28 * harmonic)
        r = BtR_Tm / field
        # 落在壁上时没有留给电流柱的有限面积，因此只接受严格在内部的交点。
        layers.append(
            {
                "harmonic": harmonic,
                "B_T": field,
                "R_m": r,
                "eligible": bool(region.contains(Point(r, z_m))),
            }
        )
    # n 增大时 R 单调增大。若基频落在中心柱内，才选二次谐波。
    for layer in layers:
        if layer["eligible"]:
            return layer, layers
    radii = "、".join(f"{v['R_m']:.4f}" for v in layers)
    raise ValueError(
        f"{frequency_GHz:g} GHz 在 Z={z_m:g} m 的有效等离子体区域内无共振层。"
        f"基频和二次谐波半径分别为 {radii} m，请核对 |RBφ| 与频率。"
    )


def resonance_circle(region, case, kernel, plasma, target_m):
    """用固定域 GS 解反求启动圆的几何中心半径和小半径，单位 m。

    target_m 是期望的电流重心半径，plasma 提供 Ip、Z0 和剖面参数。
    每轮以圆心到最近限制器的距离为小半径。这样切换频率后启动柱仍贴壁，
    不会让固定的 20 cm 半径穿过中心柱。自由边界由时序模块另行求解。
    """
    z = plasma["Z0_m"]
    grid, _ = mesh(case)
    R, Z = grid[:, :, 0], grid[:, :, 1]
    theta = np.linspace(0, 2 * np.pi, 160, endpoint=False)
    direction = np.column_stack([np.cos(theta), np.sin(theta)])
    r = target_m
    for _ in range(10):
        center = Point(r, z)
        if not region.contains(center):
            raise ValueError("EC 启动圆心超出有效等离子体区域，请核对频率和 |RBφ|")
        a = region.boundary.distance(center)
        # Rust 固定域求解器至少要求 4 个内部网格点。网格过粗不能擅自换到外层。
        if np.count_nonzero((R - r) ** 2 + (Z - z) ** 2 < a**2) < 4:
            raise ValueError(
                f"最内 EC 共振层 R={target_m:.4f} m 对应的启动圆内不足 4 个网格点，请加密 R、Z 网格"
            )
        circle = [r, z] + a * direction
        node = dict(case, boundary=circle, plasma=dict(plasma, R0_m=r, a_m=a))
        solved = kernel.fixed(node, 160)
        if not solved["converged"]:
            raise ValueError("EC 启动电流重心定位时固定边界未收敛，请核对网格与启动参数")
        # Jφ 在截面上积分得到 Ip，均匀网格的 dR dZ 在分子、分母中抵消。
        # 压强项与环向场项的径向依赖不同，几何中心与电流重心一般不重合。
        error = np.average(R, weights=solved["J"]) - target_m
        if abs(error) < 0.00005:
            return float(r), float(a), circle
        r -= error
    raise ValueError("EC 启动圆的电流重心未能对准共振层，请加密网格或核对环向场")
