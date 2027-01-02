"""Loopback only. The simulated App never scans or connects to a real device."""
import asyncio
import json
import socket
from contextlib import asynccontextmanager
from unittest.mock import Mock, AsyncMock, patch
from uuid import UUID
from urllib.parse import unquote

import pytest
from websockets.asyncio.client import connect
from services.ws_backend import open_backend
from services.ws_session import WebSocketSession, Link
from services.device_types import Channel, StrengthOperationType as Op
from dglab_controller import DGLabController
from command_types import CommandType
from pulse_data import PULSE_DATA


async def until(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.005)


@asynccontextmanager
async def fixture():
    with socket.socket() as listen:
        listen.bind(("127.0.0.1", 0))
        port = listen.getsockname()[1]
    uri = f"ws://127.0.0.1:{port}"
    async with open_backend("127.0.0.1", port, lambda *args: None) as backend:
        qr = backend.get_qrcode(uri)
        assert unquote(qr) == "https://www.dungeon-lab.com/app-download.php#DGLAB-SOCKET#" + uri + "/" + str(backend.client_id)
        assert UUID(str(backend.client_id)).version == 4
        session = WebSocketSession(backend)
        ctrl = DGLabController(session, Mock())
        ctrl.enable_chatbox_status = False
        reports = []

        async def update(data, first):
            ctrl.last_strength = data
            ctrl.app_status_online = True
            reports.append((data.a, data.a_limit, first))
        task = asyncio.create_task(session.listen(update, ctrl.disconnect_app))
        try:
            yield uri, session, ctrl, reports
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await ctrl.close()
            if not task.cancelled():
                task.result()


async def pair(ws, session, expected="200"):
    welcome = json.loads(await asyncio.wait_for(ws.recv(), 2))
    assert welcome["type"] == "bind" and welcome["message"] == "targetId"
    assert welcome["targetId"] == ""
    sid = welcome["clientId"]
    ids = dict(clientId=str(session.client_id), targetId=sid)
    await ws.send(json.dumps(dict(type="bind", message="DGLAB", **ids)))
    reply = json.loads(await asyncio.wait_for(ws.recv(), 2))
    assert reply["message"] == expected and reply["type"] == "bind"
    return ids


async def report(ws, ids, text):
    await ws.send(json.dumps(dict(type="msg", message=text, **ids)))


async def receive(ws, ids):
    raw = await asyncio.wait_for(ws.recv(), 2)
    obj = json.loads(raw)
    assert len(raw) <= 1950
    assert obj["type"] == "msg" and all(obj[k] == v for k, v in ids.items())
    return obj["message"]


def test_qr_bind_disconnect_offline_work_and_first_report():
    async def check():
        async with fixture() as (uri, session, ctrl, reports):
            async with connect(uri, proxy=None) as ws:
                ids = await pair(ws, session)
                await until(lambda: session.state is Link.BOUND)
                assert not session.ready
                with pytest.raises(ConnectionError):
                    await session.clear_pulses(Channel.A)
                await report(ws, ids, "feedback-2")
                await report(ws, ids, "strength-bad")
                await report(ws, ids, "strength-5+0+3+10")
                await report(ws, ids, "strength-12+0+60+60")
                await until(lambda: session.ready)
                assert reports == [(12, 60, True)]
                async with connect(uri, proxy=None) as other:
                    await pair(other, session, "400")
                assert session.ready
            await until(lambda: session.state is Link.WAITING)
            assert ctrl.last_strength is None and not ctrl.app_status_online
            assert ctrl.channel_states[Channel.A]["current_strength"] == 0
            assert not await ctrl.add_command(CommandType.GUI_COMMAND, Channel.A, Op.SET_TO, 1)
            await ctrl.set_pulse_data(None, Channel.A, 1)
            await asyncio.sleep(3.1)  # Let periodic maintenance run during the disconnect.
            async with connect(uri, proxy=None) as ws:
                ids = await pair(ws, session)
                assert not session.ready
                await report(ws, ids, "strength-0+0+25+25")
                await until(lambda: len(reports) == 2)
                assert reports[-1] == (0, 25, True)
                await report(ws, ids, "strength-1+0+25+25")
                await until(lambda: len(reports) == 3)
                assert reports[-1] == (1, 25, False)
    asyncio.run(check())


def test_output_wire_parity_and_emergency():
    async def check():
        async with fixture() as (uri, session, ctrl, reports):
            async with connect(uri, proxy=None) as ws:
                ids = await pair(ws, session)
                await report(ws, ids, "strength-0+0+20+30")
                await until(lambda: session.ready)
                with pytest.raises(ValueError):
                    await session.set_strength(Channel.A, Op.SET_TO, 21)
                await session.set_strength(Channel.B, Op.SET_TO, 5)
                assert await receive(ws, ids) == "strength-2+2+5"
                for steps in list(PULSE_DATA.values()) + [[((10,)*4, (0,)*4)] * 100]:
                    await session.add_pulses(Channel.A, *steps)
                    result = []
                    for _ in range(0, len(steps), 86):
                        payload = await receive(ws, ids)
                        assert payload.startswith("pulse-A:")
                        result.extend(json.loads(payload.split(":", 1)[1]))
                    assert result == [bytes((*fr, *amp)).hex() for fr, amp in steps]
                assert await ctrl.emergency_stop()
                assert [await receive(ws, ids) for _ in range(4)] == [
                    "strength-1+2+0", "clear-1", "strength-2+2+0", "clear-2"]
            await until(lambda: session.state is Link.WAITING)
            assert ctrl.emergency_active
    asyncio.run(check())


def test_failed_bind_keeps_session_offline():
    async def check():
        backend = Mock(connected=False)
        async def events():
            yield Link.WAITING
            yield Link.BOUND
            from services.device_types import StrengthData
            yield StrengthData(a=0, b=0, a_limit=10, b_limit=10)
        backend.events = events
        session = WebSocketSession(backend)
        update, offline = AsyncMock(), Mock()
        await session.listen(update, offline)
        update.assert_not_awaited()
        offline.assert_called_once()
        assert not session.ready
    asyncio.run(check())


def test_late_init_failure_rolls_back_workers():
    from gui.network_config_tab import NetworkConfigTab
    async def check():
        tab = Mock()
        tab.main_window.controller = None
        tab._bind_controller.side_effect = RuntimeError("settings failed")
        with patch("gui.network_config_tab.osc_server.AsyncIOOSCUDPServer") as server, \
                patch("gui.network_config_tab.udp_client.SimpleUDPClient") as sender:
            server.return_value.create_serve_endpoint = AsyncMock(return_value=(Mock(), Mock()))
            with pytest.raises(RuntimeError, match="settings failed"):
                await NetworkConfigTab._attach_controller(tab, Mock(), 9011)
            ctrl = tab._bind_controller.call_args.args[2]
            assert all(task.done() for task in (
                ctrl.command_processing_task, ctrl.send_status_task, ctrl.send_pulse_task))
            sender.return_value.close.assert_called_once()
            assert tab.main_window.controller is None
    asyncio.run(check())
