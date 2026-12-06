# 蓝牙直连功能移植说明

本文件夹下的 `DG-LAB-VRCOSC` 是从 [ccvrc/DG-LAB-VRCOSC](https://github.com/ccvrc/DG-LAB-VRCOSC)
复制的工作副本，并移植了 [MofuNadenade/DG-LAB-VRCOSC](https://github.com/MofuNadenade/DG-LAB-VRCOSC)
的 **DG-LAB V3 蓝牙直连** 能力：不经过手机 App / WebSocket，直接用蓝牙连接郊狼脉冲主机。

## 1. 新增的连接方式

「网络配置」页顶部新增 **连接方式** 下拉框：

| 选项 | 说明 |
| --- | --- |
| WebSocket（App 扫码） | 原有行为，完全保持不变 |
| 蓝牙直连（V3 主机） | 显示蓝牙面板，扫描并直连脉冲主机 |

选择结果保存在 `settings.yml` 的 `connection_mode` 字段，重启后保持。

## 2. 文件清单

### 新增

| 文件 | 作用 |
| --- | --- |
| `src/dglab_bluetooth/models.py` | 协议数据模型：`Channel`、`PulseOperation`、`BluetoothUUIDs`、`ProtocolConstants`、`StrengthParsingMethod` 等 |
| `src/dglab_bluetooth/protocol.py` | 纯协议层：B0（20 字节）/ BF（7 字节）构造与解析、B1 回应解析、参数校验与钳制 |
| `src/dglab_bluetooth/channel_state.py` | AB 双通道帧缓冲与进度（`buffer_index` 预发送 / `logical_index` 进度） |
| `src/dglab_bluetooth/controller.py` | 连接管理 + 100ms B0 发送循环 + 序列号/B1 握手的强度变更 + 电量轮询 |
| `src/dglab_bluetooth/client.py` | **pydglab_ws 兼容层**：`set_strength` / `add_pulses` / `clear_pulses` / 强度回调 |
| `src/dglab_bluetooth/__init__.py` | 对外导出 |
| `src/gui/bluetooth_panel.py` | 扫描 / 连接 / 断开 / 电量显示面板 |
| `tests/test_dglab_bluetooth_port.py` | 协议编解码、通道推进、客户端接口的单元测试 |
| `tests/test_dglab_bluetooth_controller_sim.py` | 用假 bleak 后端跑通「扫描 → 连接 → BF → B0 波形 → B1 强度 → 断开」全链路 |
| `tests/test_dglab_bluetooth_gui_smoke.py` | 用桩件替换 PySide6 等依赖，验证 GUI 层可导入、接口完整 |
| `tests/run_local_tests.py` | 无 pytest 环境下的极简 runner |

### 修改

| 文件 | 改动 |
| --- | --- |
| `src/gui/network_config_tab.py` | 新增连接方式下拉框、蓝牙面板、`run_bluetooth_mode()`；把 OSC 启动 + 控制器初始化抽成 `_attach_controller()` 供两种模式复用 |
| `src/config.py` | `DEFAULT_SETTINGS` 增加 `connection_mode`、`bluetooth_*` 参数 |
| `src/locales/{zh,en,ja}.yml` | 新增 `network_tab.connection_mode` / `mode_websocket` / `mode_bluetooth` 与整组 `bluetooth.*` 文案 |
| `requirements.txt` | 增加 `bleak` |
| `DG-LAB-VRCOSC.spec` | `hiddenimports` 补 bleak 后端（PyInstaller 无法静态发现动态导入） |

## 3. 关键设计

### 3.1 用 pydglab_ws 的形状复用现有控制器

`DGLabController` 只依赖 client 的少数几个方法，所以蓝牙侧没有改控制器，而是把
`BluetoothController` 包装成 `BluetoothDGClient`：

```python
await client.set_strength(Channel.A, StrengthOperationType.SET_TO, 30)
await client.add_pulses(Channel.A, *pulses)   # 内部转换为循环播放帧序列
await client.clear_pulses(Channel.B)
```

强度上报也复用 `StrengthData` 形状（`a` / `b` / `a_limit` / `b_limit`），
因此 `update_channel_strength_labels()`、滑动条范围、ChatBox 状态都不用改。

### 3.2 强度变更必须走序列号握手

V3 协议规定：序列号不为 0 的 B0 指令要等到设备回 B1（同序列号）后才可再次修改强度。
移植时保留了原工程的「累积增量 + 序列号 + 1 秒超时」状态机，并在发送前就更新本地强度，
避免下一次 `set_strength` 拿到过期值。

### 3.3 BF 软上限每次连接都要重写

BF 指令（强度上限、频率平衡、强度平衡）写入后不保存，重连必须重发。
`BluetoothDGClient.connect()` 在连上后立刻调用 `set_device_params()`。

### 3.4 相对移植时修正的三个问题

| 问题 | 现象 | 处理 |
| --- | --- | --- |
| 每条 B0 推进两次缓冲区 | A/B 通道各推进一次，波形跳过一帧（实测 0,2,1） | 改为 `_next_frame_pair()` 一次推进、双通道共用 |
| 每次 `add_pulses` 都重置进度 | ccvrc 控制器每 3 秒重发波形，导致另一通道被反复打断 | 只有在整个处理器没有任何数据时才回到起点 |
| 断线后发送循环卡死 | 原实现 `clear()` 后等待已置位的事件，永远等不到 | 改为带 1 秒超时的 `wait_for`，并在清理时 `clear()` |

## 4. 测试

无需安装 PySide6 / bleak 也能跑纯逻辑部分：

```bash
python tests/run_local_tests.py                       # 极简 runner（无 pytest 时用）
pytest tests/test_dglab_bluetooth_port.py -q           # 有 pytest 时
```

| 测试文件 | 需要 | 覆盖内容 |
| --- | --- | --- |
| `tests/test_dglab_bluetooth_port.py` | 无 | B0/BF/B1 编解码（含官方文档 HEX 样例）、丢弃哨兵帧拒绝、通道 ONCE/LOOP 推进、重发保留进度、客户端默认值与回调 |
| `tests/test_dglab_bluetooth_controller_sim.py` | 无（注入假 bleak） | 扫描过滤、连接、BF 下发、空闲静默帧、波形按序推进、序列号+解读方式位、B1 回填、断开复位、断线后发送循环不卡死 |
| `tests/test_dglab_bluetooth_gui_smoke.py` | 无（桩件 Qt） | 模块可导入、接口完整 |
| `tests/test_dglab_bluetooth_widgets.py` | PySide6 | 真实控件下的模式切换与可见性、设置持久化、上限写入、连接/断开/重连的控制器生命周期、回调取当前控制器 |
| `tests/run_local_tests.py` | 无 | 无 pytest 环境下的极简 runner |

`test_dglab_bluetooth_controller_sim.py` 里注入了假 bleak 后端，
覆盖：扫描过滤（只保留 `47L121000` / `47L120100`）、连接、BF 下发、
空闲静默帧、波形按序推进、强度变更的序列号与解读方式位、B1 回填、断开复位、断线后循环不卡死。

### 与上游 ccvrc 的测试对照

本副本上 `pytest tests` 的结果是 **137 passed / 8 failed / 5 errors**。
同样的 8 failed + 5 errors 在未改动的 `ccvrc-DG-LAB-VRCOSC` 上完全一致
（`test_oscquery_service.py`、`test_vrchat_oscquery_inspector.py`，
与本机 zeroconf 版本相关），因此不是本次移植引入的。
新增的 37 个蓝牙测试全部通过。

## 5. 使用步骤

1. `pip install -r requirements.txt`（含 `bleak`）
2. 启动程序 →「网络配置」→ 连接方式选 **蓝牙直连（V3 主机）**
3. 主机开机并开启蓝牙 → 点「扫描设备」→ 选中设备 → 点「连接设备」
4. 连接成功后点左侧绿色的「连接」按钮，OSC 服务与控制器随之启动
5. 「控制器设置」里调强度、选波形即可；设备断开后可重新连接，无需重启程序
6. 需要限制最大强度时，在蓝牙面板里设置 A/B 上限并点「写入上限」（对应 BF 指令）

## 6. 已知限制

- 需要 Windows 10 及以上（Windows 上 bleak 走 WinRT 后端），Linux 需 BlueZ ≥ 5.43
- 只支持 V3 协议主机，V2 不支持（原 MofuNadenade 版本同样如此）
- 蓝牙模式下不生成二维码，也不支持「异地模式」（远程地址相关的控件会隐藏）

<!-- ci-probe: verify push triggers automated build -->
