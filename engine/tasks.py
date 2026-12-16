"""工作台、CLI 和 HTTP 共用入口。示例 run({'task':'free'})。所有覆盖项仅作用于本次请求。"""

import time

import numpy as np

from .core import Kernel
from .data import clean, fingerprint, read
from .equilibrium import fixed, free, nullfield
from .geometry import component_maps, electromagnetic, field_grid, names, subdivision
from .inverse import reconstruct
from .profiles import fit_betap, source_profiles
from .shots import field_comparison, shot_response


def waveform(q):
    """分段三次平滑 Ip，解析求 dIp/dt。常数 Lp、Rp 仅用于环电压与伏秒数的初估。"""
    rise, flat, fall = q["rise_s"], q["flat_s"], q["fall_s"]
    if min(rise, fall) <= 0 or flat < 0 or min(q["L_H"], q["R_ohm"]) < 0:
        raise ValueError("升降时间必须为正，平顶、Lp 与 Rp 不能为负")
    t = np.unique(np.r_[np.linspace(0, rise + flat + fall, 901), rise, rise + flat])
    x, y = np.clip(t / rise, 0, 1), np.clip((t - rise - flat) / fall, 0, 1)
    ip = q["target_A"] * (x * x * (3 - 2 * x) - y * y * (3 - 2 * y))
    slope = q["target_A"] * 6 * (x * (1 - x) / rise - y * (1 - y) / fall)
    v = q["L_H"] * slope + q["R_ohm"] * ip
    flux = np.r_[0, np.cumsum((v[1:] + v[:-1]) * 0.5 * np.diff(t))]
    return {
        "time_s": t,
        "Ip_A": ip,
        "slope_A_s": slope,
        "Vloop_V": v,
        "voltSeconds": flux,
        "peak_V": np.max(abs(v)),
    }


def setup():
    from .green_cache import latest_file
    from .greens import LABELS
    from .power import panel_info
    from .wall_flux import prepared

    machine = read("machine")
    diagnostics = read("diagnostics")
    results = read("result_channels")
    for row in diagnostics["rows"]:
        row.update(results["sensors"][row["id"]])
    diagnostics["channelSource"] = results["source"]
    return {
        "power": panel_info(),
        "diagnostics": diagnostics,
        "inverseSources": ["database", "magfield", "mds", "archive"],
        "fieldSources": ["raw", "database", "magfield", "archive"],
        "calibrationShots": read("calibration_shots"),
        "divertor": read("divertor"),
        "machine": machine,
        "greenGroups": LABELS,
        "latestGreen": latest_file(machine),
        "preparedFlux": prepared(machine),
        "case": read("case"),
        "defaults": read("defaults"),
    }


def validate(d, c, q, task):
    """检查输入维度与物理约定，避免单位错配、无界网格以及未支持的模型被静默采用。"""
    if [d["length_unit"], d["angle_unit"], d["current_unit"]] != ["m", "deg", "A"]:
        raise ValueError("仅接受 m、deg、A")
    for group in [[s["name"] for s in d["coils"]], names(d)]:
        if len(group) != len(set(group)):
            raise ValueError("装置存在重名通道")
    if task in ["field", "fixed", "free"] and set(c["currents_A"]) != {s["name"] for s in d["coils"]}:
        raise ValueError("工况电流名称必须与装置线圈逐一对应")
    if task in ["fixed", "free"]:
        p = c["plasma"]
        a = p["profile"]
        target = q.get("target_betap")
        if target is not None and (
            isinstance(target, bool)
            or not isinstance(target, (int, float))
            or not np.isfinite(target)
            or target < 0
        ):
            raise ValueError("目标 βp 应为非负有限数")
        if (
            p["Ip_A"] == 0
            or a["model"] != "power"
            or not 0 <= a["fp_ratio"] <= 1
            or min(p["R0_m"], p["kappa"], p["a_m"], a["beta_p"], a["beta_f"], a["alpha_p"], a["alpha_f"])
            <= 0
        ):
            raise ValueError("应给出非零 Ip，正的几何与剖面指数，权重在 0 到 1 之间")
    if task == "fixed" and (
        np.ndim(c["boundary"]) != 2 or np.shape(c["boundary"])[1] != 2 or len(c["boundary"]) < 3
    ):
        raise ValueError("目标边界应为 N×2 数组")
    if task == "null":
        limits = {s["name"]: s["max_A"] for s in d["coils"]}
        if (
            any(abs(v) > limits[name] for name, v in q["fixed_A"].items())
            or q["min_A"] < 0
            or q["max_A"] <= q["min_A"]
            or min(q["width_m"], q["height_m"]) <= 0
            or q["center"][0] <= q["width_m"] / 2
        ):
            raise ValueError("固定电流超限或零场区域不合理")
        if set(q["fixed_A"]) & {c for group in q.get("groups", []) for c in group}:
            raise ValueError("固定线圈不能同时作为拟合变量")
    if task in ["free", "fixed", "inverse", "field", "null"]:
        nr, nz = c["grid"]
        left, right, bottom, top = c["bounds"]
        if not (9 <= nr <= 161 and 9 <= nz <= 193 and 0 < left < right and bottom < top):
            raise ValueError("检查网格或边界。网格范围 9×9 至 161×193，R 必须大于 0")
    for key, limit in [("steps", 1000), ("probe_n", 15), ("factor", 5)]:
        if not isinstance(q.get(key, 1), int) or not 1 <= q.get(key, 1) <= limit:
            raise ValueError(f"{key} 需为 1 到 {limit} 的整数")
    if q.get("segment_m", 0.1) < 0.005:
        raise ValueError("涡流单元最大长度设置过小")
    if task == "inverse" and min(q["sigma_T"], q["sigma_Wb"], q["min_ip_A"], q["search_m"]) <= 0:
        raise ValueError("测量权重尺度、Ip 门限与搜轴半径必须为正")
    if task == "inverse" and q["robust_scale"] < 0:
        raise ValueError("稳健拟合尺度应为非负数，填 0 可关闭降权")
    if task in ["shot", "inverse"] and q["order"] not in (24, 64, 100) and "proxy" not in q:
        raise ValueError("未找到该阶数的模型")


def run(request, progress=None, downloads=None):
    start = time.perf_counter()
    task = request["task"]
    options = read("defaults")
    if task in ("power", "power_frame"):
        from .power import run_power

        result = run_power(request, options["power"], progress)
        return clean({"task": task, "seconds": time.perf_counter() - start, "result": result})
    if task in ("greens", "wall_flux"):
        machine = request.get("machine") or read("machine")
        params = request.get("params", {})
        if task == "greens":
            from .greens import generate

            result = generate(machine, request.get("mesh", {}), params.get("selected"), progress)
        else:
            from .wall_flux import prepare

            result = prepare(machine, params["shot"], progress)
        return clean({"task": task, "seconds": time.perf_counter() - start, "result": result})
    if task not in options:
        raise ValueError("未知任务，请查询 /api/v1/setup")
    q = {**options[task], **request.get("params", {})}
    if task == "ip" and q.get("staged"):
        q["timeline"] = {**options["ip"]["timeline"], **q["timeline"]}
        if "target_A" not in request.get("params", {}):
            q["target_A"] = 500000
        if "rise_s" not in request.get("params", {}):
            q["rise_s"] = 0.4
    if progress and task in ("ip", "free", "fixed", "field", "shot", "inverse"):
        q["_progress"] = progress
    if task == "shot" and q["source"] == "waveform":
        for key in ("start_s", "end_s", "sample_Hz"):
            if key not in request.get("params", {}):
                q.pop(key, None)
    if task == "ip" and not q.get("staged"):
        result = waveform(q)
    else:
        d = request.get("machine") or read("machine")
        c = request.get("case") or read("case")
        # 网页传入第一面板的剖分。未提供 mesh 的脚本仍可复算原来的 SE 网格。
        if task != "mesh" and "mesh" in request:
            shared = {**options["mesh"], **request["mesh"]}
            for key in ("probe_n", "factor", "segment_m"):
                q[key] = shared[key]
            grid = field_grid(d["vessel"], shared["nx"], shared["nz"])
            c = {**c, "grid": grid["grid"], "bounds": grid["bounds"]}
        if task == "null" and "radius_m" in q:
            q["width_m"] = q["height_m"] = 2 * q["radius_m"]
        validate(d, c, q, task)
        if task == "mesh":
            # 几何剖分有独立的矩形范围和格点数，不使用 GS 网格或电磁求解器。
            result = subdivision(d, q)
        else:
            k = Kernel()
            try:
                if task == "ip":
                    from .discharge import discharge

                    zero = {**options["null"], **q.get("null", {}), "factor": q.get("factor", 1)}
                    validate(d, c, zero, "null")
                    result = discharge(d, c, k, q, zero)
                elif task == "shot":
                    result = shot_response(d, k, q)
                else:
                    fn = {
                        "field": electromagnetic,
                        "null": nullfield,
                        "free": free,
                        "fixed": fixed,
                    }
                    frame, measures, errors = None, {}, {}
                    if task == "field" and (q.get("sources") or q.get("compare")):
                        frame, measures, errors = field_comparison(d, q, downloads)
                        if q.get("use_measured"):
                            c = {**c, "currents_A": frame["currents_A"]}
                    if task == "inverse":
                        result = reconstruct(d, c, k, q, downloads)
                    elif task in ("fixed", "free") and q.get("target_betap") is not None:
                        # 仅改变压力项权重。每次重算同一个固定或自由边界问题。
                        result = fit_betap(c, q, lambda trial: fn[task](d, trial, k, q))
                    else:
                        result = fn[task](d, c, k, q)
                        if task in ("fixed", "free"):
                            result["profiles"] = source_profiles(c, result)
                    if task == "field":
                        result["maps"] = component_maps(c, result["field"])
                        result.update(
                            experiment=frame,
                            experiments=measures,
                            sourceErrors=errors,
                            currents_A=c["currents_A"],
                        )
            finally:
                k.store.close()
            result.update(grid=c["grid"], bounds=c["bounds"])
        result["geometry"] = fingerprint(d)
        if "names" in result:
            result["signalUnits"] = ["T"] * len(d["probes"]) + ["Wb"] * len(d["loops"])
        currents = result.get("currents_A", c["currents_A"] if task in ["field", "free"] else {})
        result["overLimit"] = result.get("exceeded") or [
            s["name"] for s in d["coils"] if abs(currents.get(s["name"], 0)) > s["max_A"] + 1e-6
        ]
    return clean({"task": task, "seconds": time.perf_counter() - start, "result": result})
