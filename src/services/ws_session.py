"""Single-reader App session. Only current, confirmed sessions may write."""
from enum import Enum, auto
import logging

from services.device_types import Channel, StrengthData, StrengthOperationType, FeedbackButton

logger = logging.getLogger(__name__)


class Link(Enum):
    WAITING = auto()
    BOUND = auto()
    READY = auto()
    CLOSED = auto()


class WebSocketSession:
    def __init__(self, backend):
        self.backend = backend
        self.state = Link.WAITING
        self.generation = 0
        self.report = None

    @property
    def ready(self):
        return self.state is Link.READY and self.backend.connected

    @property
    def client_id(self):
        return self.backend.client_id

    def cancel_pending_writes(self):
        self.generation += 1
        if getattr(self.backend, "version", None) == 4:
            self.backend.epoch += 1

    def invalidate(self, state=Link.WAITING):
        self.cancel_pending_writes()
        self.report = None
        self.state = state

    async def listen(self, on_strength, on_disconnect):
        try:
            async for event in self.backend.events():
                if event is Link.WAITING:
                    self.invalidate()
                    on_disconnect()
                elif event is Link.BOUND:
                    self.state = Link.BOUND
                elif isinstance(event, StrengthData):
                    if self.state not in (Link.BOUND, Link.READY) or not self.backend.connected:
                        continue
                    if not (0 <= event.a <= event.a_limit <= 200 and
                            0 <= event.b <= event.b_limit <= 200):
                        logger.warning("忽略超出通道上限的强度回报")
                        continue
                    first = self.state is Link.BOUND
                    self.report = event
                    self.state = Link.READY
                    await on_strength(event, first)
                elif isinstance(event, FeedbackButton):
                    logger.info("App 反馈按钮 %s", event.name)
        finally:
            self.invalidate(Link.CLOSED)

    def _check(self, generation):
        if not self.ready or generation != self.generation:
            raise ConnectionError("App 尚未就绪或会话已失效")

    async def set_strength(self, channel, operation, value):
        self._check(self.generation)
        if operation != StrengthOperationType.SET_TO:
            raise ValueError("控制器必须提交绝对强度")
        limit = self.report.a_limit if channel == Channel.A else self.report.b_limit
        if not 0 <= value <= limit:
            raise ValueError("强度超出当前会话上限")
        await self.backend.set_strength(channel, operation, value)

    async def clear_pulses(self, channel, *, emergency=False):
        self._check(self.generation)
        if emergency:
            await self.backend.clear_pulses(channel, emergency=True)
        else:
            await self.backend.clear_pulses(channel)

    async def add_pulses(self, channel, *pulses):
        # 预留 JSON 转义和两个 UUID 的空间，保持两种后端的分包一致。
        generation = self.generation
        for freq, level in pulses:
            if (len(freq) != 4 or len(level) != 4 or
                    not all((v == 0 and a == 0) or 10 <= v <= 240 for v, a in zip(freq, level)) or
                    not all(0 <= v <= 100 for v in level)):
                raise ValueError("波形数据越界")
        for start in range(0, len(pulses), 86):
            self._check(generation)
            await self.backend.add_pulses(channel, *pulses[start:start + 86])
