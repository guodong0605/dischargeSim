"""求解后对照目标磁面或同一毫秒的归档 EFIT。参考数据不参与迭代。"""

import re
from pathlib import Path

import numpy as np
import shapely

from .data import ROOT, read
from .divertor import divertor_view
from .wall_flux import numbers


def boundary_error(line, target):
    """两条闭合折线各按等弧长取样，返回双向点到线的均方根距离和最大距离，单位 m。"""
    a, b = [shapely.LineString(np.vstack([p, p[0]])) for p in (line, target)]
    t = np.arange(500) / 500
    distances = np.concatenate(
        [
            shapely.distance(shapely.line_interpolate_point(x, t, normalized=True), y)
            for x, y in [(a, b), (b, a)]
        ]
    )
    return {"rms_m": np.sqrt(np.mean(distances**2)), "max_m": distances.max()}


def surface_errors(layers, target):
    """比较两组闭合磁面。按 ψN 配对，避免网格缺失某一层时后面的磁面全部错位。

    例如 surface_errors(free["layers"], fixed["layers"])。每行给出 ψN 和双向距离，单位 m。
    """
    fixed = {round(u, 8): path for u, path in zip(target["closedLevels"], target["closed"])}
    rows = []
    for u, path in zip(layers["closedLevels"], layers["closed"]):
        ref = fixed.get(round(u, 8))
        if ref is not None:
            rows.append({"psiN": u, **boundary_error(path, ref)})
    return rows


def efit_reference(shot, t, result, archived=False, machine=None):
    """只读同炮同毫秒 A/G 文件。归档路径按每 500 炮分组，参考数据在求解结束后才读。"""
    ms = round(1000 * t)
    if abs(1000 * t - ms) > 1e-4:
        return None
    cfg = read("local")
    if archived:
        folder = ROOT / cfg["archive"] / "offlineRSI/data/EFIT"
    elif cfg.get("efit_root"):
        folder = Path(cfg["efit_root"]) / f"{shot // 500 * 500:06}" / str(shot) / "EFIT"
    else:
        return None
    suffix = f"{shot:06}.{ms:05}"
    g, a = [folder / (prefix + suffix) for prefix in ["g", "a"]]
    failed = folder / "failed_times.txt"
    skipped = set(failed.read_text().split()) if failed.exists() else set()
    if f"{ms:05}" in skipped or not g.exists() or not a.exists():
        # 仅提示可重新取数的相邻时刻。不以邻帧冒充当前 EFIT，也不计算跨帧偏差。
        if machine is not None and folder.is_dir():
            reason = "在 EFIT 失败清单中" if f"{ms:05}" in skipped else "缺少 EFIT 归档"
            result["referenceNote"] = f"{ms} ms {reason}，未进行同帧比较。"
            for offset in (1, -1, 2, -2, 3, -3, 4, -4, 5, -5):
                near = ms + offset
                label = f"{shot:06}.{near:05}"
                if f"{near:05}" in skipped or not (folder / ("g" + label)).is_file():
                    continue
                alternate = folder / ("a" + label)
                if not alternate.is_file():
                    continue
                rows = alternate.read_text(errors="replace").splitlines()
                if len(rows) > 3 and rows[3].split()[2:4] == ["1", "0"]:
                    result["nearbyEFIT_ms"] = near
                    break
        return None
    ref = read_efit(g, a, result, machine)
    if ref is None:
        return None
    ref.update(shot=shot, time_s=ms / 1000)
    # COILS 是每弧度磁通，转回整圈 Wb 才能逐路对比。EXPMP2 以 T 表示。
    path = folder / ("INPUT_" + suffix)
    if path.exists():
        contents = path.read_text(errors="replace")

        def vector(key):
            match = re.search(r"^\s*" + key + r"\s*=([^\r\n]*)", contents, re.MULTILINE)
            return np.fromstring(match[1], sep=" ") if match else np.array([])

        probes, loops = vector("EXPMP2"), vector("COILS")
        if len(probes) == 164 and len(loops) == 47 and len(result["measured"]) == 211:
            ref["input"] = np.r_[probes, 2 * np.pi * loops]
            ref["inputCoils_A"] = vector("BRSP")[:13]
    return ref


def read_efit(g, a, result, machine=None):
    """解析连续 E16.9 记录。A 文件 X 点为 cm，G 文件坐标为 m，电流为 A。"""

    def floats(rows):
        return np.array(
            [
                float(s.replace("D", "E"))
                for s in re.findall(r"[+-]?\d+\.\d+(?:[DE][+-]\d+)?", " ".join(rows))
            ]
        )

    lines = g.read_text(errors="replace").splitlines()
    nr, nz = map(int, lines[0].split()[-2:])
    profile_rows = (nr + 4) // 5
    start = 5 + 5 * profile_rows + (nr * nz + 4) // 5
    n = int(lines[start].split()[0])
    if n < 3:
        return None
    boundary = floats(lines[start + 1 : start + 1 + (2 * n + 4) // 5]).reshape(n, 2)
    axis = floats([lines[2]])[:2]
    rows = a.read_text(errors="replace").splitlines()
    if rows[3].split()[2:4] != ["1", "0"]:
        return None
    ref = {
        "axis": axis,
        "boundary": boundary,
        "type": rows[3].split()[4],
        "ip_A": floats([lines[3]])[0],
        "measuredIp_A": floats([rows[4]])[3],
    }
    # 边界点数前的最后一组剖面为 QPSI，按归一化磁通从磁轴排到边界。
    # 偏滤器的 X 点使分离面附近的 q 急剧增大。在 ψN=0.95 线性插值，避开末点。
    # 保留原始通道索引。缺测点不能删除后再把余下的 q 值重新均分。
    qpsi = numbers(lines[start - profile_rows : start])
    q95 = np.interp(0.95, np.linspace(0, 1, nr), qpsi) if qpsi.size == nr else np.nan
    ref["q95"] = float(q95) if np.isfinite(q95) else None
    if result.get("converged") and result.get("axis") is not None:
        ref["axisError_m"] = np.linalg.norm(result["axis"] - axis)
        ref.update(boundary_error(result["boundary"], boundary))
    if ref["type"] in ("SNB", "SNT", "DN"):
        # A 文件通常只给近主岛的零点。DN 记录的顺序为下、上。
        for xp in (floats([rows[19]]) / 100).reshape(-1, 2):
            if xp[0] <= 0 or not np.isfinite(xp).all():
                continue
            key = "lowerX" if xp[1] < axis[1] else "upperX"
            if (key == "lowerX" and ref["type"] != "SNT") or (key == "upperX" and ref["type"] != "SNB"):
                ref.setdefault(key, xp)
    if "lowerX" in ref:
        xp = ref["lowerX"]
        lower = [p for p in result.get("xpoints", []) if p[1] < result["axis"][1]]
        if result.get("converged") and lower:
            ref["lowerXError_m"] = np.linalg.norm(min(lower, key=lambda p: p[1]) - xp)
    if machine is not None:
        # G 文件先存 F、p、FF′、p′，随后是按 R 快变的二维磁通。使用归档原生
        # 坐标，绝不把 EFIT 重采样到反演网格或用本次反演的轴、边界值归一化。
        width, height, _, left, mid = numbers([lines[1]])
        _, _, axis_psi, edge_psi, _ = numbers([lines[2]])
        first = 5 + 4 * profile_rows
        psi = numbers(lines[first : first + (nr * nz + 4) // 5]).reshape(nz, nr)
        r = np.linspace(left, left + width, nr)
        z = np.linspace(mid - height / 2, mid + height / 2, nz)
        info = {
            "axis": axis,
            "boundary": boundary,
            "axisPsi": axis_psi,
            "edgePsi": edge_psi,
            "xpoints": [ref[key] for key in ("lowerX", "upperX") if key in ref],
        }
        ref.update(divertor_view(r, z, psi, info, machine))
    return ref
