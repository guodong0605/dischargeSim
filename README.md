# dischargeSim

EXL-50U 放电设计与磁平衡工作台的核心源码。Rust 实现数值计算核，Python 组织装置输入、物理模型和任务，浏览器负责交互。用于离线仿真和分析。

**本仓库只包含源码和最小运行参数。** 格林函数的计算方法保留在源码中。装置和标定数据、格林矩阵、涡流代理系数、电源参数、实测波形、编译产物与依赖库均由本地提供。基础 Ip 算例不需要装置文件，完整工作台需另配下方列出的文件。

## 编译与基础算例

使用 Python 3.12 或更新版本、Rust 工具链和对应的 WebAssembly 标准库。在仓库根目录执行以下命令。

```powershell
python -m pip install -r requirements.txt
rustup target add wasm32-unknown-unknown
python build.py
python lab.py run examples/ip.json -o target/ip.json
```

`build.py` 将 `src/lib.rs` 编译成 `engine/gs.wasm`。Rust 源码变动后需重新编译。`examples/ip.json` 用平滑升降段和集总电路计算 Ip、环电压与伏秒。该示例的目标电流为 1.5 MA，升流、平顶、降流分别为 300、100、500 ms。它只验证时序计算，不含位形和电源校核。

## 启动工作台

将已有的本机输入按下表放回相对路径。可从原工作台目录复制对应文件，保留当前仓库的 `config/defaults.json`。

| 本地位置 | 用途 |
| --- | --- |
| `config/machine.json`、`config/case.json` | 线圈、真空室、诊断几何、工况和目标边界 |
| `config/divertor.json` | 偏滤器位形控制点 |
| `config/diagnostics.json`、`config/result_channels.json`、`config/calibration_shots.json` | 诊断参数、结果通道映射与标定炮信息 |
| `data/power/exl50u.json`、`data/power/rzip.json` | 电源回路参数和反馈控制参数 |

```powershell
python lab.py serve --port 8768 --open
```

命令会列出缺少的启动文件。配置完整后，浏览器打开 [本地工作台](http://127.0.0.1:8768/)。也可通过 `POST /api/v1/run` 提交与命令行相同的 JSON 请求。

各模块按需补充本地输入。

- 在电磁响应面板选择需要的格林函数组合，生成的 HDF5 保存在 `data/greens/`。更换几何或剖分后应重新计算。
- 涡流、壁响应补偿和含涡流的放电设计需要 `config/proxy24.json`、`proxy64.json` 或 `proxy100.json`，具体取决于模态数。EC 启动还会用到 `config/ecrh.json`。`examples/ip-ec.json` 是分阶段波形的输入模板。
- 实验数据读取需另配 `config/local.json`、`config/channels.json`、本地归档或 MDSplus 客户端。由 EFIT 得到的壁磁链缓存在 `data/wall_flux/`。
- 平均电压模型使用本地电源参数。可选的 Simulink 模型接口位于 `verification/power_native/`。使用时需自行提供与接口版本匹配的生成代码、MATLAB 和 Visual Studio 环境。运行 `python verification/power_native/build.py --help` 查看参数。

## 代码入口

| 模块 | 入口 |
| --- | --- |
| CLI、HTTP 和计算分发 | [lab.py](lab.py)、[engine/tasks.py](engine/tasks.py) |
| 电磁场、格林函数和剖分 | [src/electromagnetic.rs](src/electromagnetic.rs)、[engine/greens.py](engine/greens.py)、[engine/geometry.py](engine/geometry.py) |
| 零场、固定和自由边界、磁拓扑 | [engine/equilibrium.py](engine/equilibrium.py)、[engine/topology.py](engine/topology.py)、[src/operator.rs](src/operator.rs) |
| 涡流与单时刻反演 | [engine/shots.py](engine/shots.py)、[src/wall.rs](src/wall.rs)、[engine/inverse.py](engine/inverse.py) |
| Ip 时序和位形演化 | [engine/discharge.py](engine/discharge.py)、[engine/evolution.py](engine/evolution.py) |
| 电源仿真、Ip 与磁轴 R 反馈 | [engine/power.py](engine/power.py)、[engine/power_loop.py](engine/power_loop.py)、[engine/rzip_controller.py](engine/rzip_controller.py) |
| Web 界面 | [studio/index.html](studio/index.html)、[studio/app.js](studio/app.js) |

反馈按仿真时钟推进，只用于离线研究。计算结果仍需用实验数据和电源模型独立验证。
