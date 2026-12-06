# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The page's third-party libraries, kept in web/vendor/ instead of loaded from public CDNs at run time.

    .venv/Scripts/python.exe -I scripts/vendor_web.py

Why: a script from a CDN runs inside the app - DOMPurify, which cleans every model reply, among them - so a CDN that
served a changed file would run code here; and the desktop app should open without them. Each library comes from its
official npm package: the package's tarball is checked against the SHA-512 the npm registry publishes for that
version before anything in it is used, and only the files named below are taken out of it (with the package's
licence). web/vendor/VERSIONS.json records each package's version and checksum and each file's SHA-256 - the tests
check the files against it, so a changed file is caught.

To update a library: change its version here, run this again, run the tests, look at the page.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[1]
VENDOR = REPO / "web" / "vendor"
REGISTRY = "https://registry.npmjs.org"
AGENT = "zen-harness-vendor/1.0"
LICENCES = ("LICENSE", "LICENSE.md", "LICENSE.txt", "license", "LICENCE")

# folder -> (npm package, version, {file in the package: where it goes under the folder})
PACKAGES = {
    "marked": ("marked", "15.0.12", {"marked.min.js": "marked.min.js"}),
    "dompurify": ("dompurify", "3.4.16", {"dist/purify.min.js": "purify.min.js"}),
    "chartjs": ("chart.js", "4.5.1", {"dist/chart.umd.js": "chart.umd.js"}),
    "katex": ("katex", "0.16.47", {"dist/katex.min.js": "katex.min.js", "dist/katex.min.css": "katex.min.css",
                                   "dist/fonts/*.woff2": "fonts/"}),
    "highlight": ("@highlightjs/cdn-assets", "11.9.0", {"highlight.min.js": "highlight.min.js"}),
    "mermaid": ("mermaid", "11.17.2", {"dist/mermaid.min.js": "mermaid.min.js"}),
    "pdfjs": ("pdfjs-dist", "4.10.38", {"build/pdf.min.mjs": "pdf.min.mjs",
                                        "build/pdf.worker.min.mjs": "pdf.worker.min.mjs"}),
}


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=120) as r:
        return r.read()


def tarball(package: str, version: str) -> tuple[bytes, str]:
    """The package's tarball, checked against the registry's published SHA-512 for this version."""
    meta = json.loads(fetch(f"{REGISTRY}/{package.replace('/', '%2F')}/{version}"))
    integrity = meta["dist"]["integrity"]
    algorithm, expected = integrity.split("-", 1)
    if algorithm != "sha512":
        sys.exit(f"{package}@{version}: the registry gives {algorithm}, not sha512")
    data = fetch(meta["dist"]["tarball"])
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != expected:
        sys.exit(f"{package}@{version}: the tarball does not match the registry's checksum - nothing was written")
    return data, integrity


def take(data: bytes, wanted: dict[str, str], folder: Path) -> dict[str, str]:
    """The named files (a '*' in the last part: each match, into the named folder) and the licence, read member by
    member - never extracted whole, so no path in the archive can write outside the folder. Returns {file: sha256}."""
    out: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = {PurePosixPath(m.name).relative_to("package").as_posix(): m for m in tar.getmembers()
                   if m.isfile() and m.name.startswith("package/")}
        picks: list[tuple[str, str]] = []
        for source, target in wanted.items():
            if "*" in source:
                matches = [name for name in members if PurePosixPath(name).match(source)]
                if not matches:
                    sys.exit(f"nothing in the package matches {source}")
                picks += [(name, target + PurePosixPath(name).name) for name in sorted(matches)]
            elif source in members:
                picks.append((source, target))
            else:
                sys.exit(f"the package has no {source}")
        licence = next((name for name in LICENCES if name in members), None)
        if licence is None:
            sys.exit("the package has no licence file")
        picks.append((licence, "LICENSE"))
        for source, target in picks:
            path = folder / target
            path.parent.mkdir(parents=True, exist_ok=True)
            body = tar.extractfile(members[source]).read()
            path.write_bytes(body)
            out[target] = hashlib.sha256(body).hexdigest()
    return out


def main() -> None:
    record = {}
    staging = VENDOR.with_name("vendor.new")
    shutil.rmtree(staging, ignore_errors=True)
    for folder, (package, version, wanted) in PACKAGES.items():
        data, integrity = tarball(package, version)
        files = take(data, wanted, staging / folder)
        record[folder] = {"package": package, "version": version, "integrity": integrity, "files": files}
        print(f"{package}@{version}: checksum ok, {len(files)} files")
    (staging / "VERSIONS.json").write_bytes((json.dumps(record, indent=1) + "\n").encode("utf-8"))  # LF, as the repo
    shutil.rmtree(VENDOR, ignore_errors=True)  # only once every package checked out
    staging.rename(VENDOR)
    print(f"written {VENDOR}")


if __name__ == "__main__":
    main()
