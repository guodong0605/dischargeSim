"""壁电流时序、诊断补偿与真空炮校验。
外层适配 MAT、MDSplus 和自定义波形。replay() 只接收数组，不访问数据库。
"""

import contextlib
import re
import sys

import numpy as np
from scipy.io import loadmat

from .data import ROOT, fingerprint, read
from .geometry import bands, filament, names
from .geometry import signal as response
from .magfield import archived_signals
from .measurement import (
    corrected_voltage,
    frame,
    inverse_signals,
    live_frame,
    report,
    snapshot_frame,
    window,
)


def archive(shot, config):
    """从此前 MATLAB 回放输入读取两炮数据，保留各自的接线和基线处理。"""
    root = ROOT / config["archive"]
    if shot not in (23951, 23689):
        raise FileNotFoundError(f"本地无 #{shot}")
    d = loadmat(root / f"offlineRSI/data/input{shot}.mat", simplify_cells=True)
    if shot == 23951:
        v = loadmat(root / "results/calibration/validation.mat", simplify_cells=True)

        def aligned(key):
            return np.interp(d["t"], v["time_s"], v[key], left=np.nan, right=np.nan)

        return {
            "t": d["t"],
            "Ic": d["Ic"],
            "Y": d["Y"],
            "ip": aligned("ip_monitor_kA") * 1000,
            "net": aligned("ieddy_kA") * 1000,
            "voltage": aligned("eddy01_V"),
            "limited": aligned("suspected_limit") > 0,
        }
    a = np.genfromtxt(root / "offlineRSI/results/current23689.csv", delimiter=",", names=True)
    return {
        "t": d["time_s"],
        "Ic": d["Icoil_A"],
        "Y": d["Y"],
        "net": a["ieddy_kA"] * 1000,
        "ip": d["measuredIp_A"],
        "voltage": a["eddy01_V"],
        "phi": d["phi_Wb"],
        "used": d["usedEFIT"],
    }


def live(shot, model, requested, config, mapping, progress=None):
    """按已配置的测点和传感器增益取数。原始线圈 A，诊断 V，Ip 及净涡流 kA。"""
    if shot < mapping["min_shot"]:
        raise ValueError("本炮超出当前标定系数版本，请配置对应炮段 channels.json")
    if config["mdsplus"] not in sys.path:
        sys.path.insert(0, config["mdsplus"])
    sensors = mapping["sensors"]
    drive = [mapping["drive"][c] for c in model["coilNames"]]
    channels = [s.lstrip("-") for s in drive if s]
    channels += [mapping["tf"], mapping["ip"], mapping["net"], config["raw_net"]]
    channels += [sensors[s]["channel"] for s in requested]
    channels = list(dict.fromkeys(channels))
    report(progress, f"正在连接 MDSplus · #{shot}", 0, len(channels))
    start, end, dt = mapping["time_s"]
    t = np.arange(round((end - start) / dt) + 1) * dt + start
    raw = {}
    # 分批读取，缺少某一路磁测量时保留缺测标志。严禁把缺失的驱动误作零电流。
    with contextlib.redirect_stdout(sys.stderr):
        from mdsplus_api import EXL50U_db_multi

        for off in range(0, len(channels), 32):
            batch = channels[off : off + 32]
            x, y, units = EXL50U_db_multi(shot, batch, [start, end, dt])
            if len(batch) == 1:
                x, y, units = [x], [y], [units]
            for name, ts, v, unit in zip(batch, x, y, units):
                if len(ts) > 1 and len(ts) == len(v):
                    raw[name] = np.interp(t, ts, v)
            report(
                progress,
                f"已下载 {len(raw)} 路",
                off + len(batch),
                len(channels),
                next((n for n in reversed(batch) if n in raw), ""),
            )
    required = [s.lstrip("-") for s in drive if s] + [mapping["tf"]]
    missing = [s for s in required if s not in raw]
    if missing:
        raise ValueError("MDSplus 缺少驱动通道 " + ", ".join(missing))
    pre, post = [(t >= a) & (t <= b) for a, b in mapping["baseline_s"]]
    ic = np.column_stack(
        [raw[s.lstrip("-")] * (-1 if s.startswith("-") else 1) if s else np.zeros_like(t) for s in drive]
    )
    ic -= ic[pre].mean(axis=0)
    tf = raw[mapping["tf"]] - raw[mapping["tf"]][pre].mean()
    Y = np.full((len(t), len(model["sensorNames"])), np.nan)
    for s in requested:
        item = sensors[s]
        if item["channel"] not in raw:
            continue
        v = raw[item["channel"]]
        corrected = corrected_voltage(t, v, pre, post, tf, item["tf_V_A"])
        Y[:, model["sensorNames"].index(s)] = corrected * item["gain"]
    empty = np.full_like(t, np.nan)
    return {
        "t": t,
        "Ic": ic,
        "Y": Y,
        "net": raw.get(mapping["net"], empty) * 1000,
        "ip": raw.get(mapping["ip"], empty) * 1000,
        "voltage": raw.get(config["raw_net"], empty),
    }


def sensor_mapping(overrides):
    """以装置测点名关联 Excel 的采集通道，返回本次取数使用的 V → T 或 Wb 映射。
    overrides 只含用户保存过的行，例如 {"MP001T":{"k":-0.075}}。
    硬件积分器的 RC 仅作标定记录，已有 k 时不重复积分，不修改 TF 串扰系数。
    """
    mapping = read("channels")
    for row in read("diagnostics")["rows"]:
        name = row["id"]
        item = {**row, **overrides.get(name, {})}
        units = (
            {"Web_V": 1, "Wb_V": 1, "mWb_V": 1e-3}
            if row["group"] == "FLUX"
            else {"T_V": 1, "mT_V": 1e-3, "G_V": 1e-4}
        )
        if item["unit"] not in units or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", item["channel"]):
            raise ValueError(f"{name} 的采集通道名或单位无效")
        gain = float(item["k"]) * units[item["unit"]]
        if not np.isfinite(gain):
            raise ValueError(f"{name} 的标定系数无效")
        mapping["sensors"][name].update(channel=item["channel"], gain=gain)
    return mapping


def acquire(q, model, requested):
    """默认优先本地文件，仅在缺少归档时转到 MDSplus。返回实际来源。"""
    shot, cfg = int(q["shot"]), read("local")
    if q["source"] == "archive":
        report(q.get("_progress"), f"正在读取本地归档 · #{shot}")
        try:
            return dict(**archive(shot, cfg), source="archive")
        except FileNotFoundError:
            pass
    data = live(
        shot, model, requested, cfg, sensor_mapping(q.get("calibration", {})), q.get("_progress")
    )
    return dict(**data, source="mds")


def field_frame(d, q, downloads=None, times=None):
    """读取单一来源。times 是其他来源已确定的共同采样时刻，单位 s。"""
    order = names(d)
    coils = [c["name"] for c in d["coils"]]
    source = q["source"]
    # 电磁响应允许复查本地留存的波形。重新取数及其后续选时优先用本次下载。
    folder = read("local").get("measurement_cache")
    key = ("online", int(q["shot"]), source)
    use_local = folder and not q.get("refresh") and not (downloads or {}).get(key)
    path = ROOT / folder / str(int(q["shot"])) if use_local else None
    if source in ("database", "raw", "mds"):
        mapping = read("channels") if source == "database" else sensor_mapping(q.get("calibration", {}))
        if path and (path / (source + ".npz")).is_file():
            return snapshot_frame(q, order, coils, mapping, path / (source + ".npz"), times)
        result = live_frame(q, order, coils, mapping, downloads, times)
        if downloads is not None and q.get("refresh"):
            downloads[key] = True
        return result
    if source == "magfield":
        model = {"sensorNames": order, "coilNames": coils}
        local = path / "magfield.mat" if path and (path / "magfield.mat").is_file() else None
        data = archived_signals(q, model, d.get("passive_coils", []), downloads, local)
        t = data["t"]
        # 归档记录的是毫秒区间中心。保留实际时间戳，其他来源插值到这些点。
        indices = window(t, q)
        y = data["Y"][indices].mean(axis=0)
        result = frame(
            q, t, t[indices], data["Ic"], coils, y, source, data["channels"], data.get("reused", False)
        )
        result["parameterVersion"] = data["version"]
        if local:
            result["snapshot"] = "本地快照"
        elif downloads is not None and q.get("refresh"):
            downloads[key] = True
        return result
    if source != "archive":
        raise ValueError("未知磁诊断来源")
    report(q.get("_progress"), "正在读取已标定的本地归档")
    try:
        data = archive(int(q["shot"]), read("local"))
    except FileNotFoundError:
        raise ValueError("本地没有该炮，请选择数据库通道、原始电压计算或 magfield.mat") from None
    model = read("proxy24")
    t = data["t"]
    if times is None:
        times = t[window(t, q)]
    if times[0] < t[0] - 1e-8 or times[-1] > t[-1] + 1e-8:
        raise ValueError("所选时间窗超出本地归档范围")
    current = data["Ic"][:, [model["coilNames"].index(n) for n in coils]]
    columns = [model["sensorNames"].index(n) for n in order]
    y = np.array([np.interp(times, t, data["Y"][:, j]).mean() for j in columns])
    return frame(q, t, times, current, coils, y, source, order)


def field_comparison(d, q, downloads=None):
    """共用一组时间点。只返回主来源的 CS/PF 波形，其他来源保留诊断与标定信息。
    示例 params.sources = ["raw","database","magfield"]。旧请求只传 source 也可运行。
    """
    titles = {
        "magfield": "magfield.mat",
        "database": "数据库通道",
        "raw": "原始电压计算",
        "archive": "本地归档",
    }
    selected = q.get("sources", [q["source"]])
    if not isinstance(selected, list) or not selected:
        raise ValueError("请至少选择一个实测来源")
    selected = ["raw" if name == "mds" else name for name in selected]
    if not set(selected) <= set(titles):
        raise ValueError("无法识别的实测来源")
    # 主来源的优先级固定，避免勾选顺序改变时间基准或用于正演的电流。
    sources = [name for name in titles if name in selected]
    primary = None
    measures = {}
    errors = {}
    callback = q.get("_progress")
    for i, source in enumerate(sources, 1):
        prefix = f"{i}/{len(sources)} · {titles[source]}"
        report(callback, f"{prefix} · 读取 #{q['shot']}")

        def source_progress(event, prefix=prefix):
            callback({**event, "message": prefix + " · " + event["message"]})

        params = {**q, "source": source, "_progress": source_progress if callback else None}
        try:
            times = primary["sampleTimes_s"] if primary else None
            item = field_frame(d, params, downloads, times)
        except Exception as exc:  # noqa: BLE001  各版本 MDSplus 的连接异常没有统一基类
            # 某份文件缺失或数据库离线时仍展示其余实测值。失败项随结果导出，绝不补零。
            errors[source] = str(exc) or type(exc).__name__
            continue
        if primary is None:
            primary = item
        measures[source] = {
            k: v for k, v in item.items() if k not in ("coilNames", "coilTime_s", "coilTraces_A")
        }
    if primary is None:
        raise ValueError("。".join(titles[name] + " · " + why for name, why in errors.items()))
    report(callback, "正在计算线圈磁场与诊断响应")
    return primary, measures, errors


def wall_mesh(d, m, length):
    """将标定时的涡流单元投影到当前剖分。按中线弧长交叠比例分配 A，使每一列之和为 1。"""
    cells = bands(d["vessel"], length)
    dl = np.array(
        [np.linalg.norm((b + c - a - e) / 2) for a, b, c, e in (cell["polygon"] for cell in cells)]
    )
    old = np.asarray(m["dl_m"])
    if len(dl) == len(old) and np.allclose([v["center"] for v in cells], m["centers_m"]):
        return cells, old, None
    if not np.isclose(dl.sum(), old.sum()):
        raise ValueError("代理与当前真空室的中线周长不一致")
    x = np.r_[0, dl.cumsum()][:, None]
    y = np.r_[0, old.cumsum()]
    overlap = np.minimum(x[1:], y[1:]) - np.maximum(x[:-1], y[:-1])
    return cells, dl, np.maximum(overlap, 0) / old


def strip(cell, amps=1):
    """沿涡流单元中线均分为 24 根环流细丝，电流总和为 amps。"""
    a, b, c, e = cell["polygon"]
    f = (np.arange(24)[:, None] + 0.5) / 24
    points = ((a + e) * (1 - f) + (b + c) * f) / 2
    return np.column_stack([points, np.full(24, amps / 24), np.full(24, 0.001)])


def replay(k, model, t, Ic, phi=None):
    """用 Rust 逐拍递推，输出各段环向电流 A、直达响应、壁响应。首时刻在通电前。"""
    gain = np.asarray(model["fromCoil"])
    drive = Ic
    if phi is not None:
        drive = np.column_stack([Ic, phi])
        gain = np.column_stack([gain, model["fromFlux"]])
    x = k.replay(t, drive, model["tau_s"], gain, model["dt_s"])
    return (
        x @ np.asarray(model["toWall"]).T,
        Ic @ np.asarray(model["direct"]).T,
        x @ np.asarray(model["toSensor"]).T,
    )


def load_signals(d, k, q, inverse=False, downloads=None):
    """模型与数据只按通道名称对应。单时刻反演仍需从通电前积分至所选时刻。"""
    from .greens import complete_proxy

    source, _shot = q["source"], int(q.get("shot", 0))
    order = int(q["order"])
    model = q.get("proxy") or read(f"proxy{order}")
    if (
        model["geometry"] != fingerprint(d)
        or model["sensorNames"] != names(d)
        or model["coilNames"] != [c["name"] for c in d["coils"]]
    ):
        raise ValueError("代理的几何或通道顺序与装置不一致，请配套更新代理或恢复原装置")
    if inverse and source == "magfield":
        data = archived_signals(q, model, d.get("passive_coils", []), downloads)
    elif inverse and source in ("database", "mds"):
        mapping = read("channels") if source == "database" else sensor_mapping(q.get("calibration", {}))
        data = inverse_signals(q, model, mapping, downloads)
    elif source in ("archive", "mds"):
        requested = names(d) if inverse or q.get("full") else [q["sensor"]]
        data = acquire(q, model, requested)
    elif source == "waveform":
        wave = q["waveform"]
        ic = np.column_stack([wave["currents_A"][c] for c in model["coilNames"]])
        data = {"t": np.array(wave["time_s"]), "Ic": ic}
        for key in ["Y", "phi", "ip", "net", "voltage"]:
            if key in wave:
                data[key] = np.array(wave[key], float)
    else:
        raise ValueError("未知时序来源")
    t = data["t"]
    if not inverse and "start_s" in q:
        a, b = max(t[0], q["start_s"]), min(t[-1], q["end_s"])
        if a >= b:
            raise ValueError(f"起止时间应递增且与数据范围 {t[0]:.3f} 至 {t[-1]:.3f} s 有交集")
        q["time_s"] = np.clip(q["time_s"], a, b)
    if not t[0] - 1e-8 <= q["time_s"] <= t[-1] + 1e-8:
        raise ValueError(f"时刻超出数据范围 [{t[0]:.3f}, {t[-1]:.3f}] s")
    i = int(np.argmin(abs(t - q["time_s"])))
    if inverse and i < 1:
        raise ValueError("缺少通电前时序")
    stop = i + 1 if inverse else len(t)
    # “扣除壁响应”只控制是否从观测减去壁信号。等离子体磁链是另一种可选的驱动输入。
    # 反演中没有选择扣壁，就没有必要读取 EFIT 历史。
    phi = None
    if q.get("plasma_drive") and (not inverse or q.get("compensate", True)):
        if "phi" in data:
            phi = data["phi"][:stop]
            data["fluxNote"] = (
                "使用本地归档的 EFIT 壁磁链。"
                if source == "archive"
                else "使用输入波形提供的等离子体壁磁链。"
            )
        elif inverse and source in ("database", "mds", "magfield"):
            from .wall_flux import history

            phi = history(q, model, data, stop)
        else:
            raise ValueError(
                "此来源没有等离子体壁磁链。请用仅线圈驱动，或传入逐时刻、逐涡流单元的 waveform.phi（Wb）。"
            )
        if phi.shape != (stop, len(model["centers_m"])) or not np.isfinite(phi).all():
            raise ValueError("磁链应按时间 × 代理模型的原始涡流单元排列，单位 Wb，且各点均有效")
    data["drive"] = "coil+plasma" if phi is not None else "coil"
    report(q.get("_progress"), "正在从通电前递推壁电流")
    model = complete_proxy(d, model)
    wall, direct, signal = replay(k, model, t[:stop], data["Ic"][:stop], phi)
    # 状态递推保持标定模型不变，改变剖分后重算电流到测点的几何投影。
    cells, dl, transfer = wall_mesh(d, model, q.get("segment_m", q.get("wall_length_m", 0.1)))
    if transfer is not None:
        wall = wall @ transfer.T
    n, factor = q.get("probe_n", 5), q.get("factor", 1)
    if "segment_m" in q and (n != 5 or factor != 1):
        gain = np.column_stack([response(d, k, filament(c, factor), n) for c in d["coils"]])
        direct = data["Ic"][:stop] @ gain.T
    if transfer is not None or ("segment_m" in q and n != 5):
        gain = np.column_stack([response(d, k, strip(cell), n) for cell in cells])
        signal = wall @ gain.T
    data.update(cells=cells, dl=dl, remapped=transfer is not None)
    return data, model, i, wall, direct, signal


def shot_response(d, k, q):
    """测量扣除壁贡献后保留线圈直达项。净电流评分剔除饱和段，递推始终连续。"""
    data, m, i, wall, direct, signal = load_signals(d, k, q)
    t = data["t"]
    y = data.get("Y", np.full_like(signal, np.nan))
    j = m["sensorNames"].index(q["sensor"])
    if data.get("source") == "mds" and not np.any(np.isfinite(y[:, j])):
        raise ValueError("未读取到所选磁诊断通道")
    cfg = read("local")
    rule = cfg["shots"].get(str(q.get("shot")), {}) if q["source"] != "waveform" else {}
    a, b = q.get("window_s", rule.get("window_s", [t[0], t[-1]]))
    # 从通电前完整递推，再按显示区间截取，避免把左端电流误设为零。
    visible = (t >= q.get("start_s", t[0]) - 1e-9) & (t <= q.get("end_s", t[-1]) + 1e-9)
    fs = q.get("sample_Hz")
    step = 1 if not fs else round(1 / (np.median(np.diff(t)) * fs))
    if fs is not None and (fs <= 0 or step < 1 or not np.isclose(step * fs * np.median(np.diff(t)), 1)):
        raise ValueError("采样率须能整除原始采样率，归档数据为 1000 Hz")
    indices = np.flatnonzero(visible)[::step]
    if len(indices) < 2:
        raise ValueError("时间范围内至少应包含两个采样点")
    i = indices[np.argmin(abs(t[indices] - q["time_s"]))]
    net = wall.sum(axis=1)
    obs = data.get("net", np.full_like(t, np.nan))
    ok = (
        visible
        & (t >= a)
        & (t <= b)
        & np.isfinite(obs)
        & (abs(data.get("voltage", np.full_like(t, np.nan))) < cfg["voltage_limit"])
    )
    ok &= ~data.get("limited", np.zeros(t.size, bool))
    excluded = q.get("exclude_s", rule.get("exclude_s", []))
    for u, v in excluded:
        ok &= (t < u) | (t > v)
    err = np.sqrt(np.mean((net[ok] - obs[ok]) ** 2)) if ok.any() else None
    result = {
        "time_s": t,
        "selected_s": t[i],
        "sensor": q["sensor"],
        "measured": y[:, j],
        "wall": signal[:, j],
        "clean": y[:, j] - signal[:, j],
        "direct": direct[:, j],
        "net_A": net,
        "measuredNet_A": obs,
        "valid": ok,
        "window_s": [a, b],
        "exclude_s": excluded,
        "rmse_A": err,
        "source": data.get("source", "waveform"),
        "cells": data["cells"],
        "remapped": data["remapped"],
        "centers": [v["center"] for v in data["cells"]],
        "Kphi_A_m": wall[i] / data["dl"],
        "ip_A": data.get("ip", np.full_like(t, np.nan)),
        "coilTraces_A": data["Ic"],
        "coilNames": m["coilNames"],
        "Iwall_A": wall[i],
        "currents_A": dict(zip(m["coilNames"], data["Ic"][i])),
        "names": m["sensorNames"],
        "wallAtTime": signal[i],
        "directAtTime": direct[i],
        "measuredAtTime": y[i],
        "netAtTime_A": net[i],
        "samples": int(ok.sum()),
        "order": m["n"],
        "drive": data["drive"],
        "archivedEFIT": bool(data["used"][i]) if "used" in data else None,
    }
    # 只有确认无等离子体的炮才能用直达项作基准。与净电流使用相同有效时段。
    if q.get("vacuum", rule.get("plasma") is False):
        valid = ok & np.isfinite(y[:, j])
        if valid.any():
            residual = y[valid, j] - direct[valid, j]
            result["vacuumRMSE"] = [
                np.sqrt(np.mean(residual**2)),
                np.sqrt(np.mean((residual - signal[valid, j]) ** 2)),
            ]
    if q.get("full"):
        result.update(
            allWall_A=wall,
            allCompensation=signal,
            allClean=y - signal,
            allDirect=direct,
            coilTraces_A=data["Ic"],
        )
    for key in (
        "time_s",
        "measured",
        "wall",
        "clean",
        "direct",
        "net_A",
        "measuredNet_A",
        "valid",
        "ip_A",
        "coilTraces_A",
        "allWall_A",
        "allCompensation",
        "allClean",
        "allDirect",
    ):
        if key in result:
            result[key] = result[key][indices]
    return result
