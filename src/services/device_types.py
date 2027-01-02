"""Shared DG-LAB App and BLE domain types, independent of a protocol SDK."""
from dataclasses import dataclass
from enum import IntEnum


class Channel(IntEnum):
    A = 1
    B = 2


class StrengthOperationType(IntEnum):
    DECREASE = 0
    INCREASE = 1
    SET_TO = 2


FeedbackButton = IntEnum("FeedbackButton",
                         {f"{ch}{n + 1}": i * 5 + n for i, ch in enumerate("AB") for n in range(5)})


@dataclass
class StrengthData:
    a: int
    b: int
    a_limit: int
    b_limit: int
