"""从留存的 C 源文件重建电源模型。需要指定 MATLAB 和 Visual Studio 的安装目录"""

import argparse
import hashlib
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "target/power-native"
MODEL = "mix_power_supply_pf_cs"
MODEL_SHA256 = "86a18e0eba91ad4b2efb55511bb42cebbcef5878cc02901daa9028f9dbf12c4c"
FLAGS = """
/nologo /c /GS /W3 /MT /utf-8 /DWIN32 /D_MT /D_CRT_SECURE_NO_WARNINGS
/DCLASSIC_INTERFACE=1 /DALLOCATIONFCN=0 /DMAT_FILE=1 /DONESTEPFCN=0 /DTERMFCN=1
/DMULTI_INSTANCE_CODE=0 /DINTEGER_CODE=0 /DMT=1 /DTID01EQ=0 /DMODEL=mix_power_supply_pf_cs
/DNUMST=2 /DNCSTATES=0 /DHAVESTDIO /DRT /DUSE_RTMODEL
"""


def build(source: Path, matlab: Path, vs: Path, step_only=False):
    """有原构建目录时直接复用 .obj，只有留存的 C 文件时在新目录重编译。"""
    # 下标和 From Workspace 列步长来自这一版模型。重新生成后应先复核信号映射。
    if hashlib.sha256((source / f"{MODEL}.c").read_bytes()).hexdigest() != MODEL_SHA256:
        raise ValueError("生成的模型版本已改变，请复核并更新电源接口信号映射")
    TARGET.mkdir(parents=True, exist_ok=True)
    physmod = matlab / "extern/physmod/win64"
    includes = [
        source,
        matlab / "extern/include",
        matlab / "simulink/include",
        matlab / "rtw/c/grt",
        matlab / "rtw/c/src",
        matlab / "rtw/c/src/ext_mode/common",
    ]
    includes.extend(sorted(physmod.glob("*/include")))
    compile_flags = FLAGS + "\n".join(f'/I"{path}"' for path in includes)
    step_flags = compile_flags + "\n/DSTEP_CONTROL /Fopower_step.obj"
    if (source / f"{MODEL}.obj").exists():
        objects = (source / f"{MODEL}.rsp").read_text(encoding="utf-8-sig").splitlines()
        link = [f'"{source / obj}"' for obj in objects if obj != "classic_main.obj"]
    else:
        units = sorted(source.glob("*.c")) + [
            matlab / f"rtw/c/src/{name}.c" for name in ("rt_sim", "rt_logging")
        ]
        compile_flags += "\n/MP4\n" + "\n".join(f'"{unit}"' for unit in units)
        link = [unit.stem + ".obj" for unit in units]
    for lib in ["ssc_sli", "ssc_core", "pm_st", "mc", "ex", "pm"]:
        link.append(f'"{physmod / lib / "lib" / (lib + "_vcx64.lib")}"')
    (TARGET / "compile.rsp").write_text(compile_flags, encoding="utf-8-sig")
    (TARGET / "step.rsp").write_text(step_flags, encoding="utf-8-sig")
    (TARGET / "link.rsp").write_text("\n".join(link), encoding="utf-8-sig")
    linker = "link /RELEASE /INCREMENTAL:NO /NOLOGO kernel32.lib ws2_32.lib mswsock.lib advapi32.lib"
    commands = [
        f'call "{vs / "VC/Auxiliary/Build/vcvars64.bat"}"',
        r"cl @compile.rsp ..\..\verification\power_native\power_native.c",
    ]
    # 单独更新分段接口时保留原程序及其整炮缓存。
    if not step_only:
        commands.append(f"{linker} /OUT:power_native.exe power_native.obj @link.rsp")
    commands += [
        r"cl @step.rsp ..\..\verification\power_native\power_native.c",
        f"{linker} /OUT:power_step.exe power_step.obj @link.rsp",
    ]
    (TARGET / "build.cmd").write_text(
        "@echo off\n" + " && ".join(commands), encoding="mbcs"
    )
    subprocess.run(["cmd.exe", "/d", "/c", "build.cmd"], cwd=TARGET, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source", nargs="?", type=Path, default=ROOT / "target/power-check/mix-codegen"
    )
    parser.add_argument(
        "--matlab",
        type=Path,
        default=os.getenv("MATLABROOT"),
        required=not os.getenv("MATLABROOT"),
    )
    parser.add_argument("--vs", type=Path, required=True)
    parser.add_argument("--step-only", action="store_true", help="只更新分段外环接口")
    args = parser.parse_args()
    build(args.source.resolve(), args.matlab, args.vs, args.step_only)
