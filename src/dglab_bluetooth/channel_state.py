"""蓝牙通道状态处理器（移植自 MofuNadenade/DG-LAB-VRCOSC）。

统一管理蓝牙连接的 A/B 通道状态，提供统一的播放进度和数据管理接口。
原实现依赖 recording 快照模型，本移植版本只保留基于 PulseOperation 的接口。

设计原理：
- buffer_index: 用于数据预发送，防止蓝牙抖动，可以超出 logical 范围
- logical_index: 严格限定在有效数据范围内，用于进度查询
"""

from typing import Dict, List, Optional, Tuple

from .models import (
    BluetoothChannelState,
    BluetoothFrame,
    Channel,
    PlaybackMode,
    PulseOperation,
)

SILENT_FRAME = BluetoothFrame(((10, 10, 10, 10), (0, 0, 0, 0)), None)


class BluetoothChannelStateHandler:
    """A/B 通道状态与播放进度统一管理"""

    def __init__(self) -> None:
        super().__init__()
        self._channel_states: Dict[Channel, BluetoothChannelState] = {
            Channel.A: BluetoothChannelState(),
            Channel.B: BluetoothChannelState(),
        }

        self._frame_buffer_index: int = 0
        self._frame_logical_index: int = 0
        self._playback_mode: PlaybackMode = PlaybackMode.ONCE

    # ============ 数据设置接口 ============

    def set_pulse_data(
        self, channel: Channel, pulses: List[PulseOperation], reset_progress: bool = False
    ) -> None:
        """设置指定通道的波形数据。

        默认「保留播放进度」：ccvrc 的 DGLabController 每 3 秒会
        clear_pulses + add_pulses 重发同一条波形，如果每次都把播放位置归零，
        另一通道正在播放的波形会被打断并重新从头开始。
        只有整个处理器原本没有任何数据（会话刚开始）时才回到起点。
        """
        had_any_data = self.has_any_frame_data()
        self._channel_states[channel].set_pulse_data(pulses)

        if reset_progress or not had_any_data:
            self.reset_frame_progress()
        else:
            self._wrap_indices(len(pulses))

    def clear_frame_data(self, channel: Channel) -> None:
        """清空指定通道的波形数据；不影响另一通道的播放进度"""
        self._channel_states[channel].clear_frame_data()
        if not self.has_any_frame_data():
            self.reset_frame_progress()
    def clear_all_frames(self) -> None:
        for channel in Channel:
            self._channel_states[channel].clear_frame_data()
        self.reset_frame_progress()

    def set_playback_mode(self, mode: PlaybackMode) -> None:
        old_mode = self._playback_mode
        self._playback_mode = mode

        if old_mode != mode and self.has_any_frame_data():
            max_frames = self._get_max_frames()
            if max_frames > 0:
                if mode == PlaybackMode.LOOP:
                    self._frame_logical_index = self._frame_logical_index % max_frames
                else:
                    self._frame_logical_index = min(self._frame_logical_index, max_frames - 1)

    def get_playback_mode(self) -> PlaybackMode:
        return self._playback_mode

    # ============ 播放控制接口 ============

    def advance_buffer_for_send(self) -> Dict[Channel, BluetoothFrame]:
        """推进统一缓冲区并返回所有通道要发送的数据"""
        results: Dict[Channel, BluetoothFrame] = {}

        for channel in Channel:
            channel_state = self._channel_states[channel]
            frame_data = channel_state.frame_data

            if not frame_data:
                results[channel] = SILENT_FRAME
                continue

            data_length = len(frame_data)

            if self._playback_mode == PlaybackMode.LOOP:
                looped_frame = channel_state.get_looped_frame_data(self._frame_buffer_index)
                results[channel] = looped_frame or SILENT_FRAME
            elif self._frame_buffer_index < data_length:
                results[channel] = frame_data[self._frame_buffer_index]
            else:
                max_frames = self._get_max_frames()
                if self._frame_buffer_index < max_frames:
                    looped_frame = channel_state.get_looped_frame_data(self._frame_buffer_index)
                    results[channel] = looped_frame or SILENT_FRAME
                else:
                    results[channel] = SILENT_FRAME

        self._frame_buffer_index += 1
        return results

    def advance_logical_frame(self) -> None:
        if not self.has_any_frame_data():
            return

        max_frames = self._get_max_frames()
        if max_frames == 0:
            return

        if self._playback_mode == PlaybackMode.LOOP:
            self._frame_logical_index = (self._frame_logical_index + 1) % max_frames
        elif self._frame_logical_index < max_frames - 1:
            self._frame_logical_index += 1

    def advance_buffer_for_send_batch(self, count: int) -> Dict[Channel, List[BluetoothFrame]]:
        results: Dict[Channel, List[BluetoothFrame]] = {Channel.A: [], Channel.B: []}
        for _ in range(count):
            frame_data = self.advance_buffer_for_send()
            for channel, frame in frame_data.items():
                results[channel].append(frame)
        return results

    # ============ 状态查询接口 ============

    def get_current_pulse_data(self, channel: Channel) -> Optional[PulseOperation]:
        channel_state = self._channel_states[channel]

        if not channel_state.frame_data or self._frame_logical_index >= self._get_max_frames():
            return None

        looped_frame = channel_state.get_looped_frame_data(self._frame_logical_index)
        return looped_frame.pulse_operation if looped_frame else None

    def get_frame_position(self) -> int:
        return self._frame_logical_index

    def set_frame_position(self, position: int) -> None:
        if position < 0:
            position = 0

        max_frames = self._get_max_frames()
        position = min(position, max_frames - 1) if max_frames > 0 else 0

        self._frame_logical_index = position
        self._frame_buffer_index = position

    def get_buffer_position(self) -> int:
        return self._frame_buffer_index

    def has_frame_data(self, channel: Channel) -> bool:
        return len(self._channel_states[channel].frame_data) > 0

    def has_any_frame_data(self) -> bool:
        return any(self.has_frame_data(channel) for channel in Channel)

    def is_frame_sequence_finished(self) -> bool:
        if not self.has_any_frame_data():
            return True

        if self._playback_mode == PlaybackMode.LOOP:
            return False

        max_frames = self._get_max_frames()
        if max_frames == 0:
            return True

        return self._frame_logical_index >= max_frames - 1

    # ============ 高级管理接口 ============

    def reset_frame_progress(self) -> None:
        self._frame_buffer_index = 0
        self._frame_logical_index = 0

    # ============ 蓝牙特有接口 ============

    def get_channel_pulse_operations(self, channel: Channel, count: int) -> List[PulseOperation]:
        operations: List[PulseOperation] = []
        for _ in range(count):
            frame = self.advance_buffer_for_send()[channel]
            if frame.pulse_operation:
                operations.append(frame.pulse_operation)
        return operations

    def prepare_bluetooth_command_data(
        self,
    ) -> Tuple[Optional[PulseOperation], Optional[PulseOperation]]:
        frame_data = self.advance_buffer_for_send()
        return frame_data[Channel.A].pulse_operation, frame_data[Channel.B].pulse_operation

    # ============ 内部访问接口 ============

    def get_channel_state(self, channel: Channel) -> BluetoothChannelState:
        return self._channel_states[channel]

    def get_all_channel_states(self) -> Dict[Channel, BluetoothChannelState]:
        return self._channel_states.copy()

    # ============ 内部辅助方法 ============

    def _wrap_indices(self, data_length: int) -> None:
        """数据被替换后把两个索引折回新长度，避免越界或跳帧"""
        if data_length <= 0:
            self.reset_frame_progress()
            return
        self._frame_buffer_index %= data_length
        self._frame_logical_index %= data_length

    def _get_max_frames(self) -> int:
        max_frames = 0
        for channel in Channel:
            frame_data = self._channel_states[channel].frame_data
            if frame_data:
                max_frames = max(max_frames, len(frame_data))
        return max_frames
