"""OSC 预设模板与实时地址捕获存储

提供：
1. 常用 VRChat OSC 预设模板（PCS 触碰、DG-LAB 默认、常用动骨/触碰）一键导入；
2. 轻量级有界 OSCLiveCaptureStore，用于在运行中实时记录 VRChat 发来的 OSC 地址与最新值，
   便于用户在 OSC 参数配置页直接勾选添加而无需手打路径。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List


OSC_PRESET_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "pcs",
        "title_key": "osc_tab.preset_pcs",
        "entries": [
            {
                "address": "/avatar/parameters/pcs/contact/proximity",
                "channels": {"A": True, "B": True},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 5,
                "curve": "linear",
            },
            {
                "address": "/avatar/parameters/pcs/contact/enterPass",
                "channels": {"A": True, "B": False},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 0,
                "curve": "threshold",
            },
            {
                "address": "/avatar/parameters/pcs/contact/velocity-in",
                "channels": {"A": True, "B": False},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 5,
                "curve": "ease_out",
            },
            {
                "address": "/avatar/parameters/pcs/contact/velocity-out",
                "channels": {"A": False, "B": True},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 5,
                "curve": "ease_out",
            },
            {
                "address": "/avatar/parameters/pcs/contact/velocity-smash",
                "channels": {"A": True, "B": True},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 10,
                "curve": "ease_in",
            },
        ],
    },
    {
        "id": "dglab_default",
        "title_key": "osc_tab.preset_dglab_default",
        "entries": [
            {
                "address": "/avatar/parameters/DG-LAB/UpperLeg_L",
                "channels": {"A": True, "B": False},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 0,
                "curve": "linear",
            },
            {
                "address": "/avatar/parameters/DG-LAB/UpperLeg_R",
                "channels": {"A": False, "B": True},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 0,
                "curve": "linear",
            },
            {
                "address": "/avatar/parameters/DG-LAB/Tail_Stretch",
                "channels": {"A": False, "B": False},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 0,
                "curve": "linear",
            },
        ],
    },
    {
        "id": "common_physbones",
        "title_key": "osc_tab.preset_common_physbones",
        "entries": [
            {
                "address": "/avatar/parameters/Headpat",
                "channels": {"A": True, "B": False},
                "mapping_ranges": {"A": {"min": 0, "max": 60}, "B": {"min": 0, "max": 60}},
                "deadzone": 5,
                "curve": "ease_out",
            },
            {
                "address": "/avatar/parameters/Tail_Stretch",
                "channels": {"A": True, "B": False},
                "mapping_ranges": {"A": {"min": 0, "max": 100}, "B": {"min": 0, "max": 100}},
                "deadzone": 5,
                "curve": "linear",
            },
            {
                "address": "/avatar/parameters/Ear_L_Stretch",
                "channels": {"A": True, "B": False},
                "mapping_ranges": {"A": {"min": 0, "max": 80}, "B": {"min": 0, "max": 80}},
                "deadzone": 5,
                "curve": "linear",
            },
            {
                "address": "/avatar/parameters/Ear_R_Stretch",
                "channels": {"A": False, "B": True},
                "mapping_ranges": {"A": {"min": 0, "max": 80}, "B": {"min": 0, "max": 80}},
                "deadzone": 5,
                "curve": "linear",
            },
        ],
    },
]


def get_preset_by_id(preset_id: str) -> Dict[str, Any] | None:
    for preset in OSC_PRESET_TEMPLATES:
        if preset["id"] == preset_id:
            return preset
    return None


class OSCLiveCaptureStore:
    """线程安全的有界 OSC 实时地址捕获存储"""

    def __init__(self, max_entries: int = 300) -> None:
        self._max_entries = max(10, int(max_entries))
        self._lock = threading.Lock()
        self._entries: Dict[str, Dict[str, Any]] = {}

    def record(self, address: str, args: Any = ()) -> None:
        """记录一条收到的 OSC 地址及其最新值"""
        if not address or not isinstance(address, str):
            return
        now = time.time()
        if isinstance(args, (list, tuple)):
            value_repr = self._format_value(args[0] if len(args) == 1 else list(args))
        else:
            value_repr = self._format_value(args)

        with self._lock:
            existing = self._entries.get(address)
            if existing is not None:
                existing["value"] = value_repr
                existing["count"] += 1
                existing["last_seen"] = now
            else:
                if len(self._entries) >= self._max_entries:
                    oldest_key = min(self._entries, key=lambda k: self._entries[k]["last_seen"])
                    self._entries.pop(oldest_key, None)
                self._entries[address] = {
                    "address": address,
                    "value": value_repr,
                    "count": 1,
                    "last_seen": now,
                }

    @staticmethod
    def _format_value(val: Any) -> str:
        if isinstance(val, float):
            return f"{val:.3f}"
        if isinstance(val, bool):
            return "True" if val else "False"
        return str(val)

    def snapshot(self, filter_text: str = "") -> List[Dict[str, Any]]:
        """返回按最近活跃时间倒序排列的快照列表"""
        needle = (filter_text or "").strip().lower()
        with self._lock:
            items = list(self._entries.values())
        if needle:
            items = [it for it in items if needle in it["address"].lower()]
        items.sort(key=lambda it: it["last_seen"], reverse=True)
        return [dict(it) for it in items]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
