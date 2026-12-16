"""读取装置归档的 magfield.mat。例见 examples/inverse-magfield.json。
按采集通道名对齐装置测点，旧版无表头文件按归档列号查通道表。
保留原采样时间。电流 A、探针 T、整圈磁通 Wb。
"""

from pathlib import Path

import numpy as np
from scipy.io import loadmat

from .data import read
from .measurement import report


def archive_channels(mat, sensors):
    """返回 Mag 中 MPT、MPN、FLUX 各列的原始通道名和版本说明。"""
    mag = mat["Mag"]
    groups = ("MPT", "MPN", "FLUX")
    keys = ("mptNames", "mpnNames", "fluxNames")
    widths = tuple(mag[group].shape[1] for group in groups)
    if any(key in mat for key in keys):
        if any(key not in mat or len(mat[key]) != n for key, n in zip(keys, widths)):
            raise ValueError("magfield.mat 通道名不完整或与数据列数不符")
        names = [str(s).strip() for key in keys for s in mat[key]]
        return names, str(mat.get("parameter_version", ""))

    # 旧版只保存 Mag。按结果通道的编号恢复列名，例如 MPN 第一列 BN001 对应 MP085n。
    # 不依赖模型的行顺序，不按 MP 数字排序，也不把 EFIT 输入中的改值写回原测量。
    if widths != (84, 80, 47):
        raise ValueError("无表头的 magfield.mat 仅支持 EXL-50U 的 84、80、47 列归档")
    table = read("result_channels")["sensors"]
    by_number = {row["database"]: sensors[name]["channel"] for name, row in table.items()}
    names = []
    for prefix, count in zip(("BT", "BN", "FLUX"), widths):
        for i in range(1, count + 1):
            channel = f"{prefix}{i:03}_RES"
            if channel not in by_number:
                raise ValueError(f"无表头的 magfield.mat 缺少列号映射 {channel}")
            names.append(by_number[channel])
    return names, "未记录（旧版按 BT、BN、FLUX 列号对齐）"


def load_magfield(path, model, passive):
    """读取 Mag 的物理量。IPF 前 12 列与 EFIT 驱动对应，单列记录的被动结构不作电源。"""
    mat = loadmat(path, simplify_cells=True)
    mag = mat["Mag"]
    units = {
        "mptUnit": "T",
        "mpnUnit": "T",
        "FluxUnit": "Wb",
        "IPF_unit": "A",
        "ICS_unit": "A",
        "IP_unit": "kA",
    }
    for key, unit in units.items():
        if mag.get(key) != unit:
            raise ValueError(f"magfield.mat 的 {key} 需要为 {unit}")
    sensors = read("channels")["sensors"]
    names, version = archive_channels(mat, sensors)
    columns = {name.upper(): i for i, name in enumerate(names)}
    if len(columns) != len(names):
        raise ValueError("magfield.mat 中存在重复诊断通道")
    order = [columns[sensors[n]["channel"].upper()] for n in model["sensorNames"]]
    y = np.column_stack([mag["MPT"], mag["MPN"], mag["FLUX"]])
    ipf = mag["IPF"]
    currents = {"CS": mag["ICS"]}
    currents.update({f"PF{i + 1}": col for i, col in enumerate(ipf.T)})
    for name in passive:
        currents[name] = np.zeros_like(mag["time"])
    return {
        "source": "magfield",
        "version": version,
        "channels": [names[j] for j in order],
        "t": mag["time"],
        "Y": y[:, order],
        "ip": np.asarray(mag["IP"], dtype=float) * 1000,
        "Ic": np.column_stack([currents[n] for n in model["coilNames"]]),
    }


def archived_signals(q, model, passive, cache, path=None):
    """按炮号定位同炮文件。只缓存最近一份，重新生成文件后以修改时间区分。"""
    shot = int(q["shot"])
    if path is None:
        path = Path(read("local")["efit_root"]) / f"{shot // 500 * 500:06}" / str(shot) / "magfield.mat"
    report(q.get("_progress"), f"正在读取 #{shot} 的 magfield.mat")
    if not path.is_file():
        raise ValueError(f"未找到 #{shot} 的 magfield.mat，请检查归档连接")
    key = (
        shot,
        str(path),
        path.stat().st_mtime_ns,
        tuple(model["sensorNames"]),
        tuple(model["coilNames"]),
        tuple(passive),
    )
    old = cache.get("magfield") if cache is not None else None
    if old and old[0] == key and not q.get("refresh"):
        return {**old[1], "reused": True}
    data = load_magfield(path, model, passive)
    if cache is not None:
        cache["magfield"] = (key, data)
    return data.copy()
