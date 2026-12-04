# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Thinking levels: the user's choice (the dropdown in the message box), never the system's.

Qwen 4's chat template takes ``reasoning_effort`` (low, high, xhigh, off) with ``enable_thinking``. llama-server adds
``enable_thinking=true`` by itself, and the template refuses a mix (true with "off", false with anything else), so
both are always sent together. Thinking is always on in v2: the user picks how much.
"""

from __future__ import annotations

from enum import Enum


class Level(str, Enum):
    LOW = "low"
    HIGH = "high"
    MAX = "max"

    @classmethod
    def parse(cls, value: str | Level | None, default: Level | None = None) -> Level:
        if isinstance(value, Level):
            return value
        try:
            return cls(str(value).lower())
        except ValueError:
            return default or cls.LOW

    @property
    def effort(self) -> str:
        """Qwen 4's own word for the level."""
        return {"low": "low", "high": "high", "max": "xhigh"}[self.value]


DEFAULT = Level.LOW


def template_kwargs(level: Level) -> dict:
    return {"enable_thinking": True, "reasoning_effort": level.effort}


# Qwen 4's model card, thinking mode (measured on Kaggle with these: tools, vision and maths right at every level).
SAMPLING = {"temperature": 1.0, "top_p": 0.95, "presence_penalty": 0.0}
SAMPLING_EXTRA = {"top_k": 20, "min_p": 0.0}  # llama.cpp's own fields, sent in extra_body
