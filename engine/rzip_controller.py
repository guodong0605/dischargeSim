"""离线复现集成模型的 RZIP 外环，计算每帧 CS、PF1 至 PF10 的电流指令。

调用示例
    cfg = parameters()
    control = RzipController(cfg, {"start_s": 0.05})
    target = {"Ip_A": 300000, "R_m": 0.81, "Rmin_m": None}
    previous = {"Ip_A": 290000, "R_m": 0.80, "Rmin_m": None}
    frame = control.step(0.07, cfg["period_s"], target, previous, np.zeros(11))
    command = frame["command_A"]

调用方按外环周期推进，每帧传入当前目标、上一帧测量值和当前前馈。
同一炮重复使用同一个控制器。电源内环、等离子体响应和帧间保持由调用方处理。
"""

import json

import numpy as np

from .data import ROOT


def parameters():
    """读取独立的装置配置。原工程来源与反馈量定义见 JSON 的 source 和 notes。"""
    return json.loads((ROOT / "data/power/rzip.json").read_text(encoding="utf-8"))


def _signals(frame):
    """按原模型端口顺序读取三个物理量，缺测轴暂时退出反馈。"""
    return np.array(
        [frame.get("Ip_A"), frame.get("R_m"), frame.get("Rmin_m")], dtype=float
    )


class RzipController:
    """位置式 PID。每个轴输出相对前馈的绝对修正量，单位 A。"""

    def __init__(self, cfg, settings=None):
        """settings 可覆盖配置中的增益、时间窗、分配矩阵和限值，原始配置保持不变。"""
        self.cfg = {**cfg, **(settings or {})}
        for key in ("enable", "K", "J", "D", "reverse", "maxdu_rate"):
            values = np.asarray(self.cfg[key], dtype=float)
            if values.shape != (3,) or not np.isfinite(values).all():
                raise ValueError(
                    f"RZIP 的 {key} 需要按 Ip、磁轴 R、Rmin 顺序提供三个数值"
                )
            setattr(self, key, values)
        self.start = float(self.cfg["start_s"])
        self.stop = float(self.cfg["stop_s"])
        if not np.isfinite([self.start, self.stop]).all() or self.stop < self.start:
            raise ValueError("请核对 RZIP 反馈起止时刻")
        if np.any(self.maxdu_rate < 0):
            raise ValueError("反馈变化率上限不能为负数")

        self.allocation = np.asarray(self.cfg["allocation"], dtype=float)
        self.lower = np.asarray(self.cfg["lower_A"], dtype=float)
        self.upper = np.asarray(self.cfg["upper_A"], dtype=float)
        if self.allocation.shape != (11, 3) or not np.isfinite(self.allocation).all():
            raise ValueError("反馈分配矩阵应为 11 行、3 列")
        if (
            self.lower.shape != (11,)
            or self.upper.shape != (11,)
            or not np.all(self.lower <= self.upper)
        ):
            raise ValueError("请核对 CS、PF1 至 PF10 的电流上下限")
        self.reset()

    def reset(self):
        """开始新一炮时清零 Stateflow 中的 ePrev、integralState 和 uPrev。"""
        self.previous_error = np.zeros(3)
        self.integral = np.zeros(3)
        self.previous_output = np.zeros(3)

    def step(self, t, dt, reference, measured, feed_A):
        """按原工程的反馈门控、PID、分配和指令限幅顺序计算一帧。

        t 为物理时刻，dt 为外环帧周期，单位 s。不要重复扣除仿真起点。
        reference 和 measured 的字段为 Ip_A、R_m、Rmin_m。R_m 指磁轴大半径。
        feed_A 为 CS、PF1 至 PF10 前馈电流。返回 command_A 可直接驱动电源模型。
        rawCorrection_A 是限幅前反馈，correction_A 是实际指令相对前馈的差值。
        """
        if not np.isfinite(dt) or dt <= 0:
            raise ValueError("RZIP 帧周期必须为正数")
        feed = np.asarray(feed_A, dtype=float)
        if feed.shape != (11,) or not np.isfinite(feed).all():
            raise ValueError("RZIP 前馈需要 CS、PF1 至 PF10 的 11 个电流值")

        # 对应 chart_19 和 chart_36。Ip 通道反向，磁轴通道按目标 Ip 的 kA 数加权。
        # R 来自上一帧 GS.Pc(1)，位置环不使用本帧计算后的磁轴，避免代数环。
        target = _signals(reference)
        error = self.reverse * (target - _signals(measured))
        error[1] *= max(target[0], 1.0) / 1000.0
        in_window = self.start - 1e-12 <= t <= self.stop + 1e-12
        enabled = in_window & (self.enable > 0.5) & np.isfinite(error)
        error[~enabled] = 0.0

        p = np.zeros(3)
        integral = np.zeros(3)
        d = np.zeros(3)
        du = np.zeros(3)
        rate_limited = np.zeros(3, dtype=bool)
        for j in range(3):
            # 失去测量或退出时间窗时只清零该轴，不能保留上一帧的积分或输出。
            if not enabled[j]:
                continue
            # J 是积分时间，D 是微分时间。误差过零时保持积分连续。
            p[j] = self.K[j] * error[j]
            integral[j] = self.integral[j]
            if abs(self.J[j]) > 1e-12:
                integral[j] += self.K[j] * dt / self.J[j] * error[j]
            if abs(self.D[j]) > 1e-12:
                d[j] = self.K[j] * self.D[j] / dt * (error[j] - self.previous_error[j])

            desired = p[j] + integral[j] + d[j]
            change = desired - self.previous_output[j]
            allowed = self.maxdu_rate[j] * dt
            # 限制每帧修正量的变化。变化率设为 0 时锁住上帧输出。
            # 用限速结果反算积分，避免误差持续存在时继续累积。
            if allowed == 0 or abs(change) > allowed:
                du[j] = self.previous_output[j] + np.sign(change) * allowed
                integral[j] = du[j] - p[j] - d[j]
                rate_limited[j] = abs(change) > allowed
            else:
                du[j] = desired

        self.previous_error = error.copy()
        self.integral = integral.copy()
        self.previous_output = du.copy()

        # diMatrix 先分配到绕组，IexSaturation 再限制电流。原工程未将绕组
        # 饱和反馈给 PID，不能用线圈限幅结果再次反算各控制轴的积分。
        raw = self.allocation @ du
        requested = feed + raw
        command = np.clip(requested, self.lower, self.upper)
        return {
            "command_A": command,
            "correction_A": command - feed,
            "rawCorrection_A": raw,
            "enabled": enabled,
            "error": error,
            "P_A": p,
            "I_A": integral,
            "D_A": d,
            "du_A": du,
            "rateLimited": rate_limited,
            "currentLimited": command != requested,
        }
