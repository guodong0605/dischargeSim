"""电磁对比的实测波形。例 run({"task":"field","params":{"compare":True,
"source":"database","shot":23951,"time_s":-0.85,"average_s":0.005}})。
数据库结果已扣除 TF，原始电压须先去漂移和 TF。磁场统一为 T，整圈磁通为 Wb。
"""

import re
import sys

import numpy as np

from .data import read


def report(progress, message, done=0, total=0, channel=""):
    """发出实际取数状态。命令行调用没有进度接收者时保持静默。"""
    if progress:
        progress(
            {"kind": "download", "message": message, "done": done, "total": total, "channel": channel}
        )


def corrected_voltage(t, v, pre, post, tf, tf_V_A):
    """用前后基线均值拟合直线，减掉慢漂移及 TF 拾取电压，结果仍为 V。"""
    level = v[pre].mean()
    slope = (v[post].mean() - level) / (t[post].mean() - t[pre].mean())
    return v - level - slope * (t - t[pre].mean()) - tf * tf_V_A


def download(shot, channels, time_spec, config, progress):
    """同一炮只开一次树。每批同时请求时间、波形和单位，缺测保留通道名。"""
    if config["mdsplus"] not in sys.path:
        sys.path.insert(0, config["mdsplus"])
    import mdsplus_api as api

    if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", n) for n in channels):
        raise ValueError("采集通道名称不合法")
    start, end, dt = time_spec
    t = np.arange(round((end - start) / dt) + 1) * dt + start
    signals = {}
    failed = []
    report(progress, f"正在连接 MDSplus · #{shot}", 0, len(channels))
    with api.Connection(api.server_ip_pre or config["server"]) as conn:
        conn.openTree("exl50u", shot)
        conn.get(f"SetTimeContext({start},{end},{dt})")
        names = list(channels)
        for off in range(0, len(names), 16):
            batch = names[off : off + 16]
            queries = conn.getMany()
            for name in batch:
                queries.append("x" + name, rf"dim_of(\{name})")
                queries.append("y" + name, rf"\{name}")
                queries.append("u" + name, rf"units_of(\{name})")
            result = queries.execute()
            for name in batch:
                if any("value" not in result[p + name] for p in "xyu"):
                    failed.append(name)
                    continue
                x, y, unit = [queries.get(p + name).value for p in "xyu"]
                # 部分炮的 Ip 节点单位字段为空，沿用 channels.json 的 kA 定义。
                unit = str(unit).strip()
                if unit.casefold() != channels[name].casefold() and not (
                    unit == "" and channels[name] == "kA"
                ):
                    raise ValueError(f"{name} 返回单位 {unit}，预期 {channels[name]}，请核对通道表")
                x, y = np.asarray(x).ravel(), np.asarray(y).ravel()
                if len(x) < 2 or len(x) != len(y) or not np.all(np.diff(x) > 0):
                    failed.append(name)
                    continue
                # 部分 _RES 节点总是返回整炮，原始采样则落在毫秒区间中心。
                # 逐通道按时间对齐，禁止将未测到的区间用首尾值填满。
                values = np.interp(t, x, y)
                values[(t < x[0] - 0.51 * dt) | (t > x[-1] + 0.51 * dt)] = np.nan
                signals[name] = values
            last = next((s for s in reversed(batch) if s in signals), "")
            report(
                progress,
                f"已下载 {len(signals)} 路 · 缺测 {len(failed)} 路",
                off + len(batch),
                len(names),
                last,
            )
        conn.closeAllTrees()
    return t, signals, failed


def read_live(q, order, coils, mapping, cache, inverse=False):
    """读入波形，按装置表排列 CS/PF。反演还需要独立测得的 Ip。缓存保留原始量。"""
    shot = int(q["shot"])
    progress = q.get("_progress")
    direct = q["source"] == "database"
    if not direct and shot < mapping["min_shot"]:
        raise ValueError("此炮早于当前原始电压标定表的生效炮号")
    drives = [mapping["drive"][name] for name in coils]
    channels = {name.lstrip("-"): "A" for name in drives if name}
    if inverse:
        channels[mapping["ip"]] = mapping["ip_unit"]
    if not direct:
        channels[mapping["tf"]] = "A"
    sensors = mapping["sensors"]
    if direct:
        table = read("result_channels")["sensors"]
        requested = [table[n]["database"] for n in order]
        channels.update({table[n]["database"]: table[n]["database_unit"] for n in order})
    else:
        requested = [sensors[n]["channel"] for n in order]
        channels.update(dict.fromkeys(requested, "V"))
    cfg = read("local")
    key = (shot, tuple(channels.items()), tuple(mapping["time_s"]), cfg["server"])
    # 服务仅保留两组最近数据。切换时刻、重调 k 或调整电流不重复下载。
    if cache is not None and q.get("refresh"):
        cache.pop(q["source"], None)
    old = cache.get(q["source"]) if cache is not None else None
    reused = bool(old and old[0] == key)
    if reused:
        t, raw, failed = old[1]
        report(progress, f"复用 #{shot} 波形", len(channels), len(channels))
    else:
        t, raw, failed = download(shot, channels, mapping["time_s"], cfg, progress)
        if cache is not None and not failed:
            cache[q["source"]] = (key, (t, raw, failed))
    missing_drive = [name for name in failed if channels[name] in ("A", "kA")]
    if missing_drive:
        raise ValueError("缺少驱动通道 " + ", ".join(missing_drive))
    pre, _post = [(t >= a) & (t <= b) for a, b in mapping["baseline_s"]]
    currents = np.column_stack(
        [
            raw[n.lstrip("-")] * (-1 if n.startswith("-") else 1) if n else np.zeros_like(t)
            for n in drives
        ]
    )
    currents -= currents[pre].mean(axis=0)
    if not np.isfinite(currents).all():
        raise ValueError("驱动波形未覆盖指定范围，请检查本炮数据")
    return t, currents, raw, requested, reused


def inverse_signals(q, model, mapping, cache):
    """反演使用逐毫秒的实测点。涡流模型从通电前递推，不将电磁面板的平均窗口带入反演。"""
    t, currents, raw, requested, reused = read_live(
        q, model["sensorNames"], model["coilNames"], mapping, cache, True
    )
    direct = q["source"] == "database"
    if not direct:
        pre, post = [(t >= a) & (t <= b) for a, b in mapping["baseline_s"]]
        tf = raw[mapping["tf"]] - raw[mapping["tf"]][pre].mean()
    Y = np.full((len(t), len(requested)), np.nan)
    for j, channel in enumerate(requested):
        if channel not in raw:
            continue
        if direct:
            Y[:, j] = raw[channel]
        else:
            sensor = mapping["sensors"][model["sensorNames"][j]]
            Y[:, j] = (
                corrected_voltage(t, raw[channel], pre, post, tf, sensor["tf_V_A"]) * sensor["gain"]
            )
    ip = raw[mapping["ip"]] * (1000 if mapping["ip_unit"] == "kA" else 1)
    return {
        "t": t,
        "Ic": currents,
        "ip": ip,
        "Y": Y,
        "channels": requested,
        "source": q["source"],
        "reused": reused,
    }


def live_frame(q, order, coils, mapping, cache, times=None):
    """按共同采样时刻插值，再对各路取平均。只在单独读取时使用本源的时间网格。"""
    t, currents, raw, requested, reused = read_live(q, order, coils, mapping, cache)
    direct = q["source"] == "database"
    sensors = mapping["sensors"]
    pre, post = [(t >= a) & (t <= b) for a, b in mapping["baseline_s"]]
    if times is None:
        times = t[window(t, q)]
    if times[0] < t[0] - 1e-8 or times[-1] > t[-1] + 1e-8:
        raise ValueError("所选时间窗超出该来源的采样范围")
    report(q.get("_progress"), "正在计算窗口均值" if direct else "正在扣除漂移、TF，平均电压并换算")
    if not direct:
        tf = raw[mapping["tf"]] - raw[mapping["tf"]][pre].mean()
    signal = np.full(len(order), np.nan)
    for j, (name, channel) in enumerate(zip(order, requested)):
        if channel not in raw:
            continue
        if direct:
            # 结果通道已标定，禁止重复乘 k 或再次扣除 TF。
            signal[j] = np.interp(times, t, raw[channel]).mean()
        else:
            item = sensors[name]
            voltage = corrected_voltage(t, raw[channel], pre, post, tf, item["tf_V_A"])
            signal[j] = np.interp(times, t, voltage).mean() * item["gain"]
    return frame(q, t, times, currents, coils, signal, q["source"], requested, reused)


def snapshot_frame(q, order, coils, mapping, path, times=None):
    """读取留存波形。raw 保存去漂移和 TF 后的等效电压，database 的数值已是 T 或 Wb。
    例如 target/measurements/23837/raw.npz。按测点名重排，避免错配其他版本的通道。
    """
    report(q.get("_progress"), f"读取 #{q['shot']} 本地波形快照")
    with np.load(path, allow_pickle=False) as data:
        if int(data["shot"]) != int(q["shot"]) or data["source"].item() != q["source"]:
            raise ValueError("本地波形炮号或来源不符，请重新取数")
        t = data["t"]
        if times is None:
            times = t[window(t, q)]
        if times[0] < t[0] - 1e-8 or times[-1] > t[-1] + 1e-8:
            raise ValueError("所选时间窗超出快照范围")
        names = data["sensorNames"].tolist()
        drives = data["coilNames"].tolist()
        ix = [names.index(n) for n in order]
        channels = data["channels"][ix].tolist()
        currents = data["Ic"][:, [drives.index(n) for n in coils]]
        if q["source"] == "raw":
            # 已扣除的 TF 串扰与接线有关。换接线后必须重新取原电压，不能拿旧波形换标签。
            rows = [mapping["sensors"][n] for n in order]
            if channels != [r["channel"] for r in rows] or not np.array_equal(
                data["tf_V_A"][ix], [r["tf_V_A"] for r in rows]
            ):
                raise ValueError("原始电压接线或 TF 参数已改变，请用“重新取数”在线读取")
            wave = data["corrected_V"][:, ix]
            gain = np.array([r["gain"] for r in rows])
        else:
            table = read("result_channels")["sensors"]
            if channels != [table[n]["database"] for n in order]:
                raise ValueError("数据库通道已改变，请重新取数")
            wave = data["Y"][:, ix]
            gain = 1
    mean = np.array([np.interp(times, t, row).mean() for row in wave.T])
    result = frame(q, t, times, currents, coils, mean * gain, q["source"], channels)
    result["snapshot"] = "本地快照"
    return result


def window(t, q):
    """以选定时刻附近的采样点为中心。区间左闭右开，宽度为零则只取最近点。"""
    width = q.get("average_s", 0.005)
    time = q["time_s"]
    if not np.isfinite(width) or width < 0:
        raise ValueError("平均窗口须为非负数")
    if not t[0] - 1e-8 <= time <= t[-1] + 1e-8:
        raise ValueError(f"实测数据时间范围 {t[0]:.3f} 至 {t[-1]:.3f} s")
    i = int(np.argmin(abs(t - time)))
    if width == 0:
        return np.array([i])
    mask = (t >= t[i] - width / 2 - 1e-10) & (t < t[i] + width / 2 - 1e-10)
    return np.flatnonzero(mask) if mask.any() else np.array([i])


def frame(q, t, times, currents, coils, signal, source, requested, reused=False):
    """诊断和电流使用相同时间窗。附上实际采样区间和通道信息以便导出复核。"""
    missing = [name for name, v in zip(requested, signal) if not np.isfinite(v)]
    if len(missing) == len(signal):
        raise ValueError("没有可用诊断数据，缺测 " + ", ".join(missing))
    # 偶数个采样点时中心取右侧一点，与 window 的左闭右开约定相同。
    drive = [np.interp(times, t, trace).mean() for trace in currents.T]
    return {
        "shot": q["shot"],
        "source": source,
        "signal": signal,
        "channels": requested,
        "time_s": times[np.argmin(abs(times - q["time_s"]))],
        "window_s": [times[0], times[-1]],
        "sampleTimes_s": times,
        "sampleCount": len(times),
        "missing": missing,
        "reused": reused,
        "currents_A": dict(zip(coils, drive)),
        "coilNames": coils,
        "coilTime_s": t,
        "coilTraces_A": currents,
    }
