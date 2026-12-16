"""复用 HDF5 中与当前反演网格完全匹配的等离子体测量响应。

例如 H, path = plasma_response(machine, grid, mask, 5)。无匹配文件时由调用方直接计算。
"""

import hashlib
import json

import h5py
import numpy as np

from .data import fingerprint
from .geometry import names
from .greens import KERNEL_SHA256, OUTPUT_DIR, SCHEMA


def latest_file(machine):
    """只读表头，页面刷新后仍可查看最近保存的矩阵和对应剖分。"""
    from .greens import LABELS

    geometry = fingerprint(machine)
    for path in sorted(OUTPUT_DIR.glob("greens_*.h5"), reverse=True):
        try:
            with h5py.File(path, "r") as h:
                a = h.attrs
                if (
                    not a.get("complete")
                    or a.get("schema") != SCHEMA
                    or a.get("geometry_sha256") != geometry
                    or a.get("kernel_sha256") != KERNEL_SHA256
                ):
                    continue
                matrices = [
                    {"key": key, "label": LABELS[key], "shape": h["matrices/" + key].shape}
                    for key in json.loads(a["selected_json"])
                ]
                return {
                    "path": str(path),
                    "bytes": path.stat().st_size,
                    "mesh": json.loads(a["mesh_json"]),
                    "matrices": matrices,
                }
        except (OSError, KeyError, ValueError):
            continue
    return None


def plasma_response(machine, grid, inside, probe_n):
    """核对版本、通道顺序、探针剖分、环电流等效半径与全部 R/Z 坐标后才可复用。"""
    geometry = fingerprint(machine)
    nz, nx = inside.shape
    core = 0.23 * min(grid[1, 1] - grid[0, 0])
    for path in sorted(OUTPUT_DIR.glob("greens_*.h5"), reverse=True):
        try:
            with h5py.File(path, "r") as h:
                a = h.attrs
                if (
                    not a.get("complete")
                    or a.get("schema") != SCHEMA
                    or a.get("geometry_sha256") != geometry
                    or a.get("kernel_sha256") != KERNEL_SHA256
                ):
                    continue
                mesh = json.loads(a["mesh_json"])
                if (mesh["nx"], mesh["nz"], mesh["probe_n"]) != (nx, nz, probe_n):
                    continue
                if not np.array_equal(h["plasma/r_m"][:], grid[0, :, 0]) or not np.array_equal(
                    h["plasma/z_m"][:], grid[:, 0, 1]
                ):
                    continue
                if abs(h["plasma"].attrs["core_m"] - core) > 1e-14 or list(
                    h["diagnostic/name"].asstr()[:]
                ) != names(machine):
                    continue
                ds = h["matrices/plasma_diagnostic"]
                if ds.shape != (len(names(machine)), nx * nz):
                    continue
                H = ds[:]
                if (
                    hashlib.sha256(H.T.astype("<f8", copy=False).tobytes()).hexdigest()
                    != ds.attrs["sha256"]
                ):
                    continue
                # 保持与逐列现场计算相同的内存顺序，避免线性代数库改变求和顺序。
                return np.ascontiguousarray(H[:, inside.ravel()]), path.name
        except (OSError, ValueError, KeyError):
            # 允许同一目录保留旧版本、仅选其他矩阵的文件或损坏文件，按生成时间寻找下一份。
            continue
    return None, None
