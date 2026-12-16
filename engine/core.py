"""通用数值接口。示例 rings([[0,0]], [[1,0,1,.001]]) 给出单匝 1 A 圆环在圆心的场。
各次计算独占 Wasm 内存，仅共享编译结果。装置几何、标定、文件读取均在外层处理。
"""

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "target/python"))
import wasmtime

_runtime = wasmtime.Engine()
_module = wasmtime.Module.from_file(_runtime, str(ROOT / "engine/gs.wasm"))


class Kernel:
    """一次计算一个实例。allocate 的长度以 double 计，Wasm 的内存地址以字节计。"""

    def __init__(self):
        self.store = wasmtime.Store(_runtime)
        self.fn = wasmtime.Instance(self.store, _module, []).exports(self.store)

    def call(self, name, inputs, size, start, *args):
        data = np.concatenate([np.asarray(x, "<f8").ravel() for x in inputs])
        if not np.isfinite(data).all() or len(data) > size:
            raise ValueError("核函数输入有缺失或长度不符")
        s, f = self.store, self.fn
        ptr = f["allocate"](s, size)
        try:
            f["memory"].write(s, data.tobytes(), ptr)
            code = f[name](s, ptr, size, *args)
            if code:
                raise ValueError(f"{name} 失败，状态 {code}。请检查网格、范围与输入参数")
            return np.frombuffer(f["memory"].read(s, ptr + start * 8, ptr + size * 8), "<f8")
        finally:
            f["release"](s, ptr, size)

    def rings(self, points, sources):
        """输入 N×2 场点与 M×4 电流丝 [R,Z,安匝,自项半径]，输出 N×3 的 Br、Bz、ψ。"""
        n, m = len(points), len(sources)
        if np.shape(points) != (n, 2) or np.shape(sources) != (m, 4):
            raise ValueError("场点或源点列数错误")
        return self.call("rings", [points, sources], 5 * n + 4 * m, 2 * n + 4 * m, n, m).reshape(n, 3)

    def replay(self, time, drive, tau, gain, dt):
        """逐时刻计算壁电流的模态振幅。时间以秒计，驱动可拼接线圈电流和外加磁链。"""
        nt, nc = drive.shape
        n = len(tau)
        if len(time) != nt or np.any(np.diff(time) <= 0) or gain.shape != (n, nc):
            raise ValueError("时间须递增，驱动列数须与代理矩阵一致")
        offset = 1 + nt + nt * nc + n + n * nc
        return self.call(
            "wall_replay", [dt, time, drive, tau, gain], offset + nt * n, offset, nt, n, nc
        ).reshape(nt, n)

    def fixed(self, case, steps=150, trace=False):
        """指定闭合 LCFS 求 ψ 和 Jφ。ψ 在边界取零，返回网格外的无效值只用于遮罩。"""
        nr, nz = case["grid"]
        p, poly = case["plasma"], np.asarray(case["boundary"])
        a = p["profile"]
        stride = max(1, (steps + 159) // 160) if trace else 0
        header = [
            nr,
            nz,
            len(poly),
            steps,
            *case["bounds"],
            p["Ip_A"],
            p["R0_m"],
            p["Z0_m"],
            a["fp_ratio"],
            a["beta_p"],
            a["beta_f"],
            0.45,
            stride,
            a["alpha_p"],
            a["alpha_f"],
        ]
        n = nr * nz
        size = ((steps + stride - 1) // stride) * (n + 4) if trace else 0
        res = self.call(
            "solve_profile",
            [header, poly],
            max(len(header) + poly.size, 8 + 3 * steps + 2 * n + size),
            0,
        )
        k = 8 + 3 * int(res[0])
        return {
            "snapshots": res[k + 2 * n : k + 2 * n + int(res[6]) * (n + 4)].reshape(-1, n + 4),
            "converged": bool(res[1]),
            "axis": res[2:4],
            "axisPsi": res[4],
            "edgePsi": 0.0,
            "integral_A": res[5],
            "history": res[8:k].reshape(-1, 3),
            "psi": res[k : k + n].reshape(nz, nr),
            "J": res[k + n : k + 2 * n].reshape(nz, nr),
        }
