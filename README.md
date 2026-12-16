# dischargeSim

EXL-50U 放电设计与磁平衡工作台的核心源码。Rust 实现数值计算核，Python 组织装置输入、物理模型和任务，浏览器负责交互。用于离线仿真和分析。

仓库提供源码、装置与诊断参数、涡流代理模型、电源参数及 JSON 算例。编译后可直接启动工作台，离线算例无需数据库。格林函数矩阵在本机计算，实测波形、个人连接配置、编译产物和依赖库不随仓库发布。

## 编译与基础算例

使用 Python 3.12 或更新版本、Rust 工具链和对应的 WebAssembly 标准库。在仓库根目录执行以下命令。

```powershell
python -m pip install -r requirements.txt
rustup target add wasm32-unknown-unknown
python build.py
python lab.py run examples/ip.json -o target/ip.json
python lab.py run examples/field.json -o target/field.json
python lab.py run examples/waveform.json -o target/waveform.json
```

`build.py` 将 `src/lib.rs` 编译成 `engine/gs.wasm`。Rust 源码变动后需重新编译。`examples/ip.json` 用平滑升降段和集总电路计算 Ip、环电压与伏秒。该示例的目标电流为 1.5 MA，升流、平顶、降流分别为 300、100、500 ms。它只验证时序计算，不含位形和电源校核。

## 启动工作台

在仓库根目录运行 `python lab.py serve --port 8768 --open`，打开 [本地工作台](http://127.0.0.1:8768/)。也可通过 `POST /api/v1/run` 提交与命令行相同的 JSON 请求。以下文件已经随仓库提供。

| 文件 | 用途 |
| --- | --- |
| `config/machine.json`、`config/case.json` | 线圈、真空室、诊断几何、工况和目标边界 |
| `config/divertor.json` | 偏滤器位形控制点 |
| `config/diagnostics.json`、`config/result_channels.json`、`config/calibration_shots.json` | 诊断参数、结果通道映射与标定炮信息 |
| `config/channels.json`、`config/local.example.json` | 原始通道、量纲、采样窗口与本地配置模板 |
| `config/proxy24.json`、`config/proxy64.json`、`config/proxy100.json` | 涡流代理的时间常数、模态基与标定参数 |
| `config/defaults.json`、`config/ecrh.json` | 默认剖分、求解参数和 EC 启动参考位形 |
| `data/power/exl50u.json`、`data/power/rzip.json` | 电源回路参数和反馈控制参数 |
| `examples/*.json` | 电磁响应、零场、平衡、Ip 波形、电源与反演的请求示例 |

## 格林函数与涡流补偿

在电磁响应面板选择所需组合，可在 `data/greens/` 下生成 HDF5 格林矩阵。更换几何或剖分后应重新计算。生成文件已加入 Git 忽略列表。

涡流代理的 JSON 省去了 `direct`、`toSensor` 和 `fromCoil` 三组响应。首次计算时，程序根据原始标定剖分在内存中恢复它们，三种阶数共用几何响应。同一装置的完整旧模型仍可使用。`examples/waveform.json` 给出一组自定义线圈波形，`examples/ip-ec.json` 给出分阶段放电设计。

## 接入实验数据

如需访问实验数据，请先复制模板，在本机填写 MDSplus 路径、服务器地址、归档和 EFIT 根目录。个人的 `config/local.json` 已被 Git 忽略。未配置时使用离线模板。

```powershell
Copy-Item -LiteralPath config/local.example.json -Destination config/local.json
```

- 指定实验炮号的算例仍需要相应的本地数据或 MDSplus 客户端。由 EFIT 得到的壁磁链缓存在 `data/wall_flux/`。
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
