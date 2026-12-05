# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The model: one endpoint (Kaggle), one client per chat's stop button (OpenAI SDK), thinking levels chosen by the user."""

from .client import (Cancelled, ContextTooLong, ModelClient, ModelError, ModelUnavailable, Reply, ToolCall, Usage,
                     estimate_tokens, wire)
from .endpoint import Endpoint, check, load, make_code, parse_code, save
from .levels import DEFAULT, Level
from .scripted import ScriptedModel, call

__all__ = ["Cancelled", "ContextTooLong", "DEFAULT", "Endpoint", "Level", "ModelClient", "ModelError",
           "ModelUnavailable", "Reply", "ScriptedModel", "ToolCall", "Usage", "call", "check", "estimate_tokens",
           "load", "make_code", "parse_code", "save", "wire"]
