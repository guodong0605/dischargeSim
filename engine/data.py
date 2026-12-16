"""JSON 装置和工况入口。只读取已知文件，调用者也可以直接传入字典。"""

import hashlib
import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    path = ROOT / "config" / (name + ".json")
    # 离线算例只需通用的采样与评分规则，实机地址留在个人的 local.json 中。
    if name == "local" and not path.is_file():
        path = path.with_name("local.example.json")
    return json.loads(path.read_text(encoding="utf-8"))


def fingerprint(machine):
    """保护标定矩阵的行列顺序与几何。浏览器重写 JSON 后仍以数值语义比较。"""

    def normalize(v):
        if isinstance(v, list):
            return [normalize(x) for x in v]
        if isinstance(v, dict):
            return {k: normalize(x) for k, x in v.items()}
        if isinstance(v, (int, float)):
            return float(format(v, ".14g")) if v else 0.0
        return v

    parts = [machine[k] for k in ["coils", "probes", "loops", "vessel"]]
    return hashlib.sha256(json.dumps(normalize(parts), sort_keys=True).encode()).hexdigest()


def clean(x):
    """JSON 不含 NaN。无效测量和固定域外的网格点用 null 表示。"""
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (tuple, list)):
        return [clean(v) for v in x]
    if isinstance(x, np.ndarray):
        if x.dtype.kind == "f" and not np.isfinite(x).all():
            return np.where(np.isfinite(x), x, None).tolist()
        return x.tolist()
    if isinstance(x, np.generic):
        x = x.item()
    if isinstance(x, float) and not np.isfinite(x):
        return None
    return x


def save(path, data):
    path.write_text(
        json.dumps(clean(data), ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8"
    )
