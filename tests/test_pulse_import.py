"""pulse_file 导入功能单元测试。

覆盖：
- .pulse 文件解析（四种频率模式、速度倍率、禁用小节）
- PULSE_DATA 注册/注销（register_imported_pulse / unregister_imported_pulse / is_imported_pulse）
- 发送分块 split_for_send
- 重名处理 dedupe_name
- 控制器分块发送逻辑（mock client）
"""
import asyncio
import os
import sys
import tempfile

import pytest

from pulse_data import (
    PULSE_NAME, PULSE_DATA, BUILTIN_PULSE_COUNT,
    register_imported_pulse, unregister_imported_pulse, is_imported_pulse,
)
from pulse_file.importer import import_pulse_file, split_for_send, dedupe_name

# 测试用 .pulse 内容
SAMPLE_FIXED = "Dungeonlab+pulse:0,1,0=30,30,20,1,1/80-1,60-1,40-1,20-1"
SAMPLE_FIXED_TWO_SECTIONS = "Dungeonlab+pulse:0,1,0=30,30,20,1,1/80-1,60-1,40-1,20-1+section+50,10,30,1,1/100-1,100-1,100-1,100-1"
SAMPLE_GRADIENT = "Dungeonlab+pulse:0,1,0=30,60,30,2,1/80-1,60-1,40-1,20-1"
SAMPLE_SPEED2 = "Dungeonlab+pulse:0,2,0=30,30,10,1,1/80-1,60-1,40-1,20-1"
SAMPLE_DISABLED = "Dungeonlab+pulse:0,1,0=30,30,20,1,0/80-1,60-1,40-1,20-1+section+50,10,30,1,1/100-1,100-1,100-1,100-1"
SAMPLE_BAD = "not a pulse file"


def _write_pulse(tmp_path, content, name="t.pulse"):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return str(p)


@pytest.fixture
def cleanup_registered():
    """测试后清理注册的导入波形"""
    before_names = list(PULSE_NAME)
    before_len = len(PULSE_NAME)
    yield
    # 移除所有超出初始长度的项
    while len(PULSE_NAME) > before_len:
        unregister_imported_pulse(len(PULSE_NAME) - 1)
    assert PULSE_NAME == before_names


# ---------- 解析器 ----------

def test_import_fixed_mode(tmp_path):
    r = import_pulse_file(_write_pulse(tmp_path, SAMPLE_FIXED))
    assert r.success, r.errors
    assert r.duration_steps == 21
    assert r.operations[0] == ((40, 40, 40, 40), (80, 0, 0, 0))


def test_import_two_sections(tmp_path):
    r = import_pulse_file(_write_pulse(tmp_path, SAMPLE_FIXED_TWO_SECTIONS))
    assert r.success, r.errors
    assert r.duration_steps == 52


def test_import_section_gradient(tmp_path):
    r = import_pulse_file(_write_pulse(tmp_path, SAMPLE_GRADIENT))
    assert r.success, r.errors
    assert r.duration_steps == 31


def test_import_speed_multiplier_2(tmp_path):
    r = import_pulse_file(_write_pulse(tmp_path, SAMPLE_SPEED2))
    assert r.success, r.errors
    # 速度倍率 2：每数据项 0.5 个操作 → 数据量减半
    assert r.duration_steps == 11


def test_import_disabled_section_skipped(tmp_path):
    r = import_pulse_file(_write_pulse(tmp_path, SAMPLE_DISABLED))
    assert r.success, r.errors
    assert r.duration_steps == 31


def test_import_invalid_file(tmp_path):
    r = import_pulse_file(_write_pulse(tmp_path, SAMPLE_BAD))
    assert not r.success
    assert r.errors


def test_import_missing_file():
    r = import_pulse_file(os.path.join(tempfile.gettempdir(), "no_such_file_xyz.pulse"))
    assert not r.success
    assert r.errors


def test_import_name_sanitized(tmp_path):
    r = import_pulse_file(_write_pulse(tmp_path, SAMPLE_FIXED, name="my 波形!.pulse"))
    assert r.success
    assert r.name == "my_波形"


# ---------- 注册 / 注销 ----------

def test_register_and_unregister(cleanup_registered):
    ops = [((10, 10, 10, 10), (50, 50, 50, 50))] * 10
    idx = register_imported_pulse("test_wave", ops)
    assert idx == BUILTIN_PULSE_COUNT
    assert PULSE_NAME[idx] == "test_wave"
    assert PULSE_DATA["test_wave"] == ops
    assert is_imported_pulse(idx)
    assert not is_imported_pulse(0)

    name = unregister_imported_pulse(idx)
    assert name == "test_wave"
    assert "test_wave" not in PULSE_DATA
    assert len(PULSE_NAME) == BUILTIN_PULSE_COUNT


def test_register_duplicate_rejected(cleanup_registered):
    ops = [((10, 10, 10, 10), (0, 0, 0, 0))]
    register_imported_pulse("dup_wave", ops)
    with pytest.raises(ValueError):
        register_imported_pulse("dup_wave", ops)


def test_unregister_builtin_rejected():
    with pytest.raises(IndexError):
        unregister_imported_pulse(0)


# ---------- 分块 / 重名 ----------

def test_split_for_send_chunks():
    ops = [((10, 10, 10, 10), (0, 0, 0, 0))] * 250
    chunks = split_for_send(ops)
    assert [len(c) for c in chunks] == [100, 100, 50]
    assert chunks[0][0] == ops[0] and chunks[-1][-1] == ops[-1]


def test_split_for_send_empty():
    assert split_for_send([]) == []


def test_dedupe_name():
    assert dedupe_name("x", []) == "x"
    assert dedupe_name("x", ["x"]) == "x-2"
    assert dedupe_name("x", ["x", "x-2", "x-3"]) == "x-4"


# ---------- 控制器分块发送 ----------

class _FakeClient:
    def __init__(self):
        self.added = []
        self.cleared = []

    async def clear_pulses(self, channel):
        self.cleared.append(channel)

    async def add_pulses(self, channel, *pulses):
        self.added.extend(pulses)


def test_controller_sends_imported_pulse_in_chunks(cleanup_registered):
    from services.device_types import Channel
    from dglab_controller import DGLabController

    ops = [((10, 10, 10, 10), (50, 50, 50, 50))] * 250
    idx = register_imported_pulse("chunk_wave", ops)

    client = _FakeClient()

    async def run():
        controller = DGLabController(client, None, ui_callback=None)
        controller.last_strength = None
        # 阻止后台任务干扰
        controller.send_status_task.cancel()
        controller.send_pulse_task.cancel()
        controller.command_processing_task.cancel()
        await controller.set_pulse_data(None, Channel.A, idx)

    asyncio.run(run())

    # 250 步应分 3 块全部发出，且 clear 只调用一次
    assert len(client.added) == 250
    assert client.added == ops
    assert len(client.cleared) == 1


# ---------- 波形分享码 ----------

class TestWaveformShareCodec:
    """分享码编解码与上游互操作"""

    OPS = [((10, 10, 10, 10), (50, 50, 50, 50)), ((20, 20, 20, 20), (60, 60, 60, 60))]

    def test_roundtrip(self):
        from waveform_share_codec import WaveformShareCodec
        code = WaveformShareCodec.encode_pulse("rt", self.OPS)
        assert code.startswith("DGLAB-PULSE-V1|rt|")
        parsed = WaveformShareCodec.decode_share_code(code)
        assert parsed.validation.is_valid, parsed.validation.errors
        assert parsed.pulse_data.name == "rt"
        rt_ops = [(tuple(f), tuple(s)) for f, s in parsed.pulse_data.data]
        assert rt_ops == self.OPS

    def test_tampered_hash_rejected(self):
        from waveform_share_codec import WaveformShareCodec
        code = WaveformShareCodec.encode_pulse("t", self.OPS)
        bad = code[:-2] + ("00" if code.endswith("ff") else "ff")
        parsed = WaveformShareCodec.decode_share_code(bad)
        assert not parsed.validation.is_valid
        assert any("校验失败" in e or "完整性" in e for e in parsed.validation.errors)

    def test_wrong_prefix_rejected(self):
        from waveform_share_codec import WaveformShareCodec
        code = WaveformShareCodec.encode_pulse("t", self.OPS)
        wrong = code.replace("DGLAB-PULSE-V1", "DGLAB-PULSE-V9", 1)
        parsed = WaveformShareCodec.decode_share_code(wrong)
        assert not parsed.validation.is_valid

    def test_garbage_rejected(self):
        from waveform_share_codec import WaveformShareCodec
        parsed = WaveformShareCodec.decode_share_code("garbage")
        assert not parsed.validation.is_valid

    def test_encode_rejects_bad_shape(self):
        from waveform_share_codec import WaveformShareCodec
        with pytest.raises(ValueError):
            WaveformShareCodec.encode_pulse("bad", [((10, 10, 10), (0, 0, 0, 0))])

    def test_interop_with_upstream_format(self):
        """目标编码能被上游格式约定解开（手工构造上游 pydantic 产物同构 JSON）"""
        import base64, hashlib, json
        from waveform_share_codec import WaveformShareCodec

        # 按上游 WaveformShareData 模型的字段顺序手写 JSON
        payload = {
            "version": "1.0",
            "name": "upstream_like",
            "data": [[[10, 10, 10, 10], [50, 50, 50, 50]]],
            "metadata": {
                "created": "2026-12-07T15:00:00.000000Z",
                "steps": 1,
                "duration_ms": 100,
                "max_intensity": 50,
                "max_frequency": 10,
            },
        }
        j = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        b64 = base64.b64encode(j.encode("utf-8")).decode("ascii")
        h = hashlib.sha256(b64.encode("ascii")).hexdigest()
        manual = f"DGLAB-PULSE-V1|upstream_like|{b64}|{h}"

        parsed = WaveformShareCodec.decode_share_code(manual)
        assert parsed.validation.is_valid, parsed.validation.errors
        assert parsed.pulse_data.name == "upstream_like"
        assert [(tuple(f), tuple(s)) for f, s in parsed.pulse_data.data] == [((10, 10, 10, 10), (50, 50, 50, 50))]
