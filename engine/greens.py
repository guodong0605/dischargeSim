"""计算单位电流产生的磁测量响应和回路磁链，按当前剖分保存到独立的 HDF5 文件。

在 gs-lab 目录下运行以下例子。省略第三个参数即可一次生成全部七组。
    from engine.data import read
    from engine.greens import generate
    result = generate(read("machine"), read("defaults")["mesh"], ["coil_coil", "coil_diagnostic"])
    print(result["path"])

矩阵的行是接收端，列是电流源。输入各回路的电流 A，磁探针得到 T，磁通环得到整圈
磁通 Wb，受磁回路得到总磁链 Wb。等离子体的输入是每个网格点代表的电流，而非 Jφ。
"""

import hashlib
import json
import time
from datetime import datetime, timezone
from functools import lru_cache
from uuid import uuid4

import h5py
import numpy as np

from .core import Kernel
from .data import ROOT, fingerprint, read
from .geometry import bands, field_grid, filament, names, project, receivers
from .measurement import report
from .shots import strip

OUTPUT_DIR = ROOT / "data" / "greens"
SCHEMA = "gs-lab.greens.v1"
KERNEL_SHA256 = hashlib.sha256((ROOT / "engine/gs.wasm").read_bytes()).hexdigest()
LABELS = {
    "coil_coil": "线圈 → 线圈",
    "coil_diagnostic": "线圈 → 诊断",
    "plasma_diagnostic": "等离子体 → 诊断",
    "wall_diagnostic": "涡流 → 诊断",
    "coil_wall": "线圈 → 涡流",
    "plasma_wall": "等离子体 → 涡流",
    "wall_wall": "涡流 → 涡流",
}


def se_mapping(key):
    """MATLAB h5read 会把源放在行上。诊断响应再按通道组拆分即可对应 SE 字段。"""
    source, target = key.split("_")
    se = {"coil": "pf", "wall": "vv", "plasma": "plasma"}
    if target == "diagnostic":
        return {g: "M_" + g.lower() + "_" + se[source] for g in ("MPT", "MPN", "FLUX")}
    return {"all": "M_" + se[source] + "_" + se[target]}


def save_geometry(h, machine, mesh, grid, cells, circuits, radius):
    """记录行列顺序和实际使用的细丝。读取矩阵时不必从装置表重新推断排序。"""
    machine_json = json.dumps(machine, ensure_ascii=False, sort_keys=True, allow_nan=False)
    h.create_dataset("machine_json", data=machine_json)
    h.attrs["machine_sha256"] = hashlib.sha256(machine_json.encode()).hexdigest()
    h.attrs["geometry_sha256"] = fingerprint(machine)
    h.attrs["mesh_json"] = json.dumps(mesh, sort_keys=True)
    h.attrs["kernel_sha256"] = KERNEL_SHA256
    h.attrs["coordinates"] = "R,Z (m); +Z up; +I along +phi produces +Bz on axis"
    h.attrs["matrix_order"] = "receiver,source; current in A"
    h.attrs["se_mapping"] = "MATLAB h5read: source,receiver; split diagnostic columns by group"

    for kind, groups in circuits.items():
        group = h.create_group(kind)
        group["filaments"] = np.vstack(groups)
        group["filaments"].attrs["columns"] = "R_m,Z_m,turns,core_m"
        # 第 i 个回路的细丝为 [offset[i],offset[i+1])，下标从 0 开始。
        group["offset"] = np.cumsum([0] + [len(src) for src in groups])
    h["coil/name"] = [c["name"] for c in machine["coils"]]
    h["coil/turns"] = [c["turns"] for c in machine["coils"]]
    for key in ("center", "polygon", "area_m2", "resistance_ohm", "material"):
        h["wall/" + key] = [c[key] for c in cells]

    p = h.create_group("plasma")
    p["r_m"], p["z_m"] = grid["x_m"], grid["z_m"]
    p.attrs["order"] = "index=iz*nx+ir; zero-based; entire vessel bounding rectangle"
    p.attrs["core_m"] = radius
    p.attrs["cell_area_m2"] = grid["dx_m"] * grid["dz_m"]

    d = h.create_group("diagnostic")
    probes, loops = machine["probes"], machine["loops"]
    d["name"] = names(machine)
    d["group"] = [s["group"] for s in probes] + ["FLUX"] * len(loops)
    d["unit"] = ["T/A"] * len(probes) + ["Wb/A"] * len(loops)
    d["center"] = [[s["r"], s["z"]] for s in probes + loops]
    d["probe_theta_deg"] = [s["theta_deg"] for s in probes]
    d.attrs["projection"] = "theta CCW from +R; B=Br*cos(theta)+Bz*sin(theta); FLUX=2*pi*psi"


def circuit_receivers(groups):
    """把各回路的细丝合成一张场点表，保留相应的接收匝数与回路起始行号。"""
    points = np.vstack(groups)
    starts = np.cumsum([0] + [len(g) for g in groups[:-1]])
    return points[:, :2], points[:, 2], starts


@lru_cache(maxsize=1)
def _proxy_responses(geometry_json):
    """用代理标定时的剖分生成三组响应。各阶共用同一份内存缓存，不写入文件。"""
    machine = json.loads(geometry_json)
    kernel = Kernel()
    coils = [filament(c) for c in machine["coils"]]
    wall = [strip(cell) for cell in bands(machine["vessel"], 0.1)]
    points, axes = receivers(machine, 5)

    def diagnostic(groups):
        return np.column_stack([project(kernel.rings(points, src), axes, 5) for src in groups])

    # 先对每段的 24 根细丝按权重求和，再将每弧度磁通换算为整圈磁链。
    centers, turns, starts = circuit_receivers(wall)
    mutual = np.column_stack([
        2 * np.pi * np.add.reduceat(kernel.rings(centers, src)[:, 2] * turns, starts)
        for src in coils
    ])
    return diagnostic(coils), diagnostic(wall), mutual


def complete_proxy(machine, model):
    """将线圈、涡流与诊断的几何响应投影到代理模态。兼容已含矩阵的本地模型。"""
    if all(key in model for key in ("direct", "toSensor", "fromCoil")):
        return model
    if model["geometry"] != fingerprint(machine):
        raise ValueError("代理与装置几何不匹配，无法重建响应矩阵")
    geometry = {k: machine[k] for k in ("coils", "probes", "loops", "vessel")}
    direct, wall, mutual = _proxy_responses(json.dumps(geometry, sort_keys=True))
    return {
        **model,
        "direct": direct,
        "toSensor": wall @ np.asarray(model["toWall"]),
        "fromCoil": np.asarray(model["fromFlux"]) @ mutual,
    }


def generate(machine, mesh, selected=None, progress=None):
    """按 selected 中的键计算矩阵。每次生成新文件，返回路径、哈希和矩阵清单。

    machine 是装置字典。mesh 中 nx、nz 为格点数，probe_n 为探针每边采样数，
    factor 为线圈加密倍数，segment_m 为涡流单元长度上限。progress 可接收进度字典。
    """
    start = time.perf_counter()
    keys = list(LABELS if selected is None else dict.fromkeys(selected))
    if not keys or any(key not in LABELS for key in keys):
        raise ValueError("请至少选一组有效的格林函数")
    if [machine[k] for k in ("length_unit", "angle_unit", "current_unit")] != ["m", "deg", "A"]:
        raise ValueError("装置参数须使用 m、deg、A")
    options = {**read("defaults")["mesh"], **mesh}
    mesh = {k: options[k] for k in ("factor", "probe_n", "segment_m", "nx", "nz")}
    n, factor = mesh["probe_n"], mesh["factor"]
    if type(n) is not int or not 1 <= n <= 15 or type(factor) is not int or not 1 <= factor <= 5:
        raise ValueError("探针每边须取 1 至 15 个点，线圈加密倍数须为 1 至 5 的整数")
    if not np.isfinite(mesh["segment_m"]) or mesh["segment_m"] < 0.005:
        raise ValueError("涡流单元最大长度须至少为 0.005 m")

    # 与几何面板、磁响应和涡流补偿共用剖分，PF13、PF14 作为被动回路也保留在表中。
    grid = field_grid(machine["vessel"], mesh["nx"], mesh["nz"])
    radius = 0.23 * min(grid["dx_m"], grid["dz_m"])
    cells = bands(machine["vessel"], mesh["segment_m"])
    circuits = {
        "coil": [filament(c, factor) for c in machine["coils"]],
        "wall": [strip(c) for c in cells],
    }
    rows = {kind: circuit_receivers(groups) for kind, groups in circuits.items()}
    diagnostic_points, axes = receivers(machine, n)
    count = {
        "coil": len(circuits["coil"]),
        "wall": len(cells),
        "diagnostic": len(names(machine)),
        "plasma": mesh["nx"] * mesh["nz"],
    }

    def response(source, target, j):
        """对第 j 个源通 1 A，直接返回一列。避免构造全体场点与全体细丝的两两矩阵。"""
        if source == "plasma":
            iz, ir = divmod(j, mesh["nx"])
            src = [[grid["x_m"][ir], grid["z_m"][iz], 1.0, radius]]
        else:
            src = circuits[source][j]
        if target == "diagnostic":
            field = kernel.rings(diagnostic_points, src)
            return project(field, axes, n)
        points, turns, starts = rows[target]
        # 源端的匝数包含在 src 内。接收端也要按匝数加总各丝的整圈磁通，得到磁链。
        psi = kernel.rings(points, src)[:, 2]
        return 2 * np.pi * np.add.reduceat(psi * turns, starts)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)  # noqa: UP017 兼容 Python 3.10
    path = OUTPUT_DIR / f"greens_{now:%Y%m%dT%H%M%S%fZ}_{uuid4().hex[:10]}.h5"
    temp = path.with_suffix(".partial")
    matrices = []
    kernel = Kernel()
    done = 0
    total = sum(count[key.split("_")[0]] for key in keys)
    try:
        # 先写临时文件，全部矩阵完成并关闭后再发布，其他面板扫描 .h5 时只看到完整结果。
        with h5py.File(temp, "x") as h:
            h.attrs["schema"] = SCHEMA
            h.attrs["utc"] = now.isoformat()
            h.attrs["selected_json"] = json.dumps(keys)
            save_geometry(h, machine, mesh, grid, cells, circuits, radius)
            group = h.create_group("matrices")
            for key in keys:
                source, target = key.split("_")
                shape = (count[target], count[source])
                unit = "T/A, Wb/A" if target == "diagnostic" else "H"
                block = 128 if source == "plasma" else 8
                chunks = (min(shape[0], 256), min(shape[1], block))
                ds = group.create_dataset(key, shape=shape, dtype="<f8", chunks=chunks, fletcher32=True)
                ds.attrs["unit"] = unit
                ds.attrs["se_names_json"] = json.dumps(se_mapping(key))
                ds.attrs["sha256_order"] = "source-major float64 little-endian"
                digest = hashlib.sha256()
                report(progress, "计算 " + LABELS[key], done, total, key)
                for first in range(0, shape[1], block):
                    last = min(first + block, shape[1])
                    values = np.array(
                        [response(source, target, j) for j in range(first, last)], dtype="<f8"
                    )
                    if not np.isfinite(values).all():
                        raise ValueError(f"{LABELS[key]} 第 {first + 1} 至 {last} 列含非有限值")
                    ds[:, first:last] = values.T
                    digest.update(values.tobytes())
                    done += last - first
                    report(progress, f"{LABELS[key]} · {last}/{shape[1]} 列", done, total, key)
                ds.attrs["sha256"] = digest.hexdigest()
                matrices.append(
                    {
                        "key": key,
                        "label": LABELS[key],
                        "shape": list(shape),
                        "unit": unit,
                        "dataset": ds.name,
                        "sha256": digest.hexdigest(),
                    }
                )
            h.attrs["complete"] = True
        temp.rename(path)
    finally:
        kernel.store.close()
        temp.unlink(missing_ok=True)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(2**20), b""):
            digest.update(chunk)
    return {
        "file": path.name,
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": digest.hexdigest(),
        "geometry": fingerprint(machine),
        "mesh": mesh,
        "matrices": matrices,
        "seconds": time.perf_counter() - start,
    }
