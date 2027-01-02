"""
DG-Lab 控制器录制/回放适配器

把通用 recording 状态机接到本项目的 DGLabController：
- ControllerRecordHandler: 从控制器读取当前波形与强度做快照
- ControllerPlaybackHandler: 按快照逐帧向设备下发波形数据
"""

import asyncio
import logging
from typing import Optional

from services.device_types import Channel

from pulse_data import PULSE_DATA, PULSE_NAME
from recording import (
    BasePlaybackHandler,
    BaseRecordHandler,
    FramesEventType,
    PlaybackMode,
    PlaybackState,
    RecordingSnapshot,
    RecordingSession,
)

logger = logging.getLogger(__name__)

# 快照间隔（秒）：与 DGR 格式的 100ms 时间片一致
SNAPSHOT_INTERVAL_MS = 100


class ControllerRecordHandler(BaseRecordHandler):
    """从 DGLabController 捕获通道数据的录制器。

    服务层（GUI 或控制器循环）每 SNAPSHOT_INTERVAL_MS 调用一次 on_data_sync()。
    """

    def __init__(self, controller) -> None:
        super().__init__()
        self._controller = controller
        # 回放覆盖期间禁止录制数据被维护任务刷新（由回放器设置）
        self._suspended = False

    def _get_current_pulse_data(self, channel: Channel) -> tuple:
        """读取指定通道当前生效的波形数据 ((频率x4), (强度x4))"""
        if channel == Channel.A:
            mode = self._controller.pulse_mode_a
        else:
            mode = self._controller.pulse_mode_b

        name = PULSE_NAME[mode]
        data = PULSE_DATA.get(name)
        if not data:
            return ((10, 10, 10, 10), (0, 0, 0, 0))

        # 取波形首项作为当前时间片的数据（与设备实际循环播放的第一拍对应）
        freq, strength = data[0]
        return (tuple(freq), tuple(strength))

    def _get_current_strength(self, channel: Channel) -> int:
        """读取指定通道当前强度值"""
        state = self._controller.channel_states.get(channel)
        return int(state.get("current_strength", 0)) if state else 0


class ControllerPlaybackHandler(BasePlaybackHandler):
    """把录制快照逐帧下发给设备的回放器。

    start_playback 后按 100ms 间隔推进：每帧对每个通道
    clear_pulses + add_pulses(快照中的波形数据)。
    """

    def __init__(self, controller) -> None:
        super().__init__()
        self._controller = controller
        self._position = 0
        self._play_task: Optional[asyncio.Task] = None
        self._mode = PlaybackMode.ONCE
        self._stop_event = asyncio.Event()

    # ---- 供外部查询的进度 ----

    def get_current_position(self) -> int:
        return self._position

    # ---- 内部回放循环 ----

    async def _start_playback(self, snapshots, start_index: int = 0) -> None:
        self._position = max(0, min(start_index, max(len(snapshots) - 1, 0)))
        self._stop_event.clear()
        self._play_task = asyncio.create_task(self._play_loop(list(snapshots), start_index=self._position))

    async def _play_loop(self, snapshots, start_index: int = 0) -> None:
        """按 100ms/帧 推进快照序列"""
        try:
            current_start = max(0, start_index)
            while not self._stop_event.is_set():
                for i in range(current_start, len(snapshots)):
                    if self._stop_event.is_set():
                        return
                    if getattr(self._controller, "emergency_active", False):
                        self._stop_event.set()
                        self._transition_state(PlaybackState.IDLE)
                        return
                    self._position = i
                    await self._send_snapshot(snapshots[i])
                    self.on_progress_changed()
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=SNAPSHOT_INTERVAL_MS / 1000)
                    except asyncio.TimeoutError:
                        pass

                current_start = 0
                # 一个循环播完
                if self._mode == PlaybackMode.ONCE:
                    self._stop_event.set()
                    # 通知基类单次完成
                    self.on_frames_event(FramesEventType.COMPLETED)
                    return
                # 循环模式：重置进度再来一轮
                self.on_frames_event(FramesEventType.LOOPED)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"回放循环异常: {e}")
            self._notify_error("playback_error", str(e))
            self._transition_state(PlaybackState.IDLE)

    async def _send_snapshot(self, snapshot: RecordingSnapshot) -> None:
        """把单个快照下发给设备"""
        epoch = getattr(self._controller, "output_epoch", 0)

        def interrupted():
            return (getattr(self._controller, "emergency_active", False) or
                    epoch != getattr(self._controller, "output_epoch", 0))

        if interrupted():
            return
        client = self._controller.client
        if client is None:
            return

        for channel, channel_snapshot in snapshot.channels.items():
            try:
                if interrupted():
                    return
                await client.clear_pulses(channel)
                if interrupted():
                    return
                await client.add_pulses(channel, channel_snapshot.pulse_operation)
                if interrupted():
                    return
                # 同步显示强度
                state = self._controller.channel_states.get(channel)
                if state is not None:
                    state["target_strength"] = channel_snapshot.current_strength
            except Exception as e:
                logger.warning(f"回放帧下发失败 {channel}: {e}")

    async def _stop_playback(self) -> None:
        self._stop_event.set()
        if self._play_task:
            self._play_task.cancel()
            try:
                await self._play_task
            except asyncio.CancelledError:
                pass
            self._play_task = None

    async def _pause_playback(self) -> None:
        self._paused_position = self._position
        await self._stop_playback()

    async def _resume_playback(self) -> None:
        resume_pos = getattr(self, "_paused_position", 0)
        await self._start_playback(self._session.snapshots, start_index=resume_pos)

    async def _seek_to_position(self, position: int) -> None:
        self._position = position

    def set_playback_mode(self, mode: PlaybackMode) -> None:
        """设置播放模式（单次/循环）"""
        old = self._mode
        self._mode = mode
        self.on_playback_mode_changed(old, mode)
