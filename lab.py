"""启动 python lab.py serve [--open]。脚本调用 python lab.py run examples/ip.json。
只监听本机。外部程序可 POST /api/v1/run，诊断参数 Excel 只在内存中读写。
"""

import argparse
import json
import sys
import webbrowser
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from engine.data import ROOT, clean
from engine.tasks import run, setup

STATIC = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/chart.css": ("chart.css", "text/css"),
    "/physics.css": ("physics.css", "text/css"),
    "/profile-model.js": ("profile-model.js", "text/javascript"),
    "/profile-editor.js": ("profile-editor.js", "text/javascript"),
    "/physics.js": ("physics.js", "text/javascript"),
    "/workbook.css": ("workbook.css", "text/css"),
    "/shape.css": ("shape.css", "text/css"),
    "/shape.js": ("shape.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
    "/power.js": ("power.js", "text/javascript"),
    "/power-loop.js": ("power-loop.js", "text/javascript"),
    "/power.css": ("power.css", "text/css"),
    "/designer.js": ("designer.js", "text/javascript"),
    "/keyframes.js": ("keyframes.js", "text/javascript"),
    "/timeline.js": ("timeline.js", "text/javascript"),
    "/ip-guide.html": ("ip-guide.html", "text/html"),
    "/guide.css": ("guide.css", "text/css"),
    "/guide.js": ("guide.js", "text/javascript"),
    **{
        f"/{name}-guide.html": (f"{name}-guide.html", "text/html")
        for name in ("field", "null", "fixed", "free")
    },
    "/panels.js": ("panels.js", "text/javascript"),
    "/parameters.js": ("parameters.js", "text/javascript"),
    "/plot.js": ("plot.js", "text/javascript"),
    "/numbers.js": ("numbers.js", "text/javascript"),
}
for figure in (ROOT / "studio/guide-images").glob("*"):
    if figure.suffix in (".png", ".jpg"):
        name = "guide-images/" + figure.name
        STATIC["/" + name] = (
            name,
            "image/png" if figure.suffix == ".png" else "image/jpeg",
        )
# 只开放白名单中实际存在的示例、附图和讲义。
STATIC = {
    url: item for url, item in STATIC.items() if (ROOT / "studio" / item[0]).is_file()
}
for filename, mime in [
    ("examples/keyframes-xpt.json", "application/json"),
    ("verification/cs_reference/23837.pdf", "application/pdf"),
]:
    if (ROOT / filename).is_file():
        STATIC["/" + filename] = (str(ROOT / filename), mime)

prepare_data = Lock()  # 格林矩阵与壁磁链各自使用独立内存，可在查看其他面板时继续准备。
compute = Lock()
power_simulation = Lock()
# 仅在本地服务内复用本炮电压或结果波形。访问受 compute 保护，不写入磁盘。
downloads = {}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class Handler(BaseHTTPRequestHandler):
    def reply(self, payload, code=200, mime="application/json"):
        # XPT 示例从磁盘读出时已经是 JSON 字节，只有计算接口返回的对象需要序列化。
        if mime == "application/json" and not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(code)
        self.send_header(
            "Content-Type",
            mime
            if mime in (XLSX, "application/pdf") or mime.startswith("image/")
            else mime + "; charset=utf-8",
        )
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def local(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        return host in (f"127.0.0.1:{port}", f"localhost:{port}") and (
            not origin or origin == "http://" + host
        )

    def do_GET(self):
        if not self.local():
            return self.reply({"error": "仅限本机"}, 403)
        if self.path == "/api/v1/setup":
            options = setup()
            options["attachments"] = [
                url for url in STATIC if url.endswith(("-guide.html", ".pdf", ".json"))
            ]
            return self.reply(options)
        # 单帧反演链接可在首页携带 ?shot=…&ms=…，参数由前端读取。
        path = self.path.partition("?")[0]
        if path in STATIC:
            name, mime = STATIC[path]
            return self.reply((ROOT / "studio" / name).read_bytes(), mime=mime)
        self.reply({"error": "未知路径"}, 404)

    def do_POST(self):
        types = {
            "/api/v1/run": "application/json",
            "/api/v1/iterate": "application/json",
            "/api/v1/diagnostics/import": XLSX,
            "/api/v1/diagnostics/export": "application/json",
        }
        if not self.local() or self.headers.get_content_type() != types.get(self.path):
            return self.reply({"error": "仅接受本机请求，请检查接口和文件格式"}, 403)
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n < 64 * 1024**2:
                raise ValueError("请提交小于 64 MiB 的 JSON")
            body = self.rfile.read(n)
            if self.path == "/api/v1/diagnostics/import":
                from engine.diagnostic_workbook import import_workbook

                return self.reply(import_workbook(body))
            request = json.loads(body.decode("utf-8-sig"))
            if self.path == "/api/v1/diagnostics/export":
                from engine.diagnostic_workbook import export_workbook

                return self.reply(export_workbook(request["rows"]), mime=XLSX)
            if self.path == "/api/v1/iterate":
                return self.iterate(request)
            # 长时间的平衡迭代不应阻塞几何、零场和静态场预览。
            # 这三类任务各用独立 Wasm 内存，MDSplus 与共享的 GS 分解仍串行。
            quick = request.get("task") in ("mesh", "null") or (
                request.get("task") == "field"
                and not request.get("params", {}).get("compare")
                and not request.get("params", {}).get("sources")
            )
            lock = (
                prepare_data
                if request.get("task") in ("greens", "wall_flux")
                else compute
            )
            if request.get("task") == "power" and request.get("waveform"):
                lock = (
                    power_simulation
                    if request.get("params", {}).get("model") == "native"
                    else nullcontext()
                )
            with nullcontext() if quick else lock:
                response = run(request, downloads=downloads)
            self.reply(response)
        except Exception as exc:  # noqa: BLE001  HTTP 边界需把求解器和外部数据源的异常统一返回给当前请求
            self.reply({"error": str(exc) or type(exc).__name__}, 422)

    def iterate(self, request):
        """逐行发送真实迭代帧，最后一行为与 /run 一致的计算结果。"""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        def send(item):
            self.wfile.write(
                (json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n").encode()
            )
            self.wfile.flush()

        try:
            lock = (
                prepare_data
                if request.get("task") in ("greens", "wall_flux")
                else compute
            )
            # 已带设计波形时，独立的电源进程不会读写自由边界求解器的内存。
            if request.get("task") == "power" and request.get("waveform"):
                lock = power_simulation
            with lock:
                response = run(
                    request, lambda frame: send({"frame": clean(frame)}), downloads
                )
            send(response)
        except ConnectionError:
            return
        except Exception as exc:  # noqa: BLE001  HTTP 边界需把求解器和外部数据源的异常统一返回给当前请求
            send({"error": str(exc)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", choices=["serve", "run", "setup"], default="serve", nargs="?"
    )
    parser.add_argument("file", nargs="?", default="-")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("-o", "--output")
    args = parser.parse_args()
    if args.mode in ("serve", "setup"):
        # 检查发布包中的输入文件，避免首次访问时因下载不完整而白屏。
        inputs = [
            "config/machine.json",
            "config/case.json",
            "config/diagnostics.json",
            "config/result_channels.json",
            "config/calibration_shots.json",
            "config/divertor.json",
            "config/defaults.json",
            "data/power/exl50u.json",
            "data/power/rzip.json",
        ]
        missing = [name for name in inputs if not (ROOT / name).is_file()]
        if missing:
            parser.exit(
                1,
                "请从仓库恢复下列配置文件\n  "
                + "\n  ".join(missing)
                + "\n",
            )
    if args.mode == "serve":
        # 桌面入口可重复打开已运行的工作台，不重复占用端口。
        if args.open:
            from urllib.request import urlopen

            # 保留已运行的旧版服务，复用支持格林矩阵与壁磁链的工作台。
            ports = range(8765, 8770) if args.port == 8765 else [args.port]
            for port in ports:
                args.port = port
                url = f"http://127.0.0.1:{port}/"
                try:
                    with urlopen(url + "api/v1/setup", timeout=1) as response:
                        running = json.load(response)
                except (OSError, ValueError):
                    break
                if "greenGroups" in running and "preparedFlux" in running:
                    webbrowser.open(url)
                    return
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, flush=True)
        if args.open:
            webbrowser.open(url)
        server.serve_forever()
        return
    if args.mode == "run":
        data = (
            sys.stdin.buffer.read()
            if args.file == "-"
            else Path(args.file).read_bytes()
        )
        request = json.loads(data.decode("utf-8-sig"))
        response = run(request.get("request", request))
    else:
        response = setup()
    data = json.dumps(response, ensure_ascii=False, allow_nan=False)
    if args.output:
        Path(args.output).write_text(data, encoding="utf-8")
    else:
        sys.stdout.buffer.write((data + "\n").encode())


if __name__ == "__main__":
    main()
