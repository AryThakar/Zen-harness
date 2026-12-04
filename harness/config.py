# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Settings, from the environment and the project's .env file (git-ignored: keys stay out of the repository).

The model's address and password are not here: they come from the Zen code the Kaggle notebook prints, saved in the
model settings file (harness/model/endpoint.py).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"


def load_env_file(path: Path = ENV_FILE) -> None:
    """NAME=value lines into the environment; a variable already set wins. Scripts the sandbox runs get a clean
    environment of their own, so they never see these."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = (part.strip() for part in line.removeprefix("export ").split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name and name not in os.environ:
            os.environ[name] = value


load_env_file()


@dataclass(frozen=True)
class Settings:
    data_dir: str = os.environ.get("ZEN_DATA_DIR", str(ROOT / "data" / "v2"))
    model_settings: str = os.environ.get("ZEN_MODEL_SETTINGS", str(ROOT / "model.env"))
    max_upload_mb: int = int(os.environ.get("ZEN_MAX_UPLOAD_MB", "100"))
    # The real browser for pages drawn by JavaScript (Playwright MCP); empty: no browser.
    playwright_mcp: str = os.environ.get("ASSISTANT_PLAYWRIGHT_MCP", "")
    browser_channel: str = os.environ.get("ASSISTANT_BROWSER", "msedge")
    assistant_name: str = os.environ.get("ASSISTANT_NAME", "Zen")
    user_name: str = os.environ.get("ASSISTANT_USER_NAME", "")


settings = Settings()
