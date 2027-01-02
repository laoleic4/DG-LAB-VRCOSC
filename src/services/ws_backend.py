"""In-process App relay. No external service or Bun runtime required."""
import asyncio
from contextlib import asynccontextmanager, suppress
import json
import logging
import re
import time
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4

from dglab_kit_python import DglabSocketV3
from websockets.exceptions import ConnectionClosed
from websockets.asyncio.server import serve
from websockets.protocol import State

from services.device_types import FeedbackButton, StrengthData
from services.ws_session import Link
from services.ws_v4 import V4Protocol


def frame(kind, controller, app, content):
    return json.dumps(dict(type=kind, clientId=controller, targetId=app, message=content),
                      separators=(",", ":"))


def parse_report(content):
    if not isinstance(content, str):
        return None
    report = re.fullmatch(r"strength-([0-9]{1,3})\+([0-9]{1,3})\+([0-9]{1,3})\+([0-9]{1,3})", content)
    if report:
        return StrengthData(*map(int, report.groups()))
    feedback = re.fullmatch(r"feedback-([0-9])", content)
    if feedback:
        return FeedbackButton(int(feedback[1]))
    return None


def encode_step(step):
    freq, level = step
    return bytes((*freq, *level)).hex()


logger = logging.getLogger(__name__)


class OfficialBackend:
    def __init__(self, on_connect, version):
        if version not in (3, 4):
            raise ValueError("未知 WS 协议")
        self.version = version
        self.client_id = self._id()
        self.on_connect = on_connect
        self._peer = self._sid = self._reader_sid = None
        self._queue = asyncio.Queue(maxsize=64)
        self._closing = False
        self._sdk = self._v4 = self._payload = None
        self.epoch = 0

    def _id(self):
        return str(uuid4()) if self.version == 3 else uuid4().hex[:8]

    def get_qrcode(self, uri):
        root = uri.rstrip("/")
        if self.version == 4:
            link = quote(f"{root}/?tid={self.client_id}", safe="")
            return f"https://dungeon-lab.cn/s/?v=1&action=socket&url={link}"
        link = quote(f"{root}/{self.client_id}", safe="")
        return f"https://www.dungeon-lab.com/app-download.php#DGLAB-SOCKET#{link}"

    @property
    def connected(self):
        return (not self._closing and self._peer is not None and self._peer.state is State.OPEN
                and self._reader_sid == self._sid)

    async def events(self):
        while True:
            sid, event = await self._queue.get()
            self._queue.task_done()
            if event is Link.WAITING:
                self._reader_sid = None
            elif sid != self._sid:
                continue
            elif event is Link.BOUND:
                self._reader_sid = sid
            yield event

    async def _heartbeat(self, peer, sid):
        while True:
            await asyncio.sleep(60 if self.version == 3 else 30)
            target = self.client_id if peer is self._peer else ""
            await peer.send(frame("heartbeat", sid, target, "200") if self.version == 3
                            else '{"type":"heartbeat"}')

    def _publish(self, event):
        if event is not None:
            self._queue.put_nowait((self._sid, event))

    def _v3_relay(self, raw):
        data = json.loads(raw)
        ch = data["channel"]
        if data["type"] == 3:
            text = f"strength-{ch}+2+{data['strength']}"
        elif data["type"] == 4:
            text = f"clear-{ch}"
        elif data["type"] == "clientMsg":
            text = "pulse-" + data["message"]
        else:
            raise ValueError("未知 V3 指令")
        self._payload = frame("msg", self.client_id, self._sid, text)

    async def _bind_v3(self, peer, sid, target):
        if target != self.client_id:
            await peer.send(frame("bind", str(target)[:64], sid, "401"))
            return
        if self._peer is not None and self._peer is not peer:
            await peer.send(frame("bind", target, sid, "400"))
            return
        paired = frame("bind", target, sid, "200")
        if self._peer is None:
            self._peer, self._sid = peer, sid
            self._sdk = DglabSocketV3()
            self._sdk.set_sender(self._v3_relay)
            self._sdk.on("data", lambda text, app: self._publish(parse_report(text)))
            self._sdk.handle_open()
            self._sdk.handle_message(frame("bind", target, "", "targetId"))
            self._sdk.handle_message(paired)
            self._publish(Link.BOUND)
        await peer.send(paired)

    async def _accept_v3(self, peer, sid, path):
        await peer.send(frame("bind", sid, "", "targetId"))
        query = parse_qs(path.query)
        target = (query.get("targetId") or query.get("tid") or [path.path.strip("/")])[0]
        if target:
            await self._bind_v3(peer, sid, target)
        async for raw in peer:
            if self._closing:
                return
            try:
                data = json.loads(raw)
            except (ValueError, RecursionError):
                data = None
            if not isinstance(data, dict):
                await peer.send(frame("error", sid, "", "403"))
                continue
            kind, text = data.get("type"), data.get("message")
            valid = data.get("clientId") == self.client_id and data.get("targetId") == sid
            if kind == "heartbeat":
                continue
            if kind == "bind":
                if not valid or text not in ("DGLAB", "targetId"):
                    await peer.send(frame("bind", str(data.get("clientId", ""))[:64], sid, "401"))
                else:
                    await self._bind_v3(peer, sid, self.client_id)
            elif not valid or self._peer is not peer:
                await peer.send(frame("error", sid, "", "402"))
            elif kind == "break":
                break
            elif kind == "msg" and isinstance(text, str):
                self._sdk.handle_message(frame("msg", self.client_id, sid, text))

    async def _accept_v4(self, peer, sid, path):
        await peer.send(json.dumps(dict(type="hello", clientId=sid)))
        if parse_qs(path.query).get("tid") != [self.client_id] or self._peer is not None:
            await peer.close(1008, "invalid or busy controller")
            return
        self._peer, self._sid = peer, sid
        self._v4 = V4Protocol(self.client_id, sid, peer, self._publish)
        await peer.send(json.dumps(dict(type="controller_attached", clientId=self.client_id)))
        self._publish(Link.BOUND)
        async for raw in peer:
            if self._closing:
                break
            data = json.loads(raw)
            if not isinstance(data, dict):
                continue
            if data.get("type") == "ping":
                await peer.send(json.dumps(dict(type="pong", ts=int(time.time() * 1000))))
            elif data.get("type") == "message" and isinstance(data.get("data"), dict):
                self._v4.receive(data["data"])

    async def accept(self, peer):
        sid = self._id()
        self.on_connect(sid, peer)
        heartbeat = asyncio.create_task(self._heartbeat(peer, sid))
        try:
            path = urlsplit(peer.request.path)
            if self.version == 3:
                await self._accept_v3(peer, sid, path)
            else:
                await self._accept_v4(peer, sid, path)
        except ConnectionClosed:
            pass
        except asyncio.QueueFull:
            self._reader_sid = None
            await peer.close(code=1013, reason="App input queue full")
        except (ConnectionError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            logger.warning("WS V%s 结束连接 %s", self.version, exc)
            if peer is self._peer:
                self._reader_sid = None
            await peer.close(1008, "invalid or unavailable device")
        finally:
            heartbeat.cancel()
            if self._peer is peer:
                sdk, v4 = self._sdk, self._v4
                self._peer = self._sid = self._sdk = self._v4 = self._reader_sid = None
                self.epoch += 1
                while not self._queue.empty():
                    self._queue.get_nowait()
                    self._queue.task_done()
                self._queue.put_nowait((sid, Link.WAITING))
                if v4:
                    await v4.close()
                if sdk:
                    sdk.handle_close(1000, "disconnect")
                    await sdk.destroy()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _flush_v3(self):
        payload, self._payload = self._payload, None
        if not payload or len(payload) > 1950:
            raise ValueError("V3 消息长度异常")
        await self._peer.send(payload)

    async def set_strength(self, channel, operation, value):
        if not self.connected:
            raise ConnectionError("App 已断开")
        if self._v4:
            epoch = self.epoch
            await self._v4.strength(channel, value, lambda: self.connected and epoch == self.epoch)
        else:
            self._sdk.set_strength(channel.value, value)
            await self._flush_v3()

    async def clear_pulses(self, channel, *, emergency=False):
        if not self.connected:
            raise ConnectionError("App 已断开")
        if self._v4:
            epoch = self.epoch
            await self._v4.clear(channel, lambda: self.connected and epoch == self.epoch, emergency)
        else:
            self._sdk.clear_pulse(channel.value)
            await self._flush_v3()

    async def add_pulses(self, channel, *pulses):
        if not self.connected:
            raise ConnectionError("App 已断开")
        frames = [encode_step(step) for step in pulses]
        if self._v4:
            await self._v4.pulse(channel, frames)
        else:
            self._sdk.send_pulse({"channel": channel.name, "time": len(frames) / 10, "data": frames})
            await self._flush_v3()

    async def shutdown(self):
        self._closing = True
        if self._peer is not None:
            payload = (frame("break", self.client_id, self._sid, "209") if self.version == 3
                       else json.dumps(dict(type="controller_disconnected", clientId=self.client_id)))
            with suppress(ConnectionClosed, TimeoutError):
                async with asyncio.timeout(1):
                    await self._peer.send(payload)


@asynccontextmanager
async def open_backend(host, port, on_connect, version=3):
    backend = OfficialBackend(on_connect, version)
    async with serve(backend.accept, host, port, compression=None,
                     max_size=4096 if version == 3 else 262144, max_queue=32, close_timeout=2):
        try:
            yield backend
        finally:
            await backend.shutdown()
