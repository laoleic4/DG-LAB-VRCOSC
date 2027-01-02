# **DG-LAB-VRCOSC**

此份为本地 C 版，使用官方 Python SDK 和内置中继。WebSocket V3 和 V4 可在网络配置页切换。详见 [C 版使用说明](WS-C.md)。

这是与 **VRChat** 游戏联动的郊狼 (DG-LAB) 设备控制程序，通过 VRChat 游戏内的 Avatar 互动、OSC 参数与游戏事件来控制设备输出，支持 **中文 / English / 日本語** 三语界面。

- **连接方式**：
  - **WebSocket（DG-LAB APP 扫码）**：支持局域网扫码与异地模式（强制公网 IPv4 多源探测，多出口自动展开下拉选择），支持一键主动断开并切换模式。
  - **蓝牙直连（DG-LAB 3.0 主机）**：无需手机 App，PC 直接通过 BLE 连接郊狼 3.0 主机，支持电量显示、自动重连、启动自动连接、强度上限与频率/强度平衡调节（详见 [docs/bluetooth-port.md](docs/bluetooth-port.md)）。
  - **蓝牙直连（DG-LAB 2.0 主机 · 实验性）**：支持 `D-LAB ESTIM01` 协议与 V3→V2 波形转换，软件层强制截断通道强度上限。

- **安全机制**：
  - **急停**：窗口右上角常驻急停按钮、全局快捷键（默认 `Ctrl+Alt+F12`，游戏中也有效）以及 VRChat 参数 `/avatar/parameters/DGLAB/Panic`（置 `true` 触发），触发后立即将 A/B 强度归零并锁定输出，同时中止游戏联动与录制回放，直到在界面手动解除。
  - **空闲自动归零**：可在「控制器设置」中配置无操作超时自动归零（分钟）。
  - **状态回写（OSC）**：实时向 VRChat 回写 `/avatar/parameters/DGLAB/Connected`、`Emergency`、`StrengthA`、`StrengthB`、`Battery` 参数，方便模型制作指示灯或 HUD。

- **波形编辑与录制回放**：
  - **可视化波形编辑器（「波形编辑」页）**：支持浏览内置与自定义波形、按 100ms 步进编辑频率（`10–240`）与四段强度（`0–100`）、实时动画预览、导入导出 `.pulse` 文件与波形分享码，以及已连接时的 A/B 通道波形测试。
  - **录制与回放管理（「录制回放」页）**：托管本地 `recordings/` `.dgr` 文件库，支持录制自动保存、导入/导出/重命名/删除，以及播放、暂停/继续、停止、循环播放与急停联动。

- **VRChat Avatar 联动功能（OSC / SPS）**：
  - **面板控制模式**：通过 VRSuya 的 [SoundPad](https://booth.pm/zh-cn/items/5950846) 进行控制，映射按键到设备功能，并支持**远程控制**。
  - **交互控制模式**：通过 VRChat Contact / PhysBones 参数驱动输出，支持映射范围、死区与 4 种响应曲线；内置 **PCS 触碰**等预设模板一键导入、**实时 OSC 地址捕获**与 **OSC 调试浮层**。
  - **SPS / OGB 联动**：自动探测当前 Avatar 的 SPS 区域并按部位来源配置强度映射。
  - **ChatBox 显示**：可选通过 VRChat ChatBox 显示当前设备状态（支持精简模式）。

- **游戏联动（「游戏联动」统一标签页）**：
  - [**Terrors of Nowhere (ToN)**](https://terror.moe/)：通过 [ToNSaveManager](https://github.com/ChrisFeline/ToNSaveManager) WebSocket API（`ws://localhost:11398`）实时联动受击、死亡惩罚、局内回合/地图/怪物/道具/8 Pages 状态显示、回合结束/退回大厅/Maxwell 复活自动安全归零、高危特殊回合倍率（`x1.25`）及队友阵亡/被附身/8 Pages 收集脉冲开关。
  - **RUSHDOWN**：自动追踪最新 VRChat 日志中的 `[GiboKF]` 实时事件（不回放历史记录），支持受击累计与衰减、方向映射、治疗与格挡减伤、按伤害类型自动切波形、Boss 战/波次同步、抓取/破甲/手雷耳鸣/队友阵亡触发与可选 Avatar OSC 回写。

**补充说明：**

- 面板控制功能需要在 Booth 购买 [声音面板](https://booth.pm/zh-cn/items/5950846) 后将资源导入工程，再导入本项目提供的修改包（[DG-LAB_SoundPad_Mod_240930.unitypackage](https://github.com/ccvrc/DG-LAB-VRCOSC/releases/download/v0.4.8/DG-LAB_SoundPad_Mod_240930.unitypackage)），将修改包内提供的 prefab 安装到您的 avatar 中。此处的修改包发布已获取 [ VRサウンドパッド ] 原作者授权。
- 如果需要缩短对 ToN 游戏状态的响应时间，可以调整 ToNSaveManager 设置中的 **常规-设置更新速率**，将更新速率设置为 100ms（默认为 1000ms，根据实际情况调整）。


## 快速开始

视频使用教程: https://www.bilibili.com/video/BV1k81VYfETR

1. 下载 [最新正式 Release](https://github.com/laoleic4/DG-LAB-VRCOSC/releases/latest) 中的 `DG-LAB-VRCOSC.zip`，解压后运行。
2. 点击主界面的 `启动` 来生成二维码，然后使用 DG-LAB APP 连接 DG-LAB 3.0 主机，点击 APP 中的 `SOCKET控制` 然后扫描此处二维码连接设备。
3. 在 VRChat 中开启 OSC。网络配置默认启用「自动发现 VRChat（OSCQuery）」：程序自动分配接收端口并发现本机 VRChat 的发送目标，无需填写 OSC 端口或设置 `--osc` 启动参数。程序和 VRChat 的启动顺序不限。
4. 如果遇到问题，可以查看网络配置中的 OSC 状态和日志。网卡及 WebSocket 端口用于 DG-LAB APP 扫码连接，与 VRChat 的自动 OSC 端口独立。

> 注意：Avatar 交互/面板联动需要修改你使用的模型；ToN（需配合 ToNSaveManager）与 RUSHDOWN 游戏联动均不需要修改模型。

### 更新通道

程序直接使用 GitHub 官方 API 和下载地址，不需要配置更新服务器。在设置中选择更新通道，默认使用「正式 Release」：

- **正式 Release（默认）**：只检查最新正式发布版本，忽略预发布构建。
- **Actions 最新构建（可选）**：检查 `master` 分支通过测试并完成打包的最新自动构建，适合提前使用尚未发布的修改。失败的构建、PR 和其他分支不会进入这个通道。

检查到更新后，由用户确认下载并安装。选择不同通道后可以手动检查更新；切回正式 Release 时，可安装相同基础版本或更高版本的正式包，不会自动降级到更早版本。安装会替换程序文件并保留同目录的用户配置。源码运行时，更新按钮打开相应 GitHub 发布页面。

Actions 构建会同时保存在 [工作流 Artifacts](https://github.com/laoleic4/DG-LAB-VRCOSC/actions/workflows/build-python-app.yml) 和带有 `build-` 标签的 [GitHub 预发布页面](https://github.com/laoleic4/DG-LAB-VRCOSC/releases)。程序下载的是同一次构建的公开 Release 附件，因此无需登录 GitHub 或填写访问令牌。网络需要能够访问 GitHub；访问失败时会显示错误，不会切换到第三方镜像。

### OSC 自动发现

- 自动模式显示程序实际监听的 UDP/HTTP 端口和已发现的 VRChat OSC 目标。VRChat 重启或改变端口后，程序会重新发现；等待发现不代表 DG-LAB APP 已连接。
- 发现通过本机 mDNS/OSCQuery 完成，并在 mDNS 无结果时使用 VRChat 本地日志作为候选。仅连接当前电脑上的 VRChat。
- 若自动服务启动失败，界面会显示错误并允许重试。需要兼容旧的固定端口配置时，可取消自动发现，手动设置接收端口；此时 VRChat 的输出端口应与该端口一致，程序向 VRChat 的发送目标为 `127.0.0.1:9000`。
- 参考 [VRCFaceTracking 的 OSCQuery/mDNS 实现](https://github.com/benaclejames/VRCFaceTracking/blob/6432e6a8d85fa7ec5115fc725c6abcb6dbdd4f35/VRCFaceTracking.Core/Services/OscQueryService.cs)与 [VRChat 官方 OSCQuery 文档](https://github.com/vrchat-community/osc/wiki/OSCQuery)。接收订阅保留 `/avatar` 子树；发送端口读取 VRChat 的 `HOST_INFO.OSC_PORT`，缺省时按协议采用 HTTP 服务端口。

## 问题反馈

如果在使用过程中遇到问题，欢迎在 [Issues](https://github.com/laoleic4/DG-LAB-VRCOSC/issues) 中提出（本项目基于 [ccvrc/DG-LAB-VRCOSC](https://github.com/ccvrc/DG-LAB-VRCOSC) 持续开发）。

## 注意事项

 1. 本程序及开发者不对使用该本程序产生的**任何后果**负责，使用程序则视为同意本条款。
 2. 请遵循 DG-LAB APP 中的说明，以安全的方式使用设备，使用此程序前请根据个人情况设置合理的强度上限。
 3. 本程序大部分代码使用 LLM 生成，未经过充分的测试！使用时请注意风险！
 
## 界面说明

> 以下是 v0.1 版本程序的界面

程序界面：
![DG-LAB-VRCOSC-MainUI-CN.png](docs%2Fassets%2FDG-LAB-VRCOSC-MainUI-CN.png)

SoundPad 控制面板界面：
![DG-LAB-VRCOSC-SoundPad-CN.png](docs%2Fassets%2FDG-LAB-VRCOSC-SoundPad-CN.png)

VRChat 游戏内轮盘菜单：
![DG-LAB-VRCOSC-VRChatMenu-CN.png](docs%2Fassets%2FDG-LAB-VRCOSC-VRChatMenu-CN.png)

## About

这个程序一开始只是为了做下面图片中的事情（画的好棒），后来想更完善些就加上了 UI 和 ToN 游戏的支持。

<div style="display: flex; align-items: center;">
    <img src="docs/images/dg-lab-start.png" alt="dg-lab-start" style="height: 450px; margin-right: 10px;">
    <img src="docs/images/misaka-h.png" alt="misaka-h" style="height: 450px;">
</div>
Artworks by Wanlin

## 编译与构建

### 环境准备
```bash
# 1. 安装 Python 3.14 x64
# https://www.python.org/downloads/

# 2. 安装项目依赖
pip install -r requirements.txt pytest "pyinstaller>=6,<7"
```

### 本地回归测试

```bash
pip install pytest
python -m pytest -q
```

测试使用无窗口 Qt 控件和本机模拟的 HTTP/UDP 服务，覆盖参数编辑、日志线程、OSC 回调、自动发现、晚启动、端口变化、服务清理和更新通道。测试不广播 mDNS，不连接真实 VRChat 或 DG-LAB 设备；真实游戏发现、防火墙和设备效果仍需在实际环境验证。

### 构建步骤
```bash
# 3. 生成版本文件
./generate_version.ps1

# 4. 构建可执行文件
python scripts/build.py --clean

# 5. 验证打包程序可初始化（不开启 OSC 或设备连接）
python scripts/smoke_test_build.py dist/DG-LAB-VRCOSC.exe
```

版本生成脚本同时生成 `src/build-info.json`，记录版本、更新通道、提交和 Actions 运行编号。PyInstaller 会把它以及更新安装脚本内嵌到 EXE。自行构建时先运行版本生成脚本；生成的 JSON 不提交到 Git。构建脚本会隔离 Windows DLL 搜索路径，避免误打包其他工具的 ICU/OpenSSL 库。发布前还会在临时目录运行打包程序，确认界面初始化成功。

## 构建发布版本

### 创建发布标签

先将 `src/version.py` 设置为待发布版本并提交到 `master`。下例使用 `v0.4.10`；标签必须与源码版本一致。

```bash
# 1. 创建版本标签 (格式: vMAJOR.MINOR.PATCH)
git tag v0.4.10

# 2. 推送标签到远程仓库
git push origin v0.4.10
```

推送正式版本标签后，GitHub Actions 自动运行测试、构建 Windows EXE，并创建正式 Release，上传 `DG-LAB-VRCOSC.zip` 和 `build-info.json`。ZIP 根目录包含 EXE 和同一份构建信息，可直接解压运行。

每次推送 `master` 也会自动测试、打包并发布独立的预发布版本，标签格式为 `build-运行ID-重试次数`，版本号格式为 `v0.4.10.dev构建编号`。它们不会占用正式 Release 的 Latest 标记，也不会覆盖已有标签或包。其他分支、PR 和手动运行只上传 Artifact。发布使用工作流自身的 `GITHUB_TOKEN`，只有发布任务具有 `contents: write` 权限，不需要额外密钥或自建服务器。
