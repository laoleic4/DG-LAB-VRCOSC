"""
ecliptica_log_watcher.py - VRChat Ecliptica 日志解析与实时监听

实时追踪 VRChat 最新 output_log_*.txt，提取本地玩家的承伤、阵亡、Boss 战/阶段、
Boss 仇恨锁定(ownership)、关卡/大厅/休整/观战切换以及输出统计，供 EclipticaTab 联动脉冲输出。

安全原则：
- 启动监听时仅从日志末尾开始响应实时事件，绝不重放历史承伤或阵亡日志。
- 初始定位仅轻量扫描房间、本地玩家名与当前局内阶段，用于准确识别上下文与过滤大厅伤害。
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from rushdown_log_watcher import DEFAULT_VRCHAT_LOG_DIR, find_latest_vrchat_log

logger = logging.getLogger(__name__)

# VRChat 标准行提取：匹配 `... -  <message>` 或退回到整行
_RE_LOG_MSG = re.compile(r"^\d{4}\.\d{2}\.\d{2}\s+\d{2}:\d{2}:\d{2}\s+\w+\s+-\s+(.*)$")
_RE_ENTERING_ROOM = re.compile(r"\[Behaviour\]\s+Entering Room:\s*(.+)$")
_RE_AUTH_PLAYER = re.compile(r"User Authenticated:\s*(.+?)\s+\(usr_[^)]+\)\s*$")
_RE_DAMAGE_TAKEN = re.compile(
    r"damage has been taken:\s*(\d+)(?:\s*,\s*from source:\s*(.*))?$", re.IGNORECASE
)
_RE_DAMAGE_DEALT = re.compile(
    r"^Dealing\s+(\d+)\s+(STRIKE|NON-STRIKE)\s+damage\b"
)
_RE_STAGE = re.compile(
    r"^ECLIPTICA - now in stage:\s*(.+?)\s+on phase:\s*([0-9]+(?:\.[0-9]+)?)\s+as class:\s*(.+)$"
)
_RE_BOSS_FIGHT = re.compile(
    r"^ECLIPTICA - now fighting boss:\s*(.+?)(?:\(Clone\))?\s+on phase:\s*(.+)$"
)
_RE_BOSS_DEAD = re.compile(
    r"^Boss\s+(.+?)\s+dead,\s*personal damage dealt:"
)
_RE_OWNERSHIP = re.compile(
    r"^ownership of\s+(.+?)\s+transferred to\s+(.+)$"
)

# 多阶段最终 Boss 的终结形态（与开源社区日志协议保持一致）
FINAL_BOSS_NAMES = frozenset({"JimBringerPhase3", "GilgameshPhase3"})


@dataclass
class EclipticaEvent:
    """从 VRChat 日志解析出的结构化 Ecliptica 事件"""

    kind: str
    # world_enter, world_leave, auth_player, stage, intermission, lobby,
    # boss_fight, boss_dead, damage_taken, damage_dealt, ownership, death, spectator
    data: Dict[str, Any] = field(default_factory=dict)


def is_ecliptica_room(room_name: str) -> bool:
    """判断房间名是否属于 Ecliptica 地图"""
    return "ecliptica" in (room_name or "").lower()


def _extract_message(raw_line: str) -> str:
    stripped = raw_line.strip()
    if not stripped:
        return ""
    m = _RE_LOG_MSG.match(stripped)
    return m.group(1).strip() if m else stripped


def _normalize_stage_name(name: str) -> str:
    cleaned = (name or "").strip()
    if cleaned.startswith("Stage_"):
        return cleaned[6:]
    return cleaned


def parse_ecliptica_line(line: str) -> Optional[EclipticaEvent]:
    """
    解析单行 VRChat 日志，若命中关心的 Ecliptica 事件则返回 EclipticaEvent，否则返回 None。
    """
    if not line:
        return None
    msg = _extract_message(line)
    if not msg:
        return None

    # 1. 房间进出与本地玩家认证
    if msg.startswith("[Behaviour] Entering Room:"):
        m = _RE_ENTERING_ROOM.search(msg)
        if m:
            room_name = m.group(1).strip()
            return EclipticaEvent(
                kind="world_enter",
                data={"room": room_name, "is_ecliptica": is_ecliptica_room(room_name)},
            )
        return None

    if msg == "[Behaviour] OnLeftRoom" or msg.startswith("VRCApplication: HandleApplicationQuit"):
        return EclipticaEvent(kind="world_leave", data={})

    if msg.startswith("User Authenticated:"):
        m = _RE_AUTH_PLAYER.match(msg)
        if m:
            return EclipticaEvent(kind="auth_player", data={"player": m.group(1).strip()})
        return None

    # 2. 本地玩家阵亡
    if msg == "Local controller dead, switching off.":
        return EclipticaEvent(kind="death", data={})

    # 3. 承伤（核心触发源）
    if "damage has been taken:" in msg:
        m = _RE_DAMAGE_TAKEN.search(msg)
        if m:
            amount = int(m.group(1))
            if amount <= 0:
                return None
            source = (m.group(2) or "").strip() or "unknown"
            return EclipticaEvent(
                kind="damage_taken",
                data={"amount": amount, "source": source},
            )
        return None

    # 4. 自身输出（用于状态展示）
    if msg.startswith("Dealing ") and "damage" in msg:
        m = _RE_DAMAGE_DEALT.match(msg)
        if m:
            amount = int(m.group(1))
            if amount > 0:
                return EclipticaEvent(
                    kind="damage_dealt",
                    data={"amount": amount, "is_strike": m.group(2) == "STRIKE"},
                )
        return None

    # 5. ECLIPTICA 阶段 / Boss / 大厅 / 休整状态
    if msg.startswith("ECLIPTICA - now "):
        if msg.startswith("ECLIPTICA - now in stage:"):
            m = _RE_STAGE.match(msg)
            if m:
                return EclipticaEvent(
                    kind="stage",
                    data={
                        "stage": _normalize_stage_name(m.group(1)),
                        "phase": m.group(2).strip(),
                        "player_class": m.group(3).strip(),
                    },
                )
            return None

        if msg.startswith("ECLIPTICA - now fighting boss:"):
            m = _RE_BOSS_FIGHT.match(msg)
            if m:
                return EclipticaEvent(
                    kind="boss_fight",
                    data={
                        "boss": m.group(1).strip(),
                        "phase": m.group(2).strip(),
                    },
                )
            return None

        if msg.startswith("ECLIPTICA - now in intermission"):
            return EclipticaEvent(kind="intermission", data={})

        if msg.startswith("ECLIPTICA - now in lobby"):
            return EclipticaEvent(kind="lobby", data={})

        return None

    # 6. Boss 击杀
    if msg.startswith("Boss ") and "dead, personal damage dealt:" in msg:
        m = _RE_BOSS_DEAD.match(msg)
        if m:
            boss_name = m.group(1).strip()
            return EclipticaEvent(
                kind="boss_dead",
                data={
                    "boss": boss_name,
                    "is_final": boss_name in FINAL_BOSS_NAMES,
                },
            )
        return None

    # 7. 所有权转移（Boss 点名 / Aggro）
    if msg.startswith("ownership of ") and " transferred to " in msg:
        m = _RE_OWNERSHIP.match(msg)
        if m:
            obj_name = m.group(1).strip()
            player_name = m.group(2).strip()
            if obj_name and player_name:
                return EclipticaEvent(
                    kind="ownership",
                    data={"object": obj_name, "player": player_name},
                )
        return None

    # 8. 观战模式（保留游戏原始拼写）
    if msg.startswith("specytaty imput") or msg.startswith("new specatator"):
        return EclipticaEvent(kind="spectator", data={})

    return None


def scan_ecliptica_context(log_path: str) -> Dict[str, Any]:
    """
    轻量扫描日志，获取当前房间、本地玩家名与局内状态。
    绝不返回或重放任何历史承伤、死亡或 Boss 点名事件。
    """
    room = ""
    player = ""
    mode = "idle"  # idle | lobby | intermission | stage | boss | spectator
    stage = ""
    player_class = ""
    boss = ""
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                ev = parse_ecliptica_line(line)
                if ev is None:
                    continue
                if ev.kind == "world_enter":
                    room = ev.data["room"]
                    mode = "lobby" if ev.data["is_ecliptica"] else "idle"
                    stage = ""
                    boss = ""
                elif ev.kind == "world_leave":
                    room = ""
                    mode = "idle"
                    stage = ""
                    boss = ""
                elif ev.kind == "auth_player":
                    player = ev.data["player"]
                elif ev.kind == "stage":
                    mode = "stage"
                    stage = ev.data["stage"]
                    player_class = ev.data["player_class"]
                    boss = ""
                elif ev.kind == "boss_fight":
                    mode = "boss"
                    boss = ev.data["boss"]
                elif ev.kind == "boss_dead":
                    if ev.data.get("is_final") or ev.data.get("boss") == boss:
                        boss = ""
                        if mode == "boss":
                            mode = "lobby" if ev.data.get("is_final") else "stage"
                elif ev.kind == "intermission":
                    mode = "intermission"
                    boss = ""
                elif ev.kind == "lobby":
                    mode = "lobby"
                    stage = ""
                    boss = ""
                elif ev.kind == "spectator":
                    mode = "spectator"
                    boss = ""
    except OSError as e:
        logger.warning(f"扫描 Ecliptica VRChat 日志上下文失败: {e}")

    return {
        "room": room,
        "is_ecliptica": is_ecliptica_room(room),
        "player": player,
        "mode": mode,
        "stage": stage,
        "player_class": player_class,
        "boss": boss,
    }


class EclipticaLogWatcher(QObject):
    """
    基于 QTimer 的轻量 Ecliptica VRChat 日志实时追踪器。
    每 100ms 增量读取新行，并定期检查 VRChat 是否生成了更新的日志文件。
    """

    event_received = Signal(object)    # EclipticaEvent
    context_updated = Signal(dict)     # {"room", "is_ecliptica", "player", "mode", "stage", "player_class", "boss", "log_path"}
    status_changed = Signal(str, str)  # (state_code, detail)

    def __init__(
        self,
        log_dir: str = DEFAULT_VRCHAT_LOG_DIR,
        poll_interval_ms: int = 100,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self.log_dir = log_dir
        self._poll_interval_ms = max(50, int(poll_interval_ms))
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._poll_ticks = 0

        self._running = False
        self._current_log_path: Optional[str] = None
        self._file_pos: int = 0
        self._line_buffer: str = ""

        self.local_player: str = ""
        self.current_room: str = ""
        self.in_ecliptica: bool = False

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def current_log_path(self) -> Optional[str]:
        return self._current_log_path

    def start(self):
        if self._running:
            return
        self._running = True
        self._poll_ticks = 0
        self._attach_latest_log(initial=True)
        self._timer.start(self._poll_interval_ms)

    def stop(self):
        self._running = False
        self._timer.stop()
        self._current_log_path = None
        self._file_pos = 0
        self._line_buffer = ""
        self.status_changed.emit("stopped", "")

    def _attach_latest_log(self, initial: bool = False):
        latest = find_latest_vrchat_log(self.log_dir)
        if not latest:
            self._current_log_path = None
            self._file_pos = 0
            self._line_buffer = ""
            self.status_changed.emit("waiting", self.log_dir)
            return

        if latest == self._current_log_path and not initial:
            return

        self._current_log_path = latest
        self._line_buffer = ""
        ctx = scan_ecliptica_context(latest)
        self.current_room = ctx["room"]
        self.in_ecliptica = ctx["is_ecliptica"]
        if ctx["player"]:
            self.local_player = ctx["player"]

        # 跳到文件末尾，仅响应之后的实时事件，绝不回放历史伤害
        try:
            self._file_pos = os.path.getsize(latest)
        except OSError:
            self._file_pos = 0

        ctx["log_path"] = latest
        self.context_updated.emit(ctx)
        self._emit_watching_status()
        logger.info(
            f"Ecliptica 日志监听已附着: {os.path.basename(latest)} "
            f"(房间={self.current_room or '未知'}, in_ecliptica={self.in_ecliptica}, "
            f"玩家={self.local_player or '未知'})"
        )

    def _emit_watching_status(self):
        if not self._running:
            return
        if self.in_ecliptica:
            self.status_changed.emit("watching_active", self.current_room)
        else:
            self.status_changed.emit("watching_idle", self.current_room)

    def _poll(self):
        if not self._running:
            return
        self._poll_ticks += 1

        # 每 2 秒检查一次是否生成了新的日志文件（VRChat 重启）
        if self._current_log_path is None or self._poll_ticks % 20 == 0:
            latest = find_latest_vrchat_log(self.log_dir)
            if latest and latest != self._current_log_path:
                self._attach_latest_log(initial=False)
                return
            if not latest:
                if self._current_log_path is not None:
                    self._current_log_path = None
                    self.status_changed.emit("waiting", self.log_dir)
                return

        path = self._current_log_path
        if not path:
            return

        try:
            size = os.path.getsize(path)
            if size < self._file_pos:
                self._file_pos = 0
                self._line_buffer = ""
            if size == self._file_pos:
                return

            with open(path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(self._file_pos)
                chunk = f.read()
                self._file_pos = f.tell()
        except OSError as e:
            logger.debug(f"读取 VRChat 日志失败: {e}")
            return

        if not chunk:
            return

        data = self._line_buffer + chunk
        lines = data.splitlines(keepends=True)
        if lines and not lines[-1].endswith(("\n", "\r")):
            self._line_buffer = lines.pop()
        else:
            self._line_buffer = ""

        for raw_line in lines:
            event = parse_ecliptica_line(raw_line)
            if event is None:
                continue
            if event.kind == "world_enter":
                self.current_room = event.data["room"]
                self.in_ecliptica = event.data["is_ecliptica"]
                self._emit_watching_status()
            elif event.kind == "world_leave":
                self.current_room = ""
                self.in_ecliptica = False
                self._emit_watching_status()
            elif event.kind == "auth_player":
                self.local_player = event.data["player"]
            elif not self.in_ecliptica and event.kind in (
                "stage", "boss_fight", "boss_dead", "intermission", "lobby",
            ):
                # 兜底：若收到明确的 ECLIPTICA 日志则自动激活
                self.in_ecliptica = True
                self._emit_watching_status()
            self.event_received.emit(event)
