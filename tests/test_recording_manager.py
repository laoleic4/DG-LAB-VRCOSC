"""波形录制与回放管理器单元测试"""

import asyncio
import os
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication
from services.device_types import Channel

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from controller_recording import ControllerPlaybackHandler
from gui.recording_tab import RecordingTab
from recording import (
    ChannelSnapshot,
    DGRFileManager,
    PlaybackMode,
    PlaybackState,
    RecordingMetadata,
    RecordingSession,
    RecordingSnapshot,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_sample_session(frames: int = 5) -> RecordingSession:
    meta = RecordingMetadata(session_id="test_sess", start_time=datetime.now())
    snaps = [
        RecordingSnapshot(
            channels={
                Channel.A: ChannelSnapshot(
                    pulse_operation=((10, 10, 10, 10), (50, 50, 50, 50)),
                    current_strength=20 + i,
                )
            }
        )
        for i in range(frames)
    ]
    return RecordingSession(metadata=meta, snapshots=snaps)


def test_recording_tab_library_list_rename_delete(qapp, tmp_path):
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir()
    mgr = DGRFileManager()
    sample_path = rec_dir / "demo.dgr"
    asyncio.run(mgr.save_recording(_make_sample_session(6), str(sample_path)))

    mw = SimpleNamespace(controller=None, emergency_latched=False)
    tab = RecordingTab(mw, recordings_dir=rec_dir)

    assert tab.file_table.rowCount() == 1
    assert tab.file_table.item(0, 0).text() == "demo.dgr"
    assert tab.file_table.item(0, 2).text() == "6"

    # 重命名
    renamed = tab.rename_file(sample_path, "renamed_demo")
    assert renamed is not None and renamed.name == "renamed_demo.dgr"
    assert tab.file_table.item(0, 0).text() == "renamed_demo.dgr"

    # 删除
    tab.file_table.selectRow(0)
    tab.delete_selected_file()
    assert tab.file_table.rowCount() == 0
    assert not renamed.exists()


def test_playback_handler_respects_emergency_stop_and_reports_progress():
    sent = []

    class FakeClient:
        async def clear_pulses(self, channel):
            sent.append(("clear", channel))

        async def add_pulses(self, channel, *ops):
            sent.append(("add", channel, ops))

    controller = SimpleNamespace(
        client=FakeClient(),
        emergency_active=False,
        channel_states={Channel.A: {"current_strength": 0, "target_strength": 0}},
    )
    handler = ControllerPlaybackHandler(controller)
    progress_events = []
    handler.set_progress_changed_callback(lambda cur, tot, pct: progress_events.append((cur, tot)))

    async def _run():
        await handler.load_session(_make_sample_session(4))
        handler.set_playback_mode(PlaybackMode.ONCE)
        assert await handler.start_playback()
        await asyncio.sleep(0.15)
        controller.emergency_active = True
        await asyncio.sleep(0.15)
        assert handler.get_playback_state() == PlaybackState.IDLE

    asyncio.run(_run())
    assert len(progress_events) >= 1
    assert len(sent) >= 2
