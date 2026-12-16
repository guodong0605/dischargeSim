"""从装置归档的 EFIT 网格电流求等离子体穿过各涡流单元的整圈磁链。

例 prepare(read("machine"), 23837)。得到的磁链仅用于带 EFIT 先验的回放。
输入电流为每格 A，磁链为 Wb，涡流单元顺序固定为代理模型的原生顺序。
"""

import os
import re
from pathlib import Path
from uuid import uuid4

import numpy as np

from .core import Kernel
from .data import ROOT, fingerprint, read
from .geometry import bands
from .measurement import report

FOLDER = ROOT / "data" / "wall_flux"


def flux_path(shot, geometry):
    return FOLDER / f"efit_{int(shot)}_{geometry[:12]}.npz"


def prepared(machine):
    """列出与当前装置和代理对应的本地磁链时间范围，供页面按炮号启用选项。"""
    key = fingerprint(machine)
    available = {}
    for path in FOLDER.glob(f"efit_*_{key[:12]}.npz"):
        with np.load(path, allow_pickle=False) as saved:
            if saved["geometry"].item() == key:
                t = saved["time_ms"]
                available[str(int(saved["shot"]))] = {
                    "start_ms": int(t[0]),
                    "end_ms": int(t[-1]),
                    "count": len(t),
                }
    return available


def numbers(lines):
    """EFIT 使用连续 E16.9 字段，负值之间可能没有空格。"""
    text = " ".join(lines).replace("D", "E").replace("E-", "E!").replace("-", " -").replace("E!", "E-")
    return np.fromstring(text, sep=" ")


def grid_current(path, shot, ms):
    """读取 EXL-50U 的 KWRITEJ 扩展块。有效标志与网格总电流须同时通过。"""
    a = path.with_name("a" + path.name[1:])
    if not a.is_file() or a.read_text(errors="replace").splitlines()[3].split()[2:4] != ["1", "0"]:
        return None
    lines = path.read_text(errors="replace").splitlines()
    nr, nz = map(int, lines[0].split()[-2:])
    header = re.compile(rf"^\s*{nr}\s+{nz}\s*0*{shot}\s+0*{ms}\s*$")
    start = next((i for i, row in enumerate(lines) if header.match(row)), None)
    if start is None:
        raise ValueError(f"{path.name} 没有可识别的 KWRITEJ 电流网格")
    limits = numbers([lines[start + 1]])
    ip = numbers([lines[3]])[0]
    # 这里按 R 行、Z 列写出，每个数已经乘了网格面积。转置后按 Z 行展平。
    cells = numbers(lines[start + 6 : start + 6 + (nr * nz + 4) // 5])
    if len(cells) != nr * nz or not np.isfinite(cells).all() or abs(cells.sum() - ip) > 1 or abs(ip) < 1:
        return None
    return (nr, nz, *limits), cells.reshape(nr, nz).T.ravel(), ip


def prepare(machine, shot, progress=None):
    """生成整炮有效帧的磁链。EFIT 网格与工作台绘图网格不同，直接在原网格做互感积分。"""
    from .shots import strip

    shot = int(shot)
    geometry = fingerprint(machine)
    cells = bands(machine["vessel"], 0.1)
    model = read("proxy64")
    if geometry != model["geometry"] or not np.allclose(
        [c["center"] for c in cells], model["centers_m"]
    ):
        raise ValueError("装置或原始涡流单元与标定代理不匹配")
    folder = Path(read("local")["efit_root"]) / f"{shot // 500 * 500:06}" / str(shot) / "EFIT"
    report(progress, f"查找 #{shot} 的逐帧 EFIT 电流")
    files = sorted(folder.glob(f"g{shot:06}.*"))
    failed = folder / "failed_times.txt"
    skip = set(failed.read_text().split()) if failed.exists() else set()
    grid = None
    times, amps, ip = [], [], []
    for i, path in enumerate(files):
        if i % 10 == 0:
            report(progress, f"核对 EFIT 电流网格 · 已接受 {len(times)} 帧", i, len(files))
        suffix = path.suffix[1:]
        if not suffix.isdigit() or suffix in skip:
            continue
        ms = int(suffix)
        entry = grid_current(path, shot, ms)
        if entry is None:
            continue
        spec, current, total = entry
        if grid is not None and spec != grid:
            raise ValueError(f"EFIT 网格在 {ms} ms 发生变化，需要分段处理")
        grid = spec
        times.append(ms)
        amps.append(current)
        ip.append(total)
    if len(times) < 2:
        raise ValueError("没有足够的有效 EFIT 电流帧。可取消加入等离子体磁链，仅扣线圈驱动的壁响应。")
    nr, nz, r1, r2, z1, z2 = grid
    r, z = np.meshgrid(np.linspace(r1, r2, nr), np.linspace(z1, z2, nz))
    amps = np.stack(amps)
    active = np.any(amps != 0, axis=0)
    sources = np.column_stack([r.ravel()[active], z.ravel()[active]])
    # 每个涡流单元上均匀布置 24 根接收丝。ψ 是每弧度磁通，乘 2π 后按段平均。
    receivers = np.vstack([strip(c)[:, :2] for c in cells])
    mutual = np.empty((len(cells), len(sources)))
    kernel = Kernel()
    try:
        for j, (x, y) in enumerate(sources):
            if j % 200 == 0:
                report(progress, "计算 EFIT 原网格与涡流单元之间的互感", j, len(sources))
            psi = kernel.rings(receivers, [[x, y, 1.0, 0.001]])[:, 2]
            mutual[:, j] = 2 * np.pi * psi.reshape(len(cells), -1).mean(axis=1)
    finally:
        kernel.store.close()
    phi = amps[:, active] @ mutual.T
    FOLDER.mkdir(parents=True, exist_ok=True)
    dest = flux_path(shot, geometry)
    temp = dest.with_suffix(f".{uuid4().hex}.npz")
    np.savez(
        temp,
        shot=shot,
        geometry=geometry,
        time_ms=times,
        ip_A=ip,
        phi_Wb=phi,
        centers_m=model["centers_m"],
        grid=grid,
    )
    os.replace(temp, dest)
    report(progress, "等离子体壁磁链已保存", len(times), len(times))
    return {
        "shot": shot,
        "count": len(times),
        "rejected": len(files) - len(times),
        "start_ms": times[0],
        "end_ms": times[-1],
        "maxGap_ms": int(np.max(np.diff(times))),
        "path": str(dest),
        "grid": [nr, nz],
        "walls": len(cells),
    }


def history(q, model, data, stop):
    """返回从通电前到所选时刻的磁链。单帧 Ip 不能确定电流分布和壁电流历史。"""
    shot = int(q["shot"])
    path = flux_path(shot, model["geometry"])
    if not path.is_file():
        raise ValueError(f"#{shot} 尚未准备等离子体壁磁链。请先从 EFIT 生成，或仅用线圈驱动。")
    with np.load(path, allow_pickle=False) as record:
        if (
            record["geometry"].item() != model["geometry"]
            or int(record["shot"]) != shot
            or not np.allclose(record["centers_m"], model["centers_m"])
        ):
            raise ValueError("磁链文件与所选炮号或代理模型的涡流单元不一致")
        ms, phi, ip = record["time_ms"], record["phi_Wb"], record["ip_A"]
    t = data["t"][:stop] * 1000
    # EXL-50U 的 Mag 为毫秒区间中心，EFIT 文件名使用对应的右端整数毫秒。
    if data.get("source") == "magfield":
        t = t + 0.5
    t = np.where(abs(t - np.round(t)) < 0.002, np.round(t), t)
    if t[-1] < ms[0] or t[-1] > ms[-1]:
        raise ValueError(
            f"该炮 EFIT 壁磁链覆盖 {ms[0]} 至 {ms[-1]} ms。请选择范围内时刻或仅用线圈驱动。"
        )
    # 沿用 #23689 的线性补帧约定。记录本段真实间隔，防止把插值误当成有效反演帧。
    gap = np.diff(ms)[ms[:-1] < t[-1]]
    max_gap = int(gap.max()) if gap.size else 0
    out = np.column_stack([np.interp(t, ms, v) for v in phi.T])
    # 首帧以前沿用原 EXL-50U 标定方法，固定首帧的归一化形状，用实测 Ip 估算幅值。
    before = t < ms[0]
    scale = np.where(t[before] >= 0, np.maximum(data["ip"][:stop][before] / ip[0], 0), 0)
    out[before] = scale[:, None] * phi[0]
    data["fluxNote"] = (
        f"EFIT 网格电流 · {ms[0]} 至 {ms[-1]} ms。首帧前按实测 Ip 缩放首帧形状，缺帧线性插值，所用历史最大帧间隔 {max_gap} ms。"
    )
    data["fluxFrame"] = {
        "first_ms": ms[0],
        "last_ms": ms[-1],
        "maxGap_ms": max_gap,
        "interpolated": not np.any(ms == t[-1]),
    }
    return out
