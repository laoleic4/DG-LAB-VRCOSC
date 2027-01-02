"""Real WebSocket loopback with simulated App traffic. No BLE or public relay."""
import asyncio
from contextlib import asynccontextmanager
import json
import socket
from urllib.parse import parse_qs, unquote, urlsplit
from unittest.mock import Mock

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed
from services.device_types import Channel, StrengthData, StrengthOperationType as Op
from services.ws_backend import open_backend
from services.ws_session import Link, WebSocketSession
from dglab_controller import DGLabController


async def wait(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.005)


@asynccontextmanager
async def local(version=4):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    async with open_backend("127.0.0.1", port, lambda *_: None, version=version) as backend:
        qr = backend.get_qrcode(f"ws://127.0.0.1:{port}")
        if version == 4:
            assert qr.startswith("https://dungeon-lab.cn/s/?v=1&action=socket&url=ws%3A")
            url = parse_qs(urlsplit(qr).query)["url"][0]
            assert parse_qs(urlsplit(url).query) == {"tid": [backend.client_id]}
        else:
            url = unquote(qr.split("#")[-1])
        session = WebSocketSession(backend)

        async def report(data, first):
            pass

        reader = asyncio.create_task(session.listen(report, lambda: None))
        try:
            yield session, url
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            if not reader.cancelled():
                reader.result()


async def recv(ws):
    return json.loads(await asyncio.wait_for(ws.recv(), 2))


async def request(ws):
    frame = await recv(ws)
    assert set(frame) == {"type", "data"} and frame["type"] == "message"
    assert frame["data"]["t"] == "req"
    return frame["data"]


async def send(ws, **data):
    await ws.send(json.dumps(dict(type="message", data=data)))


async def welcome(ws, session):
    assert (await recv(ws))["type"] == "hello"
    assert await recv(ws) == dict(type="controller_attached", clientId=session.client_id)
    await wait(lambda: session.state is Link.BOUND)
    assert not session.ready


def slot(name="one"):
    return dict(slotId=name, type="COYOTE_030", name="test",
                props=dict(intensityA=2, intensityB=5, connectState="connected"),
                slotState=dict(hasDevice=True, channelA=dict(intensityMax=10),
                               channelB=dict(intensityMax=14)))


async def snapshot(ws, *devices):
    await send(ws, t="ev", ev="devices.snapshot", devices=list(devices))


def test_v3_scan_url_auto_pair():
    async def scenario():
        async with local(3) as (session, url), connect(url, proxy=None) as ws:
            sid = (await recv(ws))["clientId"]
            bound = dict(clientId=session.client_id, targetId=sid)
            assert await recv(ws) == dict(type="bind", message="200", **bound)
            await ws.send(json.dumps(dict(type="msg", message="strength-0+0+14+14", **bound)))
            await wait(lambda: session.ready)
            await session.set_strength(Channel.B, Op.SET_TO, 3)
            assert (await recv(ws))["message"] == "strength-2+2+3"
    asyncio.run(scenario())


def test_v4_feedback_limits_relative_strength_and_pulses():
    async def scenario():
        async with local() as (session, url), connect(url, proxy=None) as ws:
            await welcome(ws, session)
            await snapshot(ws, slot())
            await wait(lambda: session.ready)
            assert session.report == StrengthData(2, 5, 10, 14)
            with pytest.raises(ValueError):
                await session.set_strength(Channel.B, Op.SET_TO, 15)
            await session.set_strength(Channel.B, Op.SET_TO, 8)
            inc = await request(ws)
            assert inc["m"] == "device.op" and inc["data"] == dict(s="one", c=1, t=3, v=3)
            later = asyncio.create_task(session.set_strength(Channel.B, Op.SET_TO, 6))
            await send(ws, t="resp", reqId=inc["reqId"], result=dict(reason="completed", type=3))
            await ws.send('{"type":"ping"}')
            assert (await recv(ws))["type"] == "pong"
            assert not later.done()
            await send(ws, t="ev", ev="slots.patch", slots=[dict(slotId="one", props=dict(intensityB=8))])
            await asyncio.wait_for(later, 1)
            dec = await request(ws)
            assert dec["data"] == dict(s="one", c=1, t=3, v=-2)
            await wait(lambda: session.report.b == 8)
            assert session.report == StrengthData(2, 8, 10, 14)
            step = ((10,) * 4, (1, 2, 3, 4))
            await session.add_pulses(Channel.A, step, step)
            assert (await request(ws))["data"] == dict(s="one", c=0, t=0, d=200,
                                                       v=["0a0a0a0a01020304"] * 2, ver=3)
            await session.clear_pulses(Channel.A)
            clear = await request(ws)
            assert clear["m"] == "device.op.clear" and clear["data"] == dict(s="one", c=0)
    asyncio.run(scenario())


def test_v4_reject_invalid_tid_busy_ambiguous_slot_and_no_auto_handoff():
    async def scenario():
        async with local() as (session, url):
            async with connect(url + "x", proxy=None) as bad:
                assert (await recv(bad))["type"] == "hello"
                with pytest.raises(ConnectionClosed):
                    await recv(bad)
            async with connect(url, proxy=None) as ws:
                await welcome(ws, session)
                async with connect(url, proxy=None) as other:
                    await recv(other)
                    with pytest.raises(ConnectionClosed):
                        await recv(other)
                bad_slot = slot()
                bad_slot["props"]["intensityB"] = 16
                await snapshot(ws, bad_slot)
                await snapshot(ws, slot(), slot("two"))
                await ws.send('{"type":"ping"}')
                assert (await recv(ws))["type"] == "pong"
                assert not session.ready
                await send(ws, t="ev", ev="devices.patch", removed=["two"])
                await wait(lambda: session.ready)
                await snapshot(ws, slot("two"))
                with pytest.raises(ConnectionClosed):
                    await recv(ws)
            await wait(lambda: session.state is Link.WAITING)
            async with connect(url, proxy=None) as ws:
                await welcome(ws, session)
                assert session.report is None
                await snapshot(ws, slot("two"))
                await wait(lambda: session.ready)
                await session.set_strength(Channel.B, Op.SET_TO, 0)
                assert (await request(ws))["data"]["s"] == "two"
    asyncio.run(scenario())


def test_v4_emergency_cancels_waiter_and_never_waits_for_playback():
    async def scenario():
        async with local() as (session, url), connect(url, proxy=None) as ws:
            await welcome(ws, session)
            await snapshot(ws, slot())
            await wait(lambda: session.ready)
            ctrl = DGLabController(session, Mock())
            ctrl.app_status_online = True
            try:
                await session.set_strength(Channel.A, Op.SET_TO, 3)
                assert (await request(ws))["data"]["t"] == 3
                ctrl.last_strength = session.report
                waiter = asyncio.create_task(session.set_strength(Channel.A, Op.SET_TO, 4))
                await asyncio.sleep(0.02)
                assert not waiter.done()
                assert await asyncio.wait_for(ctrl.emergency_stop(), 1)
                with pytest.raises(ConnectionError):
                    await waiter
                for ch in (0, 1):
                    clear, reset = await request(ws), await request(ws)
                    assert clear["m"] == "device.op.clear" and clear["data"] == dict(s="one", c=ch)
                    assert reset["data"] == dict(s="one", c=ch, t=7, v=0, im=True)
            finally:
                await ctrl.close()
    asyncio.run(scenario())
