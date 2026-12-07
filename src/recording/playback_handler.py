"""
回放处理器接口

从上游 MofuNadenade 版移植。定义脉冲回放处理器的抽象接口。
"""

from abc import ABC, abstractmethod
from typing import Optional

from .recording_models import (
    RecordingSession, PlaybackState,
    ProgressChangedCallback, StateChangedCallback, ErrorCallback,
)


class IPulsePlaybackHandler(ABC):
    """脉冲回放处理器抽象接口"""

    @abstractmethod
    def set_progress_changed_callback(self, callback: Optional[ProgressChangedCallback]) -> None:
        """设置进度回调函数，None表示移除回调"""
        ...

    @abstractmethod
    def set_state_changed_callback(self, callback: Optional[StateChangedCallback]) -> None:
        """设置状态变化回调函数，None表示移除回调"""
        ...

    @abstractmethod
    def set_error_callback(self, callback: Optional[ErrorCallback]) -> None:
        """设置错误回调函数，None表示移除回调"""
        ...

    @abstractmethod
    async def load_session(self, session: RecordingSession) -> bool:
        """加载录制会话用于回放"""
        ...

    @abstractmethod
    async def start_playback(self) -> bool:
        """开始回放"""
        ...

    @abstractmethod
    async def pause_playback(self) -> bool:
        """暂停回放"""
        ...

    @abstractmethod
    async def resume_playback(self) -> bool:
        """继续回放"""
        ...

    @abstractmethod
    async def stop_playback(self) -> bool:
        """停止回放"""
        ...

    @abstractmethod
    async def seek_to_position(self, position: int) -> bool:
        """跳转到指定位置 (0-based快照索引)"""
        ...

    @abstractmethod
    def get_playback_state(self) -> PlaybackState:
        """获取当前回放状态"""
        ...

    @abstractmethod
    def get_current_position(self) -> int:
        """获取当前播放位置 (0-based快照索引)"""
        ...

    @abstractmethod
    def get_total_snapshots(self) -> int:
        """获取总快照数量"""
        ...

    @abstractmethod
    def get_loaded_session(self) -> Optional[RecordingSession]:
        """获取已加载的录制会话，没有则返回None"""
        ...
