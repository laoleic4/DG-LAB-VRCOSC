"""One App session, pinned to one confirmed Coyote slot until disconnect."""
import asyncio
import json
import logging

from dglab_kit_python import DglabSocketV4, V4Channel

from services.device_types import FeedbackButton, StrengthData

logger = logging.getLogger(__name__)


def report_for(device):
    props = device.get("props") or {}
    state = device.get("slotState") or {}
    if state.get("hasDevice") is not True or props.get("connectState", "connected") != "connected":
        return None
    a, b = props.get("intensityA"), props.get("intensityB")
    a_max = (state.get("channelA") or {}).get("intensityMax")
    b_max = (state.get("channelB") or {}).get("intensityMax")
    if not all(type(n) is int for n in (a, b, a_max, b_max)):
        return None
    if 0 <= a <= a_max <= 200 and 0 <= b <= b_max <= 200:
        return StrengthData(a, b, a_max, b_max)


class V4Protocol:
    def __init__(self, controller, sid, peer, publish):
        self.sid, self.peer, self.publish = sid, peer, publish
        self.slot = None
        self.report = None
        self.payload = None
        self.pending = {}
        self.sdk = DglabSocketV4()
        self.sdk.set_sender(self._relay)
        self.sdk.on("devices", self._devices)
        self.sdk.on("action", self._action)
        self.sdk.handle_open()
        self._feed("hello", clientId=controller)
        self._feed("client_attached", clientId=sid)

    def _feed(self, kind, **fields):
        self.sdk.handle_message(json.dumps(dict(type=kind, **fields)))

    def receive(self, data):
        # Only the server assigns sender identity. The App sends a snapshot on attach.
        self._feed("message", clientId=self.sid, data=data)

    def _relay(self, raw):
        frame = json.loads(raw)
        if frame["type"] == "ping":
            self._feed("pong")
            return
        if frame["type"] != "message" or frame.pop("clientId") != self.sid:
            raise ValueError("V4 消息目标不匹配")
        self.payload = json.dumps(frame, separators=(",", ":"))

    def _action(self, n):
        if type(n) is int and 0 <= n <= 9:
            self.publish(FeedbackButton(n))

    def _devices(self, devices, sid):
        targets = [d for d in devices if d.get("type") == "COYOTE_030"
                   and isinstance(d.get("slotId"), str) and d["slotId"]
                   and (d.get("slotState") or {}).get("hasDevice") is True]
        if self.slot:
            targets = [d for d in targets if d["slotId"] == self.slot]
        report = report_for(targets[0]) if len(targets) == 1 else None
        if report is None:
            if self.slot:
                self.report = None
                raise ConnectionError("V4 当前设备已断开或状态无效，请重新扫码")
            if len(targets) > 1:
                logger.warning("V4 存在多个郊狼，请在 App 中仅连接一台郊狼 V3")
            return
        self.slot, self.report = targets[0]["slotId"], report
        self.publish(report)
        for ch in list(self.pending):
            self._confirm(ch)

    def _confirm(self, ch):
        # A completed RPC alone doesn't tell us the new intensity. Wait for both.
        if not self.report or ch not in self.pending:
            return
        value, future, event = self.pending[ch]
        if (future.done() and not future.cancelled() and not future.exception()
                and isinstance(future.result(), dict) and future.result().get("reason") == "completed"
                and (self.report.a, self.report.b)[ch] == value):
            del self.pending[ch]
            event.set()

    def _done(self, future):
        if future.cancelled():
            return
        error = future.exception()
        if self.report is None:
            return
        if error:
            logger.warning("V4 指令未获确认 %s", error)
        for ch, (_, pending, event) in list(self.pending.items()):
            if future is pending:
                if (error or not isinstance(future.result(), dict)
                        or future.result().get("reason") != "completed"):
                    event.set()
                else:
                    self._confirm(ch)

    async def _send(self, future):
        # The SDK calls the manual sender synchronously. Consume that frame before
        # yielding. Pulse RPC replies arrive only when playback finishes.
        future.add_done_callback(self._done)
        payload, self.payload = self.payload, None
        if payload is None:
            raise ConnectionError("V4 SDK 未生成消息")
        await self.peer.send(payload)

    async def _wait_for_strength(self, ch, still_current):
        if ch in self.pending:
            async with asyncio.timeout(1.5):
                await self.pending[ch][2].wait()
            if ch in self.pending or not still_current():
                raise ConnectionError("V4 上次调整未确认或会话已经失效")

    async def strength(self, channel, value, still_current):
        ch = V4Channel[channel.name]
        if value:
            await self._wait_for_strength(ch, still_current)
        if not self.report or value > (self.report.a_limit, self.report.b_limit)[ch]:
            raise ValueError("V4 当前设备或强度上限已变化")
        if value == 0:
            future = self.sdk.reset_intensity(self.sid, self.slot, ch, {"immediate": True})
        else:
            delta = value - (self.report.a, self.report.b)[ch]
            if not delta:
                return
            future = self.sdk.add_intensity(self.sid, self.slot, ch, delta)
        if ch in self.pending:
            self.pending[ch][2].set()
        self.pending[ch] = (value, future, asyncio.Event())
        await self._send(future)

    async def clear(self, channel, still_current, emergency):
        ch = V4Channel[channel.name]
        if not emergency:
            await self._wait_for_strength(ch, still_current)
        await self._send(self.sdk.clear_pulse(self.sid, self.slot, ch))

    async def pulse(self, channel, frames):
        await self._send(self.sdk.send_pulse(self.sid, self.slot, V4Channel[channel.name],
                                             100 * len(frames), frames, {"version": 3}))

    async def close(self):
        self.report = None
        for _, _, event in self.pending.values():
            event.set()
        self.pending.clear()
        self._feed("client_disconnected", clientId=self.sid)
        self.sdk.handle_close(1000, "disconnect")
        await self.sdk.destroy()
