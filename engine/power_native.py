"""混合电源 C 模型的离线回放接口。

调用示例：result = replay(np.array([-0.5, -0.49]), np.zeros((2, 11)))
各列按 CS、PF1 至 PF10 排列。输入物理秒和 A，输出原时轴的电流、端电压及运行模式。
每次回放启动一个独立进程，使 Simscape 初值、求解器状态和日志互不干扰。
"""

import hashlib
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import numpy as np

from .data import ROOT

EXECUTABLE = ROOT / "target/power-native/power_native.exe"
STEP_EXECUTABLE = EXECUTABLE.with_name("power_step.exe")
STEP_S = 40e-6


def available():
    return EXECUTABLE.is_file()


def step_available():
    return STEP_EXECUTABLE.is_file()


def last_time(path):
    """只从 CSV 尾部读取一条已写完的记录，不把残缺行当成计算进度。"""
    if not path.exists():
        return 0.0
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 4096))
        lines = stream.read().split(b"\n")
    return float(lines[-2].split(b",")[0]) if len(lines) > 1 else 0.0


def run_model(folder, stop_s, progress):
    """运行到指定时长。浏览器断开或进度回调失败时，回收本次回放进程。"""
    with (folder / "run.log").open("wb") as log:
        process = subprocess.Popen(
            [str(EXECUTABLE), "input.csv", "output.csv"],
            cwd=folder,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            while process.poll() is None:
                if progress:
                    elapsed = last_time(folder / "output.csv")
                    progress(
                        {
                            "kind": "power",
                            "fraction": min(1, elapsed / stop_s),
                            "message": f"C 模型仿真 {elapsed * 1000:.0f} ms / {stop_s * 1000:.0f} ms",
                        }
                    )
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    if process.returncode:
        detail = (folder / "run.log").read_text(errors="replace").strip()[-500:]
        raise ValueError(f"电源模型中断（{process.returncode}） {detail}")


def resample(sim_s, raw):
    """连续量按时间线性插值，离散模式保持最近一拍。越限判断使用完整步长记录。"""
    if raw.ndim != 2 or raw.shape[1] != 34 or not np.isfinite(raw).all():
        raise ValueError("电源模型应输出时间、电流、运行模式和端电压共 34 列有限值")
    clock = raw[:, 0]
    if (
        clock[0] != 0
        or np.any(abs(np.diff(clock) - STEP_S) > 1e-10)
        or clock[-1] + 1e-10 < sim_s[-1]
    ):
        raise ValueError("电源模型输出时标缺失，请检查 40 μs 基本步长及仿真终点")
    amps, modes, volts = raw[:, 1:12], raw[:, 12:23], raw[:, 23:34]
    sample = np.searchsorted(clock, sim_s + 1e-12, side="right") - 1

    def interpolate(values):
        return np.column_stack([np.interp(sim_s, clock, col) for col in values.T])

    i, u = interpolate(amps), interpolate(volts)
    # 非整步终点需要后一拍插值，但不把设计终点之后的峰值算入统计。
    end = sample[-1] + 1
    return {
        "current_A": i,
        "mode": modes[sample].astype(int),
        "applied_V": u,
        "min_A": np.minimum(amps[:end].min(axis=0), i[-1]),
        "max_A": np.maximum(amps[:end].max(axis=0), i[-1]),
        "appliedPeak_V": np.maximum(abs(volts[:end]).max(axis=0), abs(u[-1])),
        "note": "独立混合电源模型，首点从模型初值启动，全程电流闭环，励磁 57.5 V。"
        "端电压取瞬时值，峰值按 40 μs 统计。未接入位置外环，部分电阻与集成模型不同。",
    }


def _inputs(time_s, reference_A):
    """检查时轴及通道数，并将物理时间首点平移到仿真 0 s。"""
    time_s = np.asarray(time_s, dtype=float)
    reference_A = np.asarray(reference_A, dtype=float)
    if (
        time_s.ndim != 1
        or len(time_s) < 2
        or not np.isfinite(time_s).all()
        or np.any(np.diff(time_s) <= 0)
    ):
        raise ValueError("电源模型需要至少两个严格递增的时间点")
    if reference_A.shape != (len(time_s), 11) or not np.isfinite(reference_A).all():
        raise ValueError("每个时刻需提供 CS 和 PF1 至 PF10 的 11 路电流（A）")
    sim_s = time_s - time_s[0]
    if sim_s[-1] > 4.0:
        raise ValueError(
            "原混合模型的励磁场景仅覆盖 4 秒，请缩短设计波形或延长模型场景"
        )
    return sim_s, reference_A


class NativePlant:
    """在同一个 C 进程内逐段推进电源，供 Python 外环按反馈更新下一段指令。

    示例
        with NativePlant(t, ref, print) as plant:
            amps = plant.advance(k, ref[:k+1])
            # 用 amps[-1] 计算后续指令。k 时刻本身已经执行，不能再改。
            plant.advance(len(t)-1, ref[k:])
            result = plant.finish()
    """

    def __init__(self, time_s, reference_A, progress=None):
        self.sim_s, self.reference = _inputs(time_s, reference_A)
        self.progress = progress
        self.next_progress = 0.0
        self.block = 0
        self.start = 0
        self.last_command = None
        self.offset = 0
        self.blocks = []

    def __enter__(self):
        if not step_available():
            raise ValueError(
                "请先执行 python verification/power_native/build.py --step-only"
            )
        self.session = ExitStack()
        try:
            tmp = TemporaryDirectory(prefix="step_", dir=STEP_EXECUTABLE.parent)
            self.folder = Path(self.session.enter_context(tmp))
            # 只预置时标，避免误用尚未经过外环修正的未来电流。
            table = np.column_stack([self.sim_s, np.zeros_like(self.reference)])
            np.savetxt(self.folder / "input.csv", table, delimiter=",", fmt="%.17g")
            self.output = self.folder / "output.csv"
            self.ready = self.folder / "ready.bin"
            self.log = self.folder / "run.log"
            stream = self.session.enter_context(self.log.open("wb"))
            self.process = subprocess.Popen(
                [str(STEP_EXECUTABLE), "input.csv", "output.csv"],
                cwd=self.folder,
                stdin=subprocess.PIPE,
                stdout=stream,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.session.callback(self._stop)
        except BaseException:
            self.session.close()
            raise
        return self

    def _stop(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.process.stdin.close()

    def __exit__(self, *exc):
        self.session.close()

    def _wait(self, final):
        """中间段等待 C 写完并暂停，末段等待 GRT 正常退出。"""
        while self.process.poll() is None:
            if (
                not final
                and self.ready.exists()
                and self.ready.stat().st_size >= self.block
            ):
                return
            if self.progress and monotonic() >= self.next_progress:
                t = last_time(self.output)
                self.progress(
                    {
                        "kind": "power",
                        "fraction": min(1, t / self.sim_s[-1]),
                        "message": f"C 电源闭环仿真 {t * 1000:.0f} ms / {self.sim_s[-1] * 1000:.0f} ms",
                    }
                )
                self.next_progress = monotonic() + 2
            try:
                self.process.wait(timeout=0.035)
            except subprocess.TimeoutExpired:
                continue
        if not final or self.process.returncode:
            detail = self.log.read_text(errors="replace").strip()[-500:]
            raise ValueError(
                f"电源分段仿真提前退出（{self.process.returncode}） {detail}"
            )

    def advance(self, end_index, command_A):
        """执行 [上段末点, end_index]，返回同一时轴上的 11 路模型电流（A）。"""
        if not self.start <= end_index < len(self.sim_s) or (
            self.block and end_index == self.start
        ):
            raise ValueError("电源分段结束索引必须逐段递增且位于仿真时轴内")
        final = end_index == len(self.sim_s) - 1
        times = self.sim_s[self.start : end_index + 1]
        stop = times[-1]
        if not final and abs(round(stop / STEP_S) * STEP_S - stop) > 1e-12:
            raise ValueError("外环采样时刻相对仿真起点须对齐 40 μs，最后一段可非整步")
        command = np.asarray(command_A, dtype="<f8")
        if command.shape != (len(times), 11) or not np.isfinite(command).all():
            raise ValueError("本段电流指令需包含首末点，每个时刻 11 路")
        if self.block and not np.allclose(
            command[0], self.last_command, rtol=0, atol=1e-9
        ):
            raise ValueError("上一段的末点已在电源模型中执行，下一段首点应保持相同指令")

        # C 在读取结束索引前一直等待。先写完新指令，再通过标准输入放行。
        new = command[1:] if self.block else command
        new.tofile(self.folder / "command.bin")
        self.process.stdin.write(f"{end_index}\n".encode("ascii"))
        self.process.stdin.flush()
        self.block += 1
        self._wait(final)

        # 每次只读新增的 40 μs 数据。上一段最后一拍是两段的公共采样点。
        with self.output.open("rb") as stream:
            stream.seek(self.offset)
            raw = np.loadtxt(stream, delimiter=",", ndmin=2)
            self.offset = stream.tell()
        expected = self.blocks[-1][-1, 0] + STEP_S if self.blocks else 0.0
        if (
            not raw.size
            or raw.shape[1] != 34
            or not np.isfinite(raw).all()
            or abs(raw[0, 0] - expected) > 1e-10
            or np.any(abs(np.diff(raw[:, 0]) - STEP_S) > 1e-10)
            or raw[-1, 0] + 1e-10 < stop
            or (not final and raw[-1, 0] > stop + 1e-10)
        ):
            raise ValueError("电源段输出未覆盖本段或在分段处丢失了 40 μs 采样点")
        samples = np.vstack([self.blocks[-1][-1], raw]) if self.blocks else raw
        self.blocks.append(raw)
        self.start = end_index
        self.last_command = command[-1].copy()
        return np.column_stack(
            [np.interp(times, samples[:, 0], col) for col in samples[:, 1:12].T]
        )

    def finish(self):
        """汇总完整的基本步记录，沿用整炮接口对电压、电流和模式的统计定义。"""
        if self.start != len(self.sim_s) - 1:
            raise ValueError("电源模型尚未推进到设计终点")
        result = resample(self.sim_s, np.concatenate(self.blocks))
        result["note"] = (
            "独立混合电源模型按外环采样时刻逐段推进，调节器和整流器状态连续。"
            "电流闭环励磁 57.5 V，端电压取瞬时值，峰值按 40 μs 统计。"
            "部分电阻与集成模型不同。"
        )
        return {**result, "reusedNative": False}


def replay(time_s, reference_A, progress=None):
    """将物理时间首点平移到模型 0 s，保留原时间间隔和电流值。"""
    if not available():
        raise ValueError(
            "未找到混合电源模型，请先按 verification/power_native 中的说明编译"
        )
    sim_s, reference_A = _inputs(time_s, reference_A)
    # 调整校核电压不会改变 C 内环。只复用最近一次完整求解，程序或任一输入点改变时重算。
    table = np.column_stack([sim_s, reference_A])
    signature = hashlib.sha256(EXECUTABLE.read_bytes())
    signature.update(table.tobytes())
    key = signature.hexdigest()
    cache = EXECUTABLE.with_name("last-run.npz")
    if cache.exists():
        with np.load(cache, allow_pickle=False) as saved:
            if key == saved["key"].item():
                return {**resample(sim_s, saved["raw"]), "reusedNative": True}
    with TemporaryDirectory(prefix="run_", dir=EXECUTABLE.parent) as tmp:
        folder = Path(tmp)
        np.savetxt(folder / "input.csv", table, delimiter=",", fmt="%.17g")
        run_model(folder, sim_s[-1], progress)
        raw = np.loadtxt(folder / "output.csv", delimiter=",")
        result = resample(sim_s, raw)
        # 通过校验后再替换缓存，用户中止时保留上一份结果。
        np.savez(folder / "complete.npz", key=key, raw=raw)
        (folder / "complete.npz").replace(cache)
    return {**result, "reusedNative": False}
