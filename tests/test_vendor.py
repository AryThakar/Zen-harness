# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The page's third-party libraries (web/vendor, from scripts/vendor_web.py): each file as it was checked out of its npm
package, nothing loaded from a CDN, and module scripts served as scripts."""

import hashlib
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from harness.api.app import Parts, create_app
from harness.model import ScriptedModel
from harness.rag.embed import HashEmbedder
from harness.store import Store

WEB = Path(__file__).resolve().parents[1] / "web"
VENDOR = WEB / "vendor"


def test_each_vendored_file_is_the_one_checked_out_of_its_package():
    record = json.loads((VENDOR / "VERSIONS.json").read_text(encoding="utf-8"))
    assert {"marked", "dompurify", "chartjs", "katex", "highlight", "mermaid", "pdfjs"} <= set(record)
    for folder, entry in record.items():
        assert entry["integrity"].startswith("sha512-") and "LICENSE" in entry["files"]
        for name, sha in entry["files"].items():
            assert hashlib.sha256((VENDOR / folder / name).read_bytes()).hexdigest() == sha, f"{folder}/{name} changed"


def test_the_page_loads_nothing_from_a_cdn():
    page = [WEB / "index.html", WEB / "app.css", *sorted((WEB / "js").glob("*.js"))]
    cdn = re.compile(r"https://(?:cdn\.jsdelivr\.net|cdnjs\.cloudflare\.com|unpkg\.com|esm\.sh)")
    assert not [p.name for p in page if cdn.search(p.read_text(encoding="utf-8"))]


def test_module_scripts_are_served_as_scripts(tmp_path):
    parts = Parts(Store(tmp_path / "data"), lambda cancel: ScriptedModel([]), HashEmbedder, checkpoints=tmp_path / "c.db")
    with TestClient(create_app(parts)) as client:
        for path in ("/static/vendor/pdfjs/pdf.min.mjs", "/static/js/app.js"):
            r = client.get(path)
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript"), path
