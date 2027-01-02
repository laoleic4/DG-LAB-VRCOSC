# DG-LAB-VRCOSC 本地 C 版

Windows x64 单文件程序，版本 `v0.5.2+local.c2b34b49.wsc`。基于 `c2b34b49` 和本地修改构建。窗口标题包含 `WS C / DG-LAB SDK`。独立目录中的程序使用本目录下的配置。与 A、B 版对比时，请先退出其他版本，避免端口和快捷键冲突。程序内安装线上更新可能覆盖本地版本。

## 使用方式

1. 打开同目录的 `DG-LAB-VRCOSC.exe`，在「网络配置」的「连接方式」选择 WebSocket V3 或 WebSocket V4。旧配置的 WebSocket 默认对应 V3。蓝牙直连 V3、V2 仍可单独选择。
2. 选择电脑与手机所在局域网的网卡，启动服务，然后用对应版本的 DG-LAB App 扫码。更换协议前先断开，再启动并扫描新二维码。
3. 以 App 回报的强度和上限确认连接。首次验证建议在无人体负载条件下检查双通道归零、断线和重新扫码。急停锁定需要在程序内手动解除。

## 范围和限制

- 使用 [官方 Python SDK 0.1.2](https://github.com/dungeonlab-open/dglab-kit-python) 的手动传输接口。中继运行在本程序内，不需要单独启动 Bun 或安装 Python。两种扫码模式共用设置的监听端口，每次运行一种。
- V3 兼容扫码路径自动配对和显式绑定。V4 根据 [官方协议](https://github.com/dungeonlab-open/dglab-kit/blob/main/README_CN.md) 的设备快照和增量更新读取状态。此版同一时间只接受一个 App。V4 适配一台郊狼 3.0（COYOTE_030）。若有多台，请在 App 中仅连接目标设备。锁定后不会自动切换到其他设备，原设备断开后请重新扫码。
- V4 的非零强度按回报计算差值。普通清理和下一次非零调整会等待前一次的执行结果和强度回报。若回报缺失或目标未确认，不会重复叠加强度。请检查 App 限制和设备状态，必要时重新扫码。急停直接按通道清除任务并发送归零。发出指令不代表硬件已执行。
- 已用本机模拟 App 进行 V3、V4 联调，未测试真实手机、硬件和 VRChat。

## 本地构建

使用 Python 3.14.8 x64、PyInstaller 6.22.3、PySide6 6.12.1 和 websockets 17.4。源码包保留了本次版本文件。解压源码后可在该目录运行以下 PowerShell 命令。

```powershell
python -m pip install -r requirements.txt pytest pyinstaller==6.22.3 tzdata
python -m pytest -q
python scripts/build.py --clean
python scripts/smoke_test_build.py dist/DG-LAB-VRCOSC.exe
```
