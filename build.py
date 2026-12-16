"""运行 python build.py，从 src/lib.rs 编译工作台所需的 engine/gs.wasm。"""

from pathlib import Path
import hashlib
import os
import shutil
import subprocess
import tarfile
import urllib.request

root = Path(__file__).resolve().parent
os.chdir(root)
target = Path("target")
target.mkdir(exist_ok=True)
arch = "wasm32-unknown-unknown"
compiler = shutil.which("rustc") or str(
    Path.home() / ".rustup/toolchains/stable-x86_64-pc-windows-msvc/bin/rustc.exe"
)
command = [
    compiler,
    "--edition=2021",
    "--crate-type=cdylib",
    "--target",
    arch,
    "-Copt-level=3",
    "-Cstrip=symbols",
    "-Cpanic=abort",
    "-Coverflow-checks=yes",
    "src/lib.rs",
    "-o",
    "target/gs.wasm",
]
sysroot = Path(
    subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip()
)
if not (sysroot / "lib/rustlib" / arch / "lib").exists():
    version = subprocess.check_output([compiler, "--version"], text=True).split()[1]
    if version != "1.89.0":
        raise SystemExit("请先为当前 Rust 安装 wasm32-unknown-unknown 标准库。")
    name = "rust-std-1.89.0-" + arch
    archive = target / "rust-std.tar.xz"
    if not archive.exists():
        urllib.request.urlretrieve(
            "https://static.rust-lang.org/dist/2025-08-07/" + name + ".tar.xz", archive
        )
    expected = "bb3ca56dbf2d9db92b1861e17044914dd3afcc37b6a106220de7b93ca8d15c0f"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise SystemExit("标准库散列值不一致，请检查 target/rust-std.tar.xz。")
    local = target / name / ("rust-std-" + arch)
    if not local.is_dir():
        with tarfile.open(archive) as files:
            files.extractall(target, filter="data")
    command.extend(["--sysroot", str(local)])
subprocess.run(command, check=True)
shutil.copyfile(target / "gs.wasm", "engine/gs.wasm")
