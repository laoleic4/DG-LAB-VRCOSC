"""
dglab_controller.py
"""
import asyncio
import math
import time

from PySide6.QtCore import QObject, Signal
from services.device_types import Channel, StrengthOperationType
from services.ws_session import WebSocketSession
from pulse_data import PULSE_DATA, PULSE_NAME, is_imported_pulse
from pulse_file.importer import split_for_send

import logging

from command_types import CommandType, ChannelCommand
from i18n import translate as _
from sps_processor import SPSProcessor

logger = logging.getLogger(__name__)

# 游戏内急停参数：avatar 上的 Bool 参数置为 true 时立即急停
PANIC_OSC_ADDRESS = "/avatar/parameters/DGLAB/Panic"

# OSC 状态回写参数前缀（用于驱动 VRChat Avatar 指示灯/HUD）
OSC_FEEDBACK_PREFIX = "/avatar/parameters/DGLAB"
LOW_BATTERY_THRESHOLD = 20

INTERACTION_CURVES = ("linear", "ease_in", "ease_out", "threshold")


def apply_interaction_curve(value: float, deadzone: float = 0.0, curve: str = "linear") -> tuple[float, bool]:
    """
    将归一化交互输入 [0, 1] 经过死区与映射曲线变换，返回 (shaped_value, in_deadzone)。
    - in_deadzone 为 True 时，对应通道输出强制为 0（无视 min 下限）。
    - curve 支持:
      * linear: 线性
      * ease_in: 缓升（平方，轻触很轻、深拉骤强）
      * ease_out: 灵敏（开方，轻触即有明显响应）
      * threshold: 阈值开关（超过死区即满值 1.0；若死区为 0，则 >= 0.5 触发）
    """
    v = max(0.0, min(1.0, float(value)))
    dz = max(0.0, min(0.95, float(deadzone)))

    if curve == "threshold":
        threshold = dz if dz > 0.0 else 0.5
        if v < threshold or v <= 0.0:
            return 0.0, True
        return 1.0, False

    if dz > 0.0:
        if v <= dz:
            return 0.0, True
        normalized = (v - dz) / (1.0 - dz)
    else:
        normalized = v

    if curve == "ease_in":
        return normalized * normalized, False
    if curve == "ease_out":
        return math.sqrt(normalized), False
    return normalized, False


class _SafeFormatDict(dict):
    """自定义 ChatBox 模板安全映射：遇到未知占位符时原样保留而不抛 KeyError。"""

    def __missing__(self, key):
        return "{" + str(key) + "}"


def _render_strength_bar(value: int, limit: int, width: int = 5) -> str:
    if limit <= 0:
        filled = 0
    else:
        ratio = max(0.0, min(1.0, float(value) / float(limit)))
        filled = round(ratio * width)
    return "█" * filled + "░" * (width - filled)


class ControllerSignals(QObject):
    """控制器状态变更信号，用于将后端状态安全投递到 UI 层（解耦 GUI 控件）"""

    fire_step_changed = Signal(int)
    pulse_mode_changed = Signal(object, int)        # (Channel, pulse_index)
    chatbox_status_changed = Signal(bool)
    interaction_mode_changed = Signal(object, bool)  # (Channel, enabled)
    selected_channel_changed = Signal(str)          # "A" 或 "B"
    emergency_changed = Signal(bool, str)           # (active, reason)


class DGLabController:
    def __init__(self, client, osc_client, ui_callback=None):
        """
        初始化 DGLabController 实例
        :param client: App 会话或蓝牙客户端
        :param osc_client: 用于发送 OSC 回复的客户端实例
        :param is_dynamic_bone_mode 强度控制模式，交互模式通过动骨和Contact控制输出强度，非动骨交互模式下仅可通过按键控制输出
        此处的默认参数会被 UI 界面的默认参数覆盖
        """
        self.client = client
        self.osc_client = osc_client
        self.main_window = ui_callback  # 保留参数兼容旧调用方，控制器不再直接操作 UI 控件
        self.signals = ControllerSignals()
        self._last_strength = None
        self._report_revision = 0
        self.output_epoch = 0  # 急停或关闭会话时，废弃尚未发送的波形
        self.app_status_online = False  # App 端在线情况
        # 功能控制参数
        self.pulse_mode_a = 0  # pulse mode for Channel A (双向 - 更新名称)
        self.pulse_mode_b = 0  # pulse mode for Channel B (双向 - 更新名称)
        self.current_select_channel = Channel.A  # 游戏内面板控制的通道选择, 默认为 A (双向)
        self.fire_mode_strength_step = 30    # 一键开火默认强度 (双向)
        self.adjust_strength_step = 5    # 按钮3和按钮4调节强度的步进值
        self.fire_mode_active = False  # 标记当前是否在进行开火操作
        self.fire_mode_lock = asyncio.Lock()  # 一键开火模式锁
        self.data_updated_event = asyncio.Event()  # 数据更新事件
        self._fire_channel = None
        self._fire_origin = 0
        self.enable_chatbox_status = 1  # ChatBox 发送状态 (双向，游戏内暂无直接开关变量)
        self.chatbox_compact_mode = False  # ChatBox 精简显示模式
        self.chatbox_only_on_change = False  # ChatBox 仅状态变化时发送
        self.chatbox_show_battery = False  # ChatBox 蓝牙电量常驻显示
        self.chatbox_progress_bar = False  # ChatBox 精简模式进度条样式
        self.chatbox_custom_template = ""  # ChatBox 自定义模板（留空使用内置格式）
        self._last_chatbox_text = None
        self.idle_timeout_minutes = 0  # 空闲自动归零时间（分钟，0 表示关闭）
        self.last_activity_time = time.time()
        self.battery_level = None  # 蓝牙主机电量（0-100），WebSocket 模式为 None
        self._last_osc_feedback = {}  # OSC 状态回写去重缓存
        # 急停锁定：为 True 时丢弃所有强度命令并停止波形下发，直到手动解除
        self.emergency_active = False
        self.previous_chatbox_status = 1
        # 定时任务
        self.send_status_task = asyncio.create_task(self.periodic_status_update())  # 启动ChatBox发送任务
        self.send_pulse_task = asyncio.create_task(self.periodic_send_pulse_data())  # 启动设定波形发送任务
        # 按键延迟触发计时
        self.chatbox_toggle_timer = None
        self.mode_toggle_timer = None
        # 回报速率设置为 1HZ，Updates every 0.1 to 1 seconds as needed based on parameter changes (1 to 10 updates per second), but you shouldn't rely on it for fast sync.
        self.pulse_update_lock = asyncio.Lock()  # 添加波形更新锁
        self.pulse_last_update_time = {}  # 记录每个通道最后波形更新时间
        self.sps_processor = SPSProcessor()
        self.last_sps_targets = {Channel.A: None, Channel.B: None}
        
        # 命令队列相关
        self.command_queue = asyncio.PriorityQueue()  # 优先级队列
        self.command_processing_task = asyncio.create_task(self.process_commands())
        self.command_sources = {}  # 记录各来源的最后命令时间
        self.source_cooldowns = {  # 各来源的冷却时间（秒）
            CommandType.GUI_COMMAND: 0,  # GUI无冷却
            CommandType.PANEL_COMMAND: 0.1,  # 面板命令冷却
            CommandType.INTERACTION_COMMAND: 0.05,  # 交互命令冷却
            CommandType.TON_COMMAND: 0.2,  # 游戏联动冷却
        }
        
        # 命令类型控制
        self.enable_gui_commands = True  # 默认启用GUI命令
        self.enable_panel_commands = True  # 默认启用面板命令
        self.enable_interaction_commands = True  # 默认启用交互命令 
        self.enable_ton_commands = True  # 默认启用游戏联动命令
        
        # 交互模式控制 - 替代原来的动骨模式标志
        self.enable_interaction_mode_a = True  # 通道A交互模式开关
        self.enable_interaction_mode_b = True  # 通道B交互模式开关
        
        # 通道状态模型
        self.channel_states = {
            Channel.A: {
                "current_strength": 0,
                "target_strength": 0,
                "mode": "interaction" if self.enable_interaction_mode_a else "panel",
                "pulse_mode": self.pulse_mode_a,
                "last_command_source": None,
                "last_command_time": 0,
            },
            Channel.B: {
                "current_strength": 0,
                "target_strength": 0,
                "mode": "interaction" if self.enable_interaction_mode_b else "panel",
                "pulse_mode": self.pulse_mode_b,
                "last_command_source": None, 
                "last_command_time": 0,
            }
        }

    @property
    def last_strength(self):
        return self._last_strength

    @last_strength.setter
    def last_strength(self, data):
        """WebSocket 与蓝牙共用回报处理，目标值仍由命令队列维护。"""
        self._last_strength = data
        self._report_revision += 1
        if data is not None:
            for channel, value in ((Channel.A, data.a), (Channel.B, data.b)):
                self.channel_states[channel]["current_strength"] = 0 if self.emergency_active else value

    def disconnect_app(self):
        """Invalidate pending work and release previous App state, preserving the panic latch."""
        self.app_status_online = False
        self.output_epoch += 1
        self._discard_pending_commands()
        self.command_sources.clear()
        self.last_strength = None
        self.data_updated_event.clear()
        self.invalidate_sps_target()
        self.pulse_last_update_time.clear()
        for task in (self.chatbox_toggle_timer, self.mode_toggle_timer):
            if task:
                task.cancel()
        for state in self.channel_states.values():
            state.update(current_strength=0, target_strength=0, last_command_source=None,
                         last_command_time=0)
        self._last_osc_feedback.clear()
        self.sync_osc_feedback()

    def _transport_ready(self):
        return not isinstance(self.client, WebSocketSession) or self.client.ready

    async def close(self):
        """Release this session's background work without sending device commands."""
        self.output_epoch += 1
        self.app_status_online = False
        self.signals.blockSignals(True)
        tasks = [
            task for task in (
                self.send_status_task, self.send_pulse_task, self.command_processing_task,
                self.chatbox_toggle_timer, self.mode_toggle_timer,
            ) if task is not None
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def periodic_status_update(self):
        """
        周期性通过 ChatBox 发送当前的配置状态
        TODO: ChatBox 消息发送的速率限制是多少？当前的设置还是可能会撞到限制..
        """
        while True:
            try:
                if self.enable_chatbox_status:
                    await self.send_strength_status()
                    self.previous_chatbox_status = True
                elif self.previous_chatbox_status: # clear chatbox
                    self.send_message_to_vrchat_chatbox("")
                    self._last_chatbox_text = None
                    self.previous_chatbox_status = False
                await self.check_idle_timeout()
            except Exception as e:
                logger.error(f"periodic_status_update 任务中发生错误: {e}")
                await asyncio.sleep(5)  # 延迟后重试
            await asyncio.sleep(3)  # 每 x 秒发送一次

    def pulse_allowed(self, epoch):
        return self._transport_ready() and not self.emergency_active and self.output_epoch == epoch

    async def send_pulse_chunks(self, channel, chunks, epoch, *, paced=True):
        """调用者持有波形锁。急停不等待此锁，旧任务在每次设备调用前检查。"""
        if not self.pulse_allowed(epoch):
            return False
        await self.client.clear_pulses(channel)
        for chunk in chunks:
            if not self.pulse_allowed(epoch):
                return False
            await self.client.add_pulses(channel, *chunk)
            if paced:
                await asyncio.sleep(0.05)
        if not self.pulse_allowed(epoch):
            return False
        self.pulse_last_update_time[channel] = asyncio.get_running_loop().time()
        return True

    async def _send_selected_pulse(self, channel, index, epoch):
        try:
            name = PULSE_NAME[index]
            data = PULSE_DATA[name]
            imported = is_imported_pulse(index)
            if imported:
                chunks = split_for_send(data)
            else:
                repeats = 3 if name in ("压缩", "节奏步伐") else 5
                chunks = (data * repeats,)
            await self.send_pulse_chunks(channel, chunks, epoch, paced=imported)
        except Exception:
            self.pulse_last_update_time.pop(channel, None)
            logger.exception("通道 %s 波形发送失败", channel.name)

    async def periodic_send_pulse_data(self):
        """周期刷新波形，急停前排队的任务在解除后也不得继续。"""
        while True:
            try:
                if self.last_strength and not self.emergency_active:
                    epoch = self.output_epoch
                    async with self.pulse_update_lock:
                        for channel in (Channel.A, Channel.B):
                            if not self.pulse_allowed(epoch):
                                break
                            last = self.pulse_last_update_time.get(channel)
                            if last is None or asyncio.get_running_loop().time() - last > 3:
                                index = self.pulse_mode_a if channel == Channel.A else self.pulse_mode_b
                                await self._send_selected_pulse(channel, index, epoch)
                            if channel == Channel.A:
                                await asyncio.sleep(0.1)
            except Exception:
                logger.exception("周期波形维护失败")
            await asyncio.sleep(3)

    async def handle_osc_message_pad(self, address, *args):
        """
        处理面板控制的 OSC 消息
        """
        try:
            if not args or len(args) == 0:
                return
            
            value = args[0]
            # 游戏内急停（只负责触发，解除需要在程序界面操作）
            if address == PANIC_OSC_ADDRESS:
                if value:
                    await self.emergency_stop("osc")
                return
            # 全局控制参数
            if address == "/avatar/parameters/SoundPad/Page":
                await self.set_channel(value)
            elif address == "/avatar/parameters/SoundPad/Volume":
                self.fire_mode_strength_step = int(value * 100)
                logger.info(f"更新一键开火强度为 {self.fire_mode_strength_step}")
                self.signals.fire_step_changed.emit(self.fire_mode_strength_step)
            elif address == "/avatar/parameters/SoundPad/PanelControl":
                # 旧版面板会广播该参数，控制开关由本机设置管理。
                logger.debug("忽略已停用的 PanelControl 参数: %s", value)
                return
            
            # 按键功能转换为命令
            if address == "/avatar/parameters/SoundPad/Button/1":
                await self.set_mode(value, self.current_select_channel)
            elif address == "/avatar/parameters/SoundPad/Button/2":
                if value:  # 只处理按下事件
                    await self.add_command(CommandType.PANEL_COMMAND,
                                         self.current_select_channel,
                                         StrengthOperationType.SET_TO,
                                         0,
                                         "panel_reset")
            elif address == "/avatar/parameters/SoundPad/Button/3":
                if value:  # 只处理按下事件
                    await self.add_command(CommandType.PANEL_COMMAND,
                                         self.current_select_channel,
                                         StrengthOperationType.DECREASE,
                                         self.adjust_strength_step,
                                         "panel_decrease")
            elif address == "/avatar/parameters/SoundPad/Button/4":
                if value:  # 只处理按下事件
                    await self.add_command(CommandType.PANEL_COMMAND,
                                         self.current_select_channel,
                                         StrengthOperationType.INCREASE,
                                         self.adjust_strength_step,
                                         "panel_increase")
            elif address == "/avatar/parameters/SoundPad/Button/5":
                await self.strength_fire_mode(value, self.current_select_channel, self.fire_mode_strength_step, self.last_strength)
            # ChatBox 开关控制
            elif address == "/avatar/parameters/SoundPad/Button/6":
                await self.toggle_chatbox(value)
            # 波形控制 - 可根据需要添加到命令队列
            elif address.startswith("/avatar/parameters/SoundPad/Button/"):
                suffix = address.split("/")[-1]
                if suffix.isdigit():
                    button_num = int(suffix)
                    if 7 <= button_num <= 22:  # 波形选择按钮
                        pulse_index = button_num - 7
                        if value:  # 按下事件
                            # 使用特定前缀标识波形命令
                            await self.set_pulse_data(value, self.current_select_channel, pulse_index)
        except Exception as e:
            logger.error(f"处理面板 OSC 消息出错: {e}", exc_info=True)

    async def handle_osc_message_pb(
        self, address, value, channels=None, mapping_ranges=None, deadzone=0.0, curve="linear"
    ):
        """
        处理交互控制的 OSC 消息（物理骨等）
        
        :param address: OSC 地址
        :param value: OSC 数据值 (0-1 之间的浮点数)
        :param channels: 要应用的通道列表 ["A", "B"]
        :param mapping_ranges: 映射范围字典 {'A': {'min': 0, 'max': 100}, 'B': {'min': 0, 'max': 100}}
        :param deadzone: 死区比例 (0.0 - 0.95)
        :param curve: 映射曲线 ('linear' / 'ease_in' / 'ease_out' / 'threshold')
        """
        try:
            if not channels:
                return
            if isinstance(value, bool):
                numeric_value = 1.0 if value else 0.0
            elif isinstance(value, (int, float)) and math.isfinite(value):
                numeric_value = max(0.0, min(1.0, float(value)))
            else:
                logger.debug(f"忽略非数值交互 OSC 参数: {address} -> {value!r}")
                return
            shaped, in_deadzone = apply_interaction_curve(numeric_value, deadzone=deadzone, curve=curve)
            
            # 如果没有提供映射范围，使用默认的 0-100%
            if mapping_ranges is None:
                mapping_ranges = {'A': {'min': 0, 'max': 100}, 'B': {'min': 0, 'max': 100}}
            
            # 修改交互数据处理逻辑
            for channel_name in channels:
                if channel_name == "A" and self.enable_interaction_mode_a:
                    # 只在 last_strength 存在时才发送交互命令
                    if self.last_strength:
                        if in_deadzone:
                            mapped_value = 0
                        else:
                            # 获取A通道的映射范围
                            a_min = mapping_ranges.get('A', {}).get('min', 0) / 100.0
                            a_max = mapping_ranges.get('A', {}).get('max', 100) / 100.0
                            if a_min > a_max:
                                a_min, a_max = a_max, a_min
                            mapped_percent = a_min + (a_max - a_min) * shaped
                            mapped_value = int(mapped_percent * self.last_strength.a_limit)
                        
                        await self.add_command(CommandType.INTERACTION_COMMAND,
                                             Channel.A,
                                             StrengthOperationType.SET_TO,
                                             mapped_value,
                                             f"interaction_{address}")
                elif channel_name == "B" and self.enable_interaction_mode_b:
                    # 只在 last_strength 存在时才发送交互命令
                    if self.last_strength:
                        if in_deadzone:
                            mapped_value = 0
                        else:
                            # 获取B通道的映射范围
                            b_min = mapping_ranges.get('B', {}).get('min', 0) / 100.0
                            b_max = mapping_ranges.get('B', {}).get('max', 100) / 100.0
                            if b_min > b_max:
                                b_min, b_max = b_max, b_min
                            mapped_percent = b_min + (b_max - b_min) * shaped
                            mapped_value = int(mapped_percent * self.last_strength.b_limit)
                        
                        await self.add_command(CommandType.INTERACTION_COMMAND,
                                             Channel.B,
                                             StrengthOperationType.SET_TO,
                                             mapped_value,
                                             f"interaction_{address}")
        except Exception as e:
            logger.error(f"处理交互 OSC 消息出错: {e}", exc_info=True)

    def set_sps_bindings(self, bindings):
        """更新 SPS 自动探测区域到 A/B 通道的绑定关系。"""
        self.sps_processor.set_bindings(bindings)

    def invalidate_sps_target(self, channel=None):
        """清理 SPS 去重目标，确保重新启用交互控制后会再次下发当前值。"""
        if channel is None:
            for target_channel in self.last_sps_targets:
                self.last_sps_targets[target_channel] = None
            return
        if channel in self.last_sps_targets:
            self.last_sps_targets[channel] = None

    async def handle_osc_message_sps(self, address, *args):
        """处理 OGB/SPS OSC 参数，并按绑定区域聚合到 A/B 通道。"""
        try:
            if not args:
                return
            if not self.sps_processor.update_value(address, args[0]):
                return
            if not self.last_strength:
                return

            levels = self.sps_processor.get_channel_levels()
            channel_specs = (
                (Channel.A, "A", self.last_strength.a_limit, self.enable_interaction_mode_a),
                (Channel.B, "B", self.last_strength.b_limit, self.enable_interaction_mode_b),
            )
            for channel, channel_name, limit, enabled in channel_specs:
                if not enabled:
                    self.invalidate_sps_target(channel)
                    continue
                target = int(levels[channel_name] * limit)
                if self.last_sps_targets.get(channel) == target:
                    continue
                self.last_sps_targets[channel] = target
                await self.add_command(
                    CommandType.INTERACTION_COMMAND,
                    channel,
                    StrengthOperationType.SET_TO,
                    target,
                    f"sps_{channel_name}",
                )
        except Exception as e:
            logger.error(f"处理 SPS OSC 消息出错: {e}", exc_info=True)

    async def set_pulse_data(self, value, channel, pulse_index):
        """
        立即切换为当前指定波形，清空原有波形
        直接对设备发送波形数据，确保立即生效
        
        :param value: 触发值，用于按钮事件判断，None表示来自UI的调用
        :param channel: 要设置波形的通道
        :param pulse_index: 波形索引
        """
        if value is not None and not value:  # 仅处理按下事件，忽略释放事件，但允许None值(来自UI)
            return
        
        # 更新内部状态并通过信号通知 UI
        if channel == Channel.A:
            old_mode = self.pulse_mode_a
            self.pulse_mode_a = pulse_index
            self.channel_states[Channel.A]["pulse_mode"] = pulse_index
        else:
            old_mode = self.pulse_mode_b
            self.pulse_mode_b = pulse_index
            self.channel_states[Channel.B]["pulse_mode"] = pulse_index
        self.signals.pulse_mode_changed.emit(channel, pulse_index)
        
        # 如果模式未变，不进行波形更新
        if value is not None and old_mode == pulse_index:  # 仅对外部触发的检查模式变化
            logger.debug(f"波形模式未变化，跳过更新: {channel} {PULSE_NAME[pulse_index]}")
            return

        # 急停期间只记录选择，不向设备下发波形（解除后由维护任务补发）
        if self.emergency_active:
            logger.info(f"急停中，暂不下发波形 {channel} {PULSE_NAME[pulse_index]}")
            return
        
        epoch = self.output_epoch
        async with self.pulse_update_lock:
            await self._send_selected_pulse(channel, pulse_index, epoch)

    async def chatbox_toggle_timer_handle(self):
        """1秒计时器 计时结束后切换 Chatbox 状态"""
        await asyncio.sleep(1)

        self.enable_chatbox_status = not self.enable_chatbox_status
        mode_name = "开启" if self.enable_chatbox_status else "关闭"
        logger.info("ChatBox显示状态切换为:" + mode_name)
        # 若关闭 ChatBox, 则立即发送一次空字符串
        if not self.enable_chatbox_status:
            self.send_message_to_vrchat_chatbox("")
        self.chatbox_toggle_timer = None
        self.signals.chatbox_status_changed.emit(bool(self.enable_chatbox_status))

    async def toggle_chatbox(self, value):
        """
        开关 ChatBox 内容发送
        """
        if value == 1: # 按下按键
            if self.chatbox_toggle_timer is not None:
                self.chatbox_toggle_timer.cancel()
            self.chatbox_toggle_timer = asyncio.create_task(self.chatbox_toggle_timer_handle())
        elif value == 0: #松开按键
            if self.chatbox_toggle_timer:
                self.chatbox_toggle_timer.cancel()
                self.chatbox_toggle_timer = None

    async def set_mode_timer_handle(self, channel):
        """长按按键 1 秒后切换 面板/交互 模式控制"""
        await asyncio.sleep(1)

        if channel == Channel.A:
            self.enable_interaction_mode_a = not self.enable_interaction_mode_a
            self.invalidate_sps_target(Channel.A)
            self.channel_states[Channel.A]["mode"] = "interaction" if self.enable_interaction_mode_a else "panel"
            mode_name = "可交互模式" if self.enable_interaction_mode_a else "面板设置模式"
            logger.info("通道 A 切换为" + mode_name)
            self.signals.interaction_mode_changed.emit(Channel.A, self.enable_interaction_mode_a)
        elif channel == Channel.B:
            self.enable_interaction_mode_b = not self.enable_interaction_mode_b
            self.invalidate_sps_target(Channel.B)
            self.channel_states[Channel.B]["mode"] = "interaction" if self.enable_interaction_mode_b else "panel"
            mode_name = "可交互模式" if self.enable_interaction_mode_b else "面板设置模式"
            logger.info("通道 B 切换为" + mode_name)
            self.signals.interaction_mode_changed.emit(Channel.B, self.enable_interaction_mode_b)

        # 更新总体交互命令启用状态
        self.enable_interaction_commands = self.enable_interaction_mode_a or self.enable_interaction_mode_b

    async def set_mode(self, value, channel):
        """切换通道面板控制/交互模式：按住 1 秒触发，提前松开则取消

        注意：这里必须同时处理按下与松开事件，松开时要取消计时器，
        否则短按也会在 1 秒后触发切换。
        """
        if value == 1: # 按下按键
            if self.mode_toggle_timer is not None:
                self.mode_toggle_timer.cancel()
            self.mode_toggle_timer = asyncio.create_task(self.set_mode_timer_handle(channel))
        elif value == 0: #松开按键
            if self.mode_toggle_timer:
                self.mode_toggle_timer.cancel()
                self.mode_toggle_timer = None


    async def strength_fire_mode(self, value, channel, strength, last_strength_mod=None):
        """通过命令队列处理一键开火命令"""
        async with self.fire_mode_lock:
            if self.emergency_active:
                return
            if value:
                if self.fire_mode_active or not self.enable_panel_commands:
                    return
                data = self.last_strength or last_strength_mod
                if data is None:
                    return
                limit = data.a_limit if channel == Channel.A else data.b_limit
                origin = self.channel_states[channel]["current_strength"]
                accepted = await self.add_command(
                    CommandType.PANEL_COMMAND, channel, StrengthOperationType.SET_TO,
                    max(0, min(origin + strength, limit)), "panel_fire_start")
                if accepted:
                    self._fire_channel = channel
                    self._fire_origin = origin
                    self.fire_mode_active = True
            elif self.fire_mode_active:
                # 松开必须匹配首次按下的通道，且不能把设备已调低的强度拉高。
                channel = self._fire_channel
                restore = min(self._fire_origin, self.channel_states[channel]["current_strength"])
                await self.add_command(
                    CommandType.PANEL_COMMAND, channel, StrengthOperationType.SET_TO,
                    restore, "panel_fire_end")
                self.fire_mode_active = False
                self._fire_channel = None

    async def set_strength_step(self, value):
        """
          开火模式步进值设定
        """
        if value > 0.0:
            self.fire_mode_strength_step = math.ceil(self.map_value(value, 0, 100))  # 向上取整
            logger.info(f"current strength step: {self.fire_mode_strength_step}")
            self.signals.fire_step_changed.emit(self.fire_mode_strength_step)

    async def set_channel(self, value):
        """
        value: INT
        选定当前调节对应的通道, 目前 Page 1-2 为 Channel A， Page 3 为 Channel B
        """
        if value >= 0:
            self.current_select_channel = Channel.A if value <= 1 else Channel.B
            logger.info(f"set activate channel to: {self.current_select_channel}")
            channel_name = "A" if self.current_select_channel == Channel.A else "B"
            self.signals.selected_channel_changed.emit(channel_name)

    def map_value(self, value, min_value, max_value):
        """
        将 Contact/Physbones 值映射到强度范围
        """
        return min_value + value * (max_value - min_value)

    def send_message_to_vrchat_chatbox(self, message: str):
        '''
        /chatbox/input s b n Input text into the chatbox.
        '''
        self.osc_client.send_message("/chatbox/input", [message, True, False])

    async def send_value_to_vrchat(self, path: str, value):
        '''
        /chatbox/input s b n Input text into the chatbox.
        '''
        self.osc_client.send_message(path, value)

    def format_chatbox_message(self) -> str:
        """生成当前应发送到 VRChat ChatBox 的状态文本"""
        if self.emergency_active:
            return str(_("chatbox.emergency"))
        if not self.last_strength:
            return str(_("chatbox.disconnected"))

        wave_a = PULSE_NAME[self.pulse_mode_a] if 0 <= self.pulse_mode_a < len(PULSE_NAME) else ""
        wave_b = PULSE_NAME[self.pulse_mode_b] if 0 <= self.pulse_mode_b < len(PULSE_NAME) else ""
        mode_name_a = str(_("chatbox.mode_interaction") if self.enable_interaction_mode_a else _("chatbox.mode_panel"))
        mode_name_b = str(_("chatbox.mode_interaction") if self.enable_interaction_mode_b else _("chatbox.mode_panel"))
        is_low_bat = self.battery_level is not None and 0 < self.battery_level <= LOW_BATTERY_THRESHOLD
        show_bat = self.battery_level is not None and (self.chatbox_show_battery or is_low_bat)
        bat_str = f"{self.battery_level}%" if self.battery_level is not None else "--"

        template = (self.chatbox_custom_template or "").strip()
        if template:
            values = _SafeFormatDict(
                a=self.last_strength.a,
                a_limit=self.last_strength.a_limit,
                b=self.last_strength.b,
                b_limit=self.last_strength.b_limit,
                wave_a=wave_a,
                wave_b=wave_b,
                mode_a=mode_name_a,
                mode_b=mode_name_b,
                battery=bat_str,
                fire_step=self.fire_mode_strength_step,
                adjust_step=self.adjust_strength_step,
                bar_a=_render_strength_bar(self.last_strength.a, self.last_strength.a_limit),
                bar_b=_render_strength_bar(self.last_strength.b, self.last_strength.b_limit),
            )
            try:
                return template.format_map(values)
            except Exception:
                return template

        if self.chatbox_compact_mode:
            bat_suffix = f" [BAT {self.battery_level}%]" if show_bat else ""
            if self.chatbox_progress_bar:
                bar_a = _render_strength_bar(self.last_strength.a, self.last_strength.a_limit)
                bar_b = _render_strength_bar(self.last_strength.b, self.last_strength.b_limit)
                return (
                    f"A: {bar_a} {self.last_strength.a}/{self.last_strength.a_limit} [{wave_a}] | "
                    f"B: {bar_b} {self.last_strength.b}/{self.last_strength.b_limit} [{wave_b}]{bat_suffix}"
                )
            return (
                f"A: {self.last_strength.a}/{self.last_strength.a_limit} [{wave_a}] | "
                f"B: {self.last_strength.b}/{self.last_strength.b_limit} [{wave_b}]{bat_suffix}"
            )

        channel_strength = (
            f"[A]: {self.last_strength.a} B: {self.last_strength.b}"
            if self.current_select_channel == Channel.A
            else f"A: {self.last_strength.a} [B]: {self.last_strength.b}"
        )
        if show_bat:
            bat_line = f"Battery: {self.battery_level}% (LOW)\n" if is_low_bat else f"Battery: {self.battery_level}%\n"
        else:
            bat_line = ""
        return (
            f"Limit A: {self.last_strength.a_limit} B: {self.last_strength.b_limit}\n"
            f"Mode A: {mode_name_a} B: {mode_name_b} \n"
            f"Pattern A: {wave_a} B: {wave_b} \n"
            f"Fire: +{self.fire_mode_strength_step} Adjust Step: {self.adjust_strength_step}\n"
            f"Intensity: {channel_strength} \n"
            f"{bat_line}"
        )

    async def send_strength_status(self):
        """
        通过 ChatBox 发送当前强度数值
        """
        message = self.format_chatbox_message()
        if self.chatbox_only_on_change and message == self._last_chatbox_text:
            return
        self._last_chatbox_text = message
        self.send_message_to_vrchat_chatbox(message)

    def sync_osc_feedback(self, battery_level=None):
        """将当前设备状态回写为 VRChat Avatar OSC 参数（仅在值变化时发送）"""
        if battery_level is not None:
            self.battery_level = battery_level
        if self.osc_client is None:
            return

        payload = {
            f"{OSC_FEEDBACK_PREFIX}/Connected": bool(self.app_status_online),
            f"{OSC_FEEDBACK_PREFIX}/Emergency": bool(self.emergency_active),
        }
        if self.last_strength is not None:
            a_lim = self.last_strength.a_limit
            b_lim = self.last_strength.b_limit
            payload[f"{OSC_FEEDBACK_PREFIX}/StrengthA"] = round(
                max(0.0, min(1.0, self.last_strength.a / a_lim)) if a_lim > 0 else 0.0, 4
            )
            payload[f"{OSC_FEEDBACK_PREFIX}/StrengthB"] = round(
                max(0.0, min(1.0, self.last_strength.b / b_lim)) if b_lim > 0 else 0.0, 4
            )
        if self.battery_level is not None and self.battery_level > 0:
            payload[f"{OSC_FEEDBACK_PREFIX}/Battery"] = round(
                max(0.0, min(1.0, self.battery_level / 100.0)), 4
            )

        for address, value in payload.items():
            if self._last_osc_feedback.get(address) == value:
                continue
            try:
                self.osc_client.send_message(address, value)
                self._last_osc_feedback[address] = value
            except Exception as e:
                logger.debug(f"OSC 状态回写失败 {address}: {e}")

    async def check_idle_timeout(self):
        """空闲自动归零：超过设定分钟数无任何操作且当前存在输出时，将 A/B 强度归零"""
        if self.idle_timeout_minutes <= 0 or self.emergency_active or not self.app_status_online:
            return
        if time.time() - self.last_activity_time < self.idle_timeout_minutes * 60:
            return
        has_output = any(
            self.channel_states[ch]["current_strength"] > 0 for ch in (Channel.A, Channel.B)
        )
        if not has_output and self.last_strength is not None:
            has_output = self.last_strength.a > 0 or self.last_strength.b > 0
        if not has_output:
            return
        logger.warning(f"已连续 {self.idle_timeout_minutes} 分钟无操作，请求 A/B 通道归零")
        self._discard_pending_commands()
        self.invalidate_sps_target()
        self.last_activity_time = time.time()
        for channel in (Channel.A, Channel.B):
            await self.add_command(
                CommandType.IDLE_ZERO, channel, StrengthOperationType.SET_TO, 0, "idle_auto_zero"
            )

    async def add_command(self, command_type, channel, operation, value, source_id=None):
        """添加命令到队列，带冷却检查

        :return: 命令是否已入队（急停中或处于冷却期时返回 False）
        """
        if not self._transport_ready():
            return False
        if self.emergency_active:
            logger.debug(f"急停中，已忽略命令: {command_type.name}, 来源: {source_id}")
            return False
        now = time.time()
        cooldown_clock = time.perf_counter()
        source_key = f"{command_type.name}_{source_id or 'default'}"
        
        # 检查冷却时间（归零 SET_TO 0 豁免冷却，确保松手/归零立即生效不被吞掉）
        is_zero_set = operation == StrengthOperationType.SET_TO and value == 0
        if command_type in (CommandType.IDLE_ZERO, CommandType.GAME_RELEASE) and not is_zero_set:
            return False
        is_fire_release = command_type == CommandType.PANEL_COMMAND and source_id == "panel_fire_end"
        if not is_zero_set and not is_fire_release and source_key in self.command_sources:
            last_time = self.command_sources[source_key]
            cooldown = self.source_cooldowns[command_type]
            if cooldown_clock - last_time < cooldown:
                logger.debug(f"命令在冷却期内，已忽略: {command_type.name}, 来源: {source_id}")
                return False  # 在冷却期内，忽略命令
        
        # 记录时间并加入队列
        self.command_sources[source_key] = cooldown_clock
        if command_type not in (CommandType.IDLE_ZERO, CommandType.GAME_RELEASE):
            self.last_activity_time = now
        await self.command_queue.put(ChannelCommand(command_type, channel, operation, value, source_id, now))
        logger.debug(f"已添加命令: {command_type.name}, 通道: {channel}, 操作: {operation}, 值: {value}")
        return True

    def _discard_pending_commands(self):
        self.fire_mode_active = False
        self._fire_channel = None
        while True:
            try:
                self.command_queue.get_nowait()
                self.command_queue.task_done()
            except asyncio.QueueEmpty:
                return

    async def emergency_stop(self, reason="manual"):
        """
        急停：立即把 A/B 通道强度归零并清空波形队列。

        直接调用设备接口、绕过命令队列；执行后进入锁定状态，所有命令都会被丢弃，
        波形维护任务也会暂停，直到调用 release_emergency()。
        :return: 设备指令是否全部发送成功
        """
        self.emergency_active = True
        if isinstance(self.client, WebSocketSession):
            self.client.cancel_pending_writes()
        self.output_epoch += 1
        self._discard_pending_commands()
        logger.warning(f"触发急停（来源: {reason}），A/B 通道强度归零并清空波形")
        self.signals.emergency_changed.emit(True, str(reason))

        now = time.time()
        for channel in (Channel.A, Channel.B):
            state = self.channel_states[channel]
            state["current_strength"] = 0
            state["target_strength"] = 0
            state["last_command_source"] = f"emergency_{reason}"
            state["last_command_time"] = now
        self.invalidate_sps_target()

        if not self._transport_ready():
            self.sync_osc_feedback()
            return False

        success = True
        for channel in (Channel.A, Channel.B):
            # V4 clear cancels all tasks on the channel, including a pending reset.
            clear_first = (isinstance(self.client, WebSocketSession) and
                           getattr(self.client.backend, "version", None) == 4)
            if clear_first:
                try:
                    await self.client.clear_pulses(channel, emergency=True)
                except Exception as e:
                    success = False
                    logger.error(f"急停：通道 {channel.name} 清空任务失败: {e}")
            try:
                await self.client.set_strength(channel, StrengthOperationType.SET_TO, 0)
            except Exception as e:
                success = False
                logger.error(f"急停：通道 {channel.name} 强度归零失败: {e}")
            if clear_first:
                continue
            try:
                await self.client.clear_pulses(channel)
            except Exception as e:
                success = False
                logger.error(f"急停：通道 {channel.name} 清空波形失败: {e}")
        self.sync_osc_feedback()
        return success

    def release_emergency(self):
        """解除急停锁定。强度保持为 0，波形会在下一次维护周期重新下发。"""
        if not self.emergency_active:
            return
        self.emergency_active = False
        self.pulse_last_update_time = {}
        self.invalidate_sps_target()
        self.sync_osc_feedback()
        self.signals.emergency_changed.emit(False, "release")
        logger.warning("已解除急停，强度保持为 0")

    def _is_command_enabled(self, command) -> bool:
        if not self._transport_ready() or self.emergency_active:
            return False
        if command.command_type in (CommandType.IDLE_ZERO, CommandType.GAME_RELEASE):
            if command.operation != StrengthOperationType.SET_TO or command.value != 0:
                return False
            state = self.channel_states[command.channel]
            return (command.command_type == CommandType.IDLE_ZERO or
                    (state["last_command_source"] == command.source_id and
                     state["last_command_time"] <= command.timestamp))
        if command.command_type == CommandType.GUI_COMMAND:
            return bool(self.enable_gui_commands)
        if command.command_type == CommandType.PANEL_COMMAND:
            if command.source_id == "panel_fire_end" and command.operation == StrengthOperationType.SET_TO:
                return True
            return bool(self.enable_panel_commands)
        if command.command_type == CommandType.INTERACTION_COMMAND:
            return bool(self.enable_interaction_commands)
        if command.command_type == CommandType.TON_COMMAND:
            return bool(self.enable_ton_commands)
        return False

    def _coalesce_set_to_command(self, command):
        """合并队列中同一通道积压的 SET_TO 命令，仅保留最新一条，避免高频更新拖慢响应"""
        if (command.operation != StrengthOperationType.SET_TO or
                command.command_type in (CommandType.IDLE_ZERO, CommandType.GAME_RELEASE)):
            return command
        requeue = []
        latest = command
        while True:
            try:
                nxt = self.command_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if (
                nxt.channel == latest.channel
                and nxt.command_type not in (CommandType.IDLE_ZERO, CommandType.GAME_RELEASE)
                and nxt.operation == StrengthOperationType.SET_TO
                and self._is_command_enabled(nxt)
                and (nxt.timestamp, nxt.seq) >= (latest.timestamp, latest.seq)
            ):
                # 丢弃旧的中间值并标记其 task_done
                self.command_queue.task_done()
                latest = nxt
            else:
                requeue.append(nxt)
        for item in requeue:
            self.command_queue.put_nowait(item)
            self.command_queue.task_done()
        return latest

    async def process_commands(self):
        """串行消费命令，回报到达后不能再用旧发送结果覆盖实际值。"""
        while True:
            command = await self.command_queue.get()
            try:
                if not self._is_command_enabled(command):
                    continue
                command = self._coalesce_set_to_command(command)
                state = self.channel_states[command.channel]
                target = command.value
                if command.operation == StrengthOperationType.INCREASE:
                    target = state["current_strength"] + command.value
                elif command.operation == StrengthOperationType.DECREASE:
                    target = state["current_strength"] - command.value
                elif command.operation != StrengthOperationType.SET_TO:
                    continue
                limit = self.channel_limit(command.channel)
                if command.command_type == CommandType.PANEL_COMMAND and command.source_id == "panel_fire_end":
                    target = min(target, state["current_strength"])
                if limit is None and command.operation == StrengthOperationType.INCREASE:
                    continue
                target = max(0, min(target, limit) if limit is not None else target)
                epoch, revision = self.output_epoch, self._report_revision
                await self.client.set_strength(command.channel, StrengthOperationType.SET_TO, target)
                if epoch != self.output_epoch:
                    continue
                state["last_command_source"] = command.source_id
                state["last_command_time"] = command.timestamp
                state["target_strength"] = target
                if revision == self._report_revision:
                    state["current_strength"] = target
                logger.info("通道 %s 目标强度 %s，来源 %s", command.channel.name, target, command.source_id)
            except Exception:
                logger.exception("处理命令时出错")
                await asyncio.sleep(0.1)
            finally:
                self.command_queue.task_done()

    async def handle_ton_damage(self, damage_value, damage_multiplier=1.0):
        """处理来自 ToN 游戏的伤害数据"""
        try:
            if damage_value <= 0:
                return
            
            # 计算增加的强度
            strength_increase = int(damage_value * damage_multiplier)
            logger.info(f"收到 ToN 伤害 {damage_value}，增加强度 {strength_increase}")
            
            # 对所有启用的通道应用伤害
            channels_to_affect = []
            if self.enable_interaction_mode_a:
                channels_to_affect.append(Channel.A)
            if self.enable_interaction_mode_b:
                channels_to_affect.append(Channel.B)
            
            # 如果没有启用任何通道，默认使用 A 通道
            if not channels_to_affect:
                channels_to_affect = [Channel.A]
            
            # 发送命令增加强度
            for channel in channels_to_affect:
                await self.add_command(CommandType.TON_COMMAND,
                                     channel,
                                     StrengthOperationType.INCREASE,
                                     strength_increase,
                                     "ton_damage")
        except Exception as e:
            logger.error(f"处理 ToN 伤害数据出错: {e}", exc_info=True)

    def channel_limit(self, channel):
        """返回设备上报的通道强度上限；尚未收到设备数据时返回 None"""
        if not self.last_strength:
            return None
        return self.last_strength.a_limit if channel == Channel.A else self.last_strength.b_limit

    async def handle_ton_death(self, penalty_strength, penalty_time, channels=None, restore_strength=None):
        """
        处理 ToN 游戏死亡惩罚

        :param channels: 受影响的通道列表；为 None 时按交互开关选择（兼容旧行为）
        :param restore_strength: 惩罚结束后恢复到的强度；为 None 时恢复惩罚前的强度
        """
        try:
            logger.warning(f"触发死亡惩罚: 强度={penalty_strength}, 时间={penalty_time}秒")

            if channels is None:
                channels_to_affect = []
                if self.enable_interaction_mode_a:
                    channels_to_affect.append(Channel.A)
                if self.enable_interaction_mode_b:
                    channels_to_affect.append(Channel.B)
                # 如果没有启用任何通道，默认使用 A 通道
                if not channels_to_affect:
                    channels_to_affect = [Channel.A]
            else:
                channels_to_affect = list(channels)
            if not channels_to_affect:
                return

            # 记录原始强度
            original_strengths = {
                channel: self.channel_states[channel]["current_strength"] for channel in channels_to_affect
            }

            # 设置惩罚强度（不超过设备上限）
            for channel in channels_to_affect:
                limit = self.channel_limit(channel)
                strength = penalty_strength if limit is None else min(penalty_strength, limit)
                await self.add_command(CommandType.TON_COMMAND,
                                     channel,
                                     StrengthOperationType.SET_TO,
                                     strength,
                                     f"ton_death_penalty_{channel.name}")

            # 等待惩罚时间结束
            await asyncio.sleep(penalty_time)

            # 恢复强度（急停中 add_command 会直接丢弃）
            for channel in channels_to_affect:
                target = original_strengths[channel] if restore_strength is None else restore_strength
                await self.add_command(CommandType.TON_COMMAND,
                                     channel,
                                     StrengthOperationType.SET_TO,
                                     target,
                                     f"ton_death_penalty_end_{channel.name}")
        except asyncio.CancelledError:
            logger.info("死亡惩罚已取消")
            raise
        except Exception as e:
            logger.error(f"处理 ToN 死亡惩罚出错: {e}", exc_info=True)
