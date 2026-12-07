"""面向目标项目的 .pulse 导入适配层。

把上游解析器产出的 List[PulseOperation] 包装成目标项目 PULSE_DATA 需要的
"波形数据列表"，并处理单次发送长度限制：
- 蓝牙侧 add_pulses 没有 BLE MTU 下的硬限制（dglab_bluetooth 以 100ms 一帧循环发送），
  但 websocket 模式沿用 pydglab_ws，单次下发过长会被 App 拒绝。
- 上游经验值：单次 add_pulses 超过约 100 个 PulseOperation 会失败（"压缩"/"节奏步伐"
  波形在 PULSE_DATA 中带注释"长波形容易超出单次发送的长度"，其长度为 21/26 步，
  以 *3/*5 重复后为 63-130 步）。
- 因此导入波形在发送前按 MAX_PULSES_PER_SEND 分块，由 controller 分批 clear+add。

这里的 split_for_send() 是唯一导出的发送辅助；导入器本身不做任何设备 I/O。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from pulse_file.pulse_file_parser import PulseFileParser
from pulse_file.pulse_file_models import PulseFileData, ParseResult
from pulse_file.type_aliases import PulseOperation

logger = logging.getLogger(__name__)

# 单次 add_pulses 的安全上限（对齐上游 *5/*3 经验值，略收紧以覆盖更长的小节）
MAX_PULSES_PER_SEND = 100

# 文件名/标题中允许保留的字符（其余替换为下划线），避免与配置 YAML 冲突
_SAFE_NAME_RE = re.compile(r"[^\w一-鿿-]+")


@dataclass
class ImportResult:
    """导入结果。

    success 为 True 时 name / operations 一定有效；
    errors / warnings 直接沿用上游 ParseError.message 文本。
    """

    success: bool
    name: str = ""
    operations: List[PulseOperation] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def duration_steps(self) -> int:
        """波形步数（每步 100ms）"""
        return len(self.operations)


def _sanitize_name(raw: str) -> str:
    """把文件名（或文件内标题）清洗成安全且可读的波形名"""
    stem = Path(raw).stem
    cleaned = _SAFE_NAME_RE.sub("_", stem).strip("_") or "imported"
    return cleaned


def split_for_send(operations: List[PulseOperation]) -> List[List[PulseOperation]]:
    """把任意长度的波形按单次发送上限分块。

    目标项目 dglab_controller.set_pulse_data / periodic_send_pulse_data 发送前
    调用此函数，逐块 clear_pulses + add_pulses 即可。
    """
    if not operations:
        return []
    return [operations[i:i + MAX_PULSES_PER_SEND]
            for i in range(0, len(operations), MAX_PULSES_PER_SEND)]


def import_pulse_file(file_path: str, name: Optional[str] = None) -> ImportResult:
    """解析 .pulse 文件并转换为 PULSE_DATA 兼容的波形操作列表。

    :param file_path: .pulse 文件路径
    :param name: 波形显示名；缺省取文件名（去扩展名）
    :return: ImportResult；失败时 success=False 并填 errors
    """
    parser = PulseFileParser()
    result: ParseResult = parser.parse_file(file_path)

    errors = [e.message for e in result.errors]
    warnings = [w.message for w in result.warnings]

    if not result.success or result.data is None:
        return ImportResult(success=False, name=name or "", errors=errors, warnings=warnings)

    data: PulseFileData = result.data
    try:
        operations: List[PulseOperation] = parser.convert_to_pulse_operations(
            data.header, data.sections
        )
    except Exception as exc:  # noqa: BLE001 - 转换阶段错误也要回报给调用方
        logger.exception("转换 .pulse 数据失败: %s", exc)
        return ImportResult(
            success=False, name=name or "", errors=[f"转换波形数据失败: {exc}"], warnings=warnings
        )

    if not operations:
        return ImportResult(
            success=False,
            name=name or "",
            errors=["文件中没有可用的小节数据（可能全部小节被禁用）"],
            warnings=warnings,
        )

    final_name = _sanitize_name(name or Path(file_path).stem)
    return ImportResult(
        success=True, name=final_name, operations=operations, errors=errors, warnings=warnings
    )


def dedupe_name(base_name: str, existing_names) -> str:
    """若 base_name 与已有波形重名，追加 -2、-3……直到可用"""
    existing = set(existing_names)
    if base_name not in existing:
        return base_name
    counter = 2
    while f"{base_name}-{counter}" in existing:
        counter += 1
    return f"{base_name}-{counter}"
