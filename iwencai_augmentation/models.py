from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SlotMatch:
    slot_type: str
    value: str
    normalized_value: str
    start: int
    end: int
