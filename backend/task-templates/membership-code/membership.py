"""Membership state of one member. Sample input for the lesson: test data, not real business code."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Membership:
    member_id: str
    valid_until: date

    def is_active(self, today: date) -> bool:
        """Active until the end of `valid_until`; expired from the next day on."""
        return today <= self.valid_until
