"""
rushdown_log_watcher.py - VRChat RUSHDOWN ([GiboKF]) 日志解析与实时监听

实时追踪 VRChat 最新 output_log_*.txt，提取本地玩家的受击、死亡、复活、治疗、
被 Boss 扑倒(ride)、波次切换以及房间切换事件，供 RushdownTab 联动脉冲输出。

安全原则：
- 启动监听时仅从日志末尾开始响应实时事件，绝不重放历史伤害/死亡日志。
- 初始定位仅轻量扫描最近房间名与本地玩家名，用于准确识别上下文。
"""

from __future__ import annotations

import glob
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from PySide6.QtCore import QObject, QTimer, Signal

logger = logging.getLogger(__name__)

# VRChat 默认日志目录
DEFAULT_VRCHAT_LOG_DIR = os.path.join(
    os.path.expanduser("~"), "AppData", "LocalLow", "VRChat", "VRChat"
)

# 房间进入行（匹配 VRChat 标准日志格式）
_RE_ENTERING_ROOM = re.compile(r"\[Behaviour\]\s+Entering Room:\s*(.+)$")

# 关键字段正则（仅在通过快速前缀筛选后执行）
_RE_KV = re.compile(r"(\w+)=([^\s]+)")

# 屏蔽高频无关子前缀，O(1) 跳过 95%+ 日志行
_IGNORED_PREFIXES = (
    "perf ",
    "audio ",
    "cardfx",
    "zsound",
    "remote ",
    "net ",
    "vr ",
    "gun ",
    "hit sum",
    "pickup ",
    "pick ",
    "econ ",
    "hud ",
    "ach ",
    "learn ",
    "board ",
    "npc ",
    "bighit",
    "gren ",
    "sum s5",
    "plr team",
    "plr embed",
    "plr flags",
    "plr slot",
    "plr unslot",
    "plr hp.",
    "boss plenum",
    "boss ride",
    "lab4 judge",
    "snd18 ",
    "hap ",
    "rank ",
    "rx ",
    "zt ",
    "aura ",
    "spec ",
    "music ",
    "lift ",
    "move ",
    "slowmo ",
    "drop ",
    "pw ",
    "zcue ",
    "proc ",
    "kf8c ",
)


@dataclass
class RushdownEvent:
    """从 VRChat 日志解析出的结构化 RUSHDOWN 事件"""
    kind: str  # world_enter, player_join, hit, death, revive, heal, ride, wave
    data: Dict[str, Any] = field(default_factory=dict)


def _parse_float(value: Optional[str], default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def _parse_int(value: Optional[str], default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(float(value))
    except (ValueError, TypeError):
        return default


def _extract_kv(text: str) -> Dict[str, str]:
    return {m.group(1): m.group(2) for m in _RE_KV.finditer(text)}


def is_rushdown_room(room_name: str) -> bool:
    """判断房间名是否属于 RUSHDOWN 地图"""
    return "rushdown" in (room_name or "").lower()


def parse_rushdown_line(
    line: str, local_player: Optional[str] = None
) -> Optional[RushdownEvent]:
    """
    解析单行 VRChat 日志，若命中关心的 RUSHDOWN 事件则返回 RushdownEvent，否则返回 None。
    """
    if not line:
        return None

    # 1. 房间切换
    if "[Behaviour] Entering Room:" in line:
        m = _RE_ENTERING_ROOM.search(line.strip())
        if m:
            room_name = m.group(1).strip()
            return RushdownEvent(
                kind="world_enter",
                data={"room": room_name, "is_rushdown": is_rushdown_room(room_name)},
            )
        return None

    # 2. 仅处理 [GiboKF] 日志
    idx = line.find("[GiboKF] ")
    if idx == -1:
        return None

    body = line[idx + 9:].strip()
    if not body or body.startswith(_IGNORED_PREFIXES):
        return None

    # 3. 本地玩家受击总入口: lab4 hit dmg=22.8 absorbed=0 hp=36.3 armor=0 yaw=-14 src=fire ...
    if body.startswith("lab4 hit "):
        kv = _extract_kv(body)
        dmg = _parse_float(kv.get("dmg"))
        if dmg <= 0:
            return None
        return RushdownEvent(
            kind="hit",
            data={
                "dmg": dmg,
                "absorbed": _parse_float(kv.get("absorbed")),
                "hp": _parse_float(kv.get("hp")),
                "armor": _parse_float(kv.get("armor")),
                "yaw": _parse_float(kv.get("yaw")) if "yaw" in kv else None,
                "src": kv.get("src", "unknown"),
                "fallback": False,
            },
        )

    # 4. 本地玩家死亡瞬间: lab4 death pose=4 ...（忽略后续的 move to gallery）
    if body.startswith("lab4 death "):
        if "pose=" in body:
            kv = _extract_kv(body)
            return RushdownEvent(
                kind="death",
                data={"pose": _parse_int(kv.get("pose"))},
            )
        return None

    # 5. 极少数一击致死兜底（hp=0 时可能不触发 lab4 hit）
    if body.startswith("zab1 hit "):
        kv = _extract_kv(body)
        hp = _parse_float(kv.get("hp"), default=1.0)
        if hp <= 0:
            dmg = _parse_float(kv.get("took") or kv.get("dmg"))
            if dmg > 0:
                return RushdownEvent(
                    kind="hit",
                    data={
                        "dmg": dmg,
                        "absorbed": 0.0,
                        "hp": 0.0,
                        "armor": 0.0,
                        "yaw": None,
                        "src": "ability",
                        "fallback": True,
                    },
                )
        return None

    if body.startswith("remnant hit "):
        kv = _extract_kv(body)
        hp1 = _parse_float(kv.get("hp1"), default=1.0)
        if hp1 <= 0:
            hp0 = _parse_float(kv.get("hp0"), default=0.0)
            dmg = max(0.0, hp0 - hp1)
            if dmg > 0:
                return RushdownEvent(
                    kind="hit",
                    data={
                        "dmg": dmg,
                        "absorbed": 0.0,
                        "hp": 0.0,
                        "armor": _parse_float(kv.get("arm")),
                        "yaw": None,
                        "src": kv.get("kind", "boss"),
                        "fallback": True,
                    },
                )
        return None

    # 6. 本地玩家身份识别: plr me.join ... name=laoleic4
    if body.startswith("plr me.join "):
        kv = _extract_kv(body)
        name = kv.get("name")
        if name:
            return RushdownEvent(
                kind="player_join",
                data={"name": name, "wave": _parse_int(kv.get("w"))},
            )
        return None

    # 7. 本地玩家复活: plr revive ... name=laoleic4 hp=...
    if body.startswith("plr revive "):
        kv = _extract_kv(body)
        name = kv.get("name")
        if local_player and name and name != local_player:
            return None
        return RushdownEvent(
            kind="revive",
            data={
                "name": name or "",
                "hp": _parse_float(kv.get("hp")),
                "deaths": _parse_int(kv.get("deaths")),
            },
        )

    # 8. 本地玩家受到治疗: plr heal.in ... from=Traumland add=20.0 hp=92
    if body.startswith("plr heal.in "):
        kv = _extract_kv(body)
        add = _parse_float(kv.get("add"))
        if add > 0:
            return RushdownEvent(
                kind="heal",
                data={
                    "add": add,
                    "hp": _parse_float(kv.get("hp")),
                    "from": kv.get("from", ""),
                },
            )
        return None

    # 9. 被 Boss 扑倒/啃咬: ride me ev=on / ev=off / ev=bite dmg=6.7 hp=113
    if body.startswith("ride me "):
        kv = _extract_kv(body)
        ev = kv.get("ev")
        if ev in ("on", "off", "bite"):
            return RushdownEvent(
                kind="ride",
                data={
                    "ev": ev,
                    "dmg": _parse_float(kv.get("dmg")),
                    "hp": _parse_float(kv.get("hp")) if "hp" in kv and "/" not in kv["hp"] else None,
                },
            )
        return None

    # 10. 波次与对局阶段: wave.start / wave.end / boss.start / supply / run.start / run.end / lobby
    if body.startswith("game wave.start "):
        kv = _extract_kv(body)
        return RushdownEvent(
            kind="wave",
            data={"state": "start", "wave": _parse_int(kv.get("w")), "boss": False},
        )

    if body.startswith("game wave.end "):
        kv = _extract_kv(body)
        return RushdownEvent(
            kind="wave",
            data={"state": "end", "wave": _parse_int(kv.get("w")), "boss": False},
        )

    if body.startswith("game boss.start "):
        kv = _extract_kv(body)
        return RushdownEvent(
            kind="wave",
            data={"state": "boss", "wave": _parse_int(kv.get("w")), "boss": True},
        )

    if body.startswith("game supply "):
        kv = _extract_kv(body)
        return RushdownEvent(
            kind="wave",
            data={"state": "supply", "wave": _parse_int(kv.get("w")), "boss": False},
        )

    if body.startswith("game run.start "):
        kv = _extract_kv(body)
        return RushdownEvent(
            kind="wave",
            data={"state": "run_start", "wave": _parse_int(kv.get("w"), default=1), "boss": False},
        )

    if body.startswith(("game run.end ", "game lobby ")):
        return RushdownEvent(
            kind="wave",
            data={"state": "run_end", "wave": 0, "boss": False},
        )

    # 11. 重击命中: plr hit.big ... zed=Z10 atk=chainsawStab dmg=48.5 ... hp=0
    if body.startswith("plr hit.big "):
        kv = _extract_kv(body)
        return RushdownEvent(
            kind="big_hit",
            data={
                "zed": kv.get("zed", ""),
                "atk": kv.get("atk", ""),
                "dmg": _parse_float(kv.get("dmg")),
                "hp": _parse_float(kv.get("hp")) if "hp" in kv else None,
            },
        )

    # 12. 近战弹反成功: blk parry how=box z=44 t=Z06 w=W101 ...
    if body.startswith("blk parry "):
        kv = _extract_kv(body)
        return RushdownEvent(
            kind="parry",
            data={"zed": kv.get("t", ""), "weapon": kv.get("w", "")},
        )

    # 13. 普通僵尸抓取开始/结束: lab4 grab start / lab4 grab end
    if body.startswith("lab4 grab start"):
        kv = _extract_kv(body)
        return RushdownEvent(kind="grab", data={"active": True, "hold": _parse_float(kv.get("hold"))})

    if body.startswith(("lab4 grab end", "lab4 grab out")):
        return RushdownEvent(kind="grab", data={"active": False})

    # 14. 新局开始血量重置: lab4 run start hp=100
    if body.startswith("lab4 run start"):
        kv = _extract_kv(body)
        return RushdownEvent(kind="run_hp", data={"hp": _parse_float(kv.get("hp"), default=100.0)})

    # 15. 队友倒地: lab4 teammate down slot=0 ...
    if body.startswith("lab4 teammate down"):
        kv = _extract_kv(body)
        return RushdownEvent(kind="teammate_down", data={"slot": _parse_int(kv.get("slot"), default=-1)})

    # 16. 手雷近距耳鸣: gren2 ear ring gap=15
    if body.startswith("gren2 ear ring"):
        return RushdownEvent(kind="ear_ring", data={})

    return None


def find_latest_vrchat_log(log_dir: str = DEFAULT_VRCHAT_LOG_DIR) -> Optional[str]:
    """返回目录中最新修改的 VRChat output_log_*.txt 路径，不存在时返回 None"""
    if not log_dir or not os.path.isdir(log_dir):
        return None
    pattern = os.path.join(log_dir, "output_log_*.txt")
    candidates = glob.glob(pattern)
    if not candidates:
        return None
    try:
        return max(candidates, key=os.path.getmtime)
    except OSError:
        return None


def scan_log_context(log_path: str) -> Dict[str, Any]:
    """
    轻量扫描日志中的房间切换和 plr me.join，获取当前房间名、是否在 RUSHDOWN 以及本地玩家名。
    不会返回任何历史伤害或死亡事件。
    """
    room = ""
    player = ""
    wave = 0
    is_boss = False
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if "[Behaviour] Entering Room:" in line:
                    m = _RE_ENTERING_ROOM.search(line.strip())
                    if m:
                        room = m.group(1).strip()
                        wave = 0
                        is_boss = False
                elif "[GiboKF] plr me.join " in line:
                    kv = _extract_kv(line.split("[GiboKF] plr me.join ", 1)[1])
                    if kv.get("name"):
                        player = kv["name"]
                    if kv.get("w"):
                        wave = _parse_int(kv.get("w"))
                elif "[GiboKF] game " in line:
                    body = line.split("[GiboKF] ", 1)[1]
                    if body.startswith(("game wave.start ", "game wave.end ", "game supply ", "game run.start ")):
                        kv = _extract_kv(body)
                        if kv.get("w"):
                            wave = _parse_int(kv.get("w"))
                        is_boss = False
                    elif body.startswith("game boss.start "):
                        kv = _extract_kv(body)
                        if kv.get("w"):
                            wave = _parse_int(kv.get("w"))
                        is_boss = True
                    elif body.startswith(("game run.end ", "game lobby ")):
                        wave = 0
                        is_boss = False
    except OSError as e:
        logger.warning(f"扫描 VRChat 日志上下文失败: {e}")
    return {
        "room": room,
        "is_rushdown": is_rushdown_room(room),
        "player": player,
        "wave": wave,
        "is_boss": is_boss,
    }


class RushdownLogWatcher(QObject):
    """
    基于 QTimer 的轻量 VRChat 日志实时追踪器。
    每 100ms 增量读取新行，并定期检查 VRChat 是否生成了更新的日志文件。
    """

    event_received = Signal(object)       # RushdownEvent
    context_updated = Signal(dict)        # {"room", "is_rushdown", "player", "wave", "log_path"}
    status_changed = Signal(str, str)     # (state_code, detail)
    # state_code: "stopped" | "waiting" | "watching_idle" | "watching_active" | "error"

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
        self.in_rushdown: bool = False
        self.current_wave: int = 0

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
        ctx = scan_log_context(latest)
        self.current_room = ctx["room"]
        self.in_rushdown = ctx["is_rushdown"]
        if ctx["player"]:
            self.local_player = ctx["player"]
        self.current_wave = ctx["wave"]

        # 跳到文件末尾，仅响应之后的实时事件，绝不回放历史伤害
        try:
            self._file_pos = os.path.getsize(latest)
        except OSError:
            self._file_pos = 0

        ctx["log_path"] = latest
        self.context_updated.emit(ctx)
        self._emit_watching_status()
        logger.info(
            f"RUSHDOWN 日志监听已附着: {os.path.basename(latest)} "
            f"(房间={self.current_room or '未知'}, in_rushdown={self.in_rushdown}, "
            f"玩家={self.local_player or '未知'})"
        )

    def _emit_watching_status(self):
        if not self._running:
            return
        if self.in_rushdown:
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
                # 文件被截断或轮转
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
            event = parse_rushdown_line(raw_line, local_player=self.local_player or None)
            if event is None:
                continue
            if event.kind == "world_enter":
                self.current_room = event.data["room"]
                self.in_rushdown = event.data["is_rushdown"]
                self._emit_watching_status()
            elif event.kind == "player_join":
                self.local_player = event.data["name"]
                if event.data.get("wave"):
                    self.current_wave = event.data["wave"]
                if not self.in_rushdown:
                    # 收到 [GiboKF] 事件即可确认在 RUSHDOWN
                    self.in_rushdown = True
                    self._emit_watching_status()
            elif event.kind == "wave":
                self.current_wave = event.data.get("wave", self.current_wave)
            elif not self.in_rushdown and event.kind in (
                "hit", "big_hit", "death", "heal", "ride", "grab", "parry", "run_hp",
            ):
                # 兜底：若用户先开了软件后切房日志未抓到，收到 [GiboKF] 实战事件自动激活
                self.in_rushdown = True
                self._emit_watching_status()
            self.event_received.emit(event)
