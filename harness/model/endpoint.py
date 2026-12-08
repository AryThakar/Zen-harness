# SPDX-License-Identifier: Apache-2.0
"""The one model endpoint: the Kaggle notebook's address and password.

The notebook prints a Zen code - both in one line (``zen1.`` + base64 of "address\\npassword"), so it copies whole.
Behind the address, the notebook's router sends ``/embed/...`` to EmbeddingGemma and everything else to Qwen 4.
The pair is saved in the model settings file (git-ignored), changed from the app; a new Kaggle session has a new
address, so the user pastes its new code.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from pathlib import Path

import httpx2 as httpx  # the HTTP library the OpenAI SDK itself uses (its errors, its transports)

CODE_PREFIX = "zen1."
URL, PASSWORD = "KAGGLE_URL", "KAGGLE_PASSWORD"
EMBED = "/embed"  # the search model's place under the address


@dataclass(frozen=True)
class Endpoint:
    url: str  # the notebook's public address, without a trailing slash
    password: str

    @property
    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.password}"} if self.password else {}

    @property
    def embed_url(self) -> str:
        return self.url + EMBED


def parse_code(text: str) -> Endpoint | None:
    """The endpoint in a Zen code as the notebook printed it (a "Zen code:" label before it is fine), else None."""
    text = text.strip()
    if text[:8].lower() == "zen code":
        text = text[8:].lstrip(" :=")
    if not text.startswith(CODE_PREFIX):
        return None
    data = text[len(CODE_PREFIX):]
    try:
        url, password = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8").split("\n", 1)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    url = url.strip().rstrip("/")
    return Endpoint(url, password.strip()) if url.startswith(("http://", "https://")) else None


def make_code(endpoint: Endpoint) -> str:
    raw = f"{endpoint.url}\n{endpoint.password}".encode()
    return CODE_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def load(path: str | Path) -> Endpoint | None:
    """The saved endpoint, or None when none is saved yet."""
    values = _read(Path(path))
    url = values.get(URL, "").rstrip("/")
    return Endpoint(url, values.get(PASSWORD, "")) if url else None


def save(path: str | Path, endpoint: Endpoint) -> None:
    """The endpoint written in place; every other line of the file kept."""
    save_values(path, {URL: endpoint.url, PASSWORD: endpoint.password})


def save_values(path: str | Path, values: dict[str, str | None]) -> None:
    """Settings written in place (None: the setting taken out), every other line kept. A setting that is there only
    as a commented example ("# POLLINATIONS_KEY=") is filled in where it stands, under its explanation."""
    path = Path(path)
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        lines = ["# Zen's settings - saved from the app (Model settings)."]
    for name, value in values.items():
        at = next((i for i, line in enumerate(lines) if line.split("=", 1)[0].strip() == name), None)
        if at is None and value is not None:
            at = next((i for i, line in enumerate(lines) if line.lstrip("# ").split("=", 1)[0].strip() == name
                       and line.lstrip().startswith("#") and "=" in line), None)
        if value is None:
            if at is not None and not lines[at].lstrip().startswith("#"):
                del lines[at]
        elif at is None:
            lines.append(f"{name}={value}")
        else:
            lines[at] = f"{name}={value}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_value(path: str | Path, name: str) -> str:
    """One setting from the file ('' when it isn't set)."""
    return _read(Path(path)).get(name, "")


def check(endpoint: Endpoint, timeout: float = 20) -> tuple[bool, str]:
    """(ok, the model's name or why not). /props needs the password, so a wrong one is caught (/health alone
    would pass it)."""
    try:
        response = httpx.get(endpoint.url + "/props", headers=endpoint.headers, timeout=timeout)
    except httpx.HTTPError:
        return False, "Nothing answers at that address: is the notebook running, with this session's Zen code?"
    if response.status_code == 401:
        return False, "The password was refused: copy the Zen code again from the notebook's last cell."
    if response.status_code == 503:
        return False, "The notebook answers, but its model is still loading: try again in a minute."
    if response.status_code != 200:
        return False, f"The address answered HTTP {response.status_code}: is it this session's Zen code?"
    try:
        props = response.json()
    except ValueError:
        return False, "The address answered, but not as the notebook's model server."
    name = str(props.get("model_path") or "the model").replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".gguf")
    return True, name


def _read(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return {}
    values = {}
    for line in lines:
        name, sep, value = line.partition("=")
        if sep and not name.strip().startswith("#"):
            values[name.strip()] = value.strip()
    return values
