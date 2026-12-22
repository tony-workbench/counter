"""Build the online version: the same pages and the same Python program, run by Pyodide in the visitor's browser.

    python3 scripts/build_pages.py OUT_DIR [--base /counter] [--pyodide pyodide.tgz] [--tzdata tzdata.whl]

Without --pyodide it downloads the pinned Pyodide release from the npm registry and checks its digest. Without --tzdata
it downloads the pinned time zone database from PyPI and checks its digest: a browser has none that Python can read,
and the shop's hours need one.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = "314.0.8"
URL = f"https://registry.npmjs.org/pyodide/-/pyodide-{VERSION}.tgz"
FOLDER = f"pyodide-{VERSION}"   # a new release gets a new address, so a browser never mixes two
SHA512 = "74Wq1kXOC+CCEzAfxuRAO701nAcCMLjf8NrwvWpu8S41dVMXwXmLQ05dYB+F4e46AdnGo0oq7YHSVUpHsoarLQ=="
RUNTIME = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")
STARTS = ("pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")   # counted in the loading bar, with the program
TZ_VERSION = "2026.6"
TZ_URL = ("https://files.pythonhosted.org/packages/0a/66/9a06c2227fedfd4919f0eaaa8b94377d9730882a7e4f95823c9a331ab5e1/"
          f"tzdata-{TZ_VERSION}-py2.py3-none-any.whl")
TZ_SHA256 = "0a10eec6e13ef16b627fabed9a5f2ba61a62b1c67f327305f4e7e412a70b4aec"
HEAD = """<meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; base-uri 'none'; form-action 'none'">
"""

NOTICE = f"""Pyodide {VERSION}, unmodified, from {URL}
Licence: Mozilla Public License 2.0, https://www.mozilla.org/MPL/2.0/
Source: https://github.com/pyodide/pyodide/tree/{VERSION}
It contains CPython and its standard library, Python Software Foundation License: https://docs.python.org/3/license.html
"""
TZ_NOTICE = f"""program.zip holds the tzdata package {TZ_VERSION}, unmodified, from {TZ_URL}
Licence: Apache License 2.0, https://www.apache.org/licenses/LICENSE-2.0
It contains the IANA Time Zone Database, which is in the public domain: https://www.iana.org/time-zones
"""


def runtime(tgz: str | None) -> dict[str, bytes]:
    if tgz:
        data = Path(tgz).read_bytes()
    else:
        with urllib.request.urlopen(URL, timeout=120) as res:  # nosec B310 - fixed https address, digest checked below
            data = res.read()
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != SHA512:
        raise SystemExit(f"pyodide {VERSION}: the download does not match its pinned digest")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {n: tar.extractfile(f"package/{n}").read() for n in RUNTIME}


def zones(whl: str | None) -> dict[str, bytes]:
    """The files of the tzdata package, by their path in the program."""
    if whl:
        data = Path(whl).read_bytes()
    else:
        with urllib.request.urlopen(TZ_URL, timeout=120) as res:  # nosec B310 - fixed https address, digest checked below
            data = res.read()
    if hashlib.sha256(data).hexdigest() != TZ_SHA256:
        raise SystemExit(f"tzdata {TZ_VERSION}: the download does not match its pinned digest")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in sorted(z.namelist()) if n.startswith("tzdata/") and not n.endswith("/")}


def program_files() -> list[Path]:
    """What the program needs to answer: its code, the reference lists beside it, and the measurement files one page shows."""
    sys.path.insert(0, str(ROOT))
    try:
        from counter import REFERENCE_DATA
    finally:
        sys.path.pop(0)
    return sorted([*(ROOT / "counter").rglob("*.py"), *(ROOT / n for n in REFERENCE_DATA), *(ROOT / "evidence" / "purchase").glob("*.json")])


def program(tz: dict[str, bytes]) -> bytes:
    """The program and the time zone database as a zip, the same bytes for the same source. No test, evaluation or
    document is in it."""
    files = {p.relative_to(ROOT).as_posix(): p.read_bytes() for p in program_files()}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, data in [*files.items(), *tz.items()]:
            z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED, 9)
    return buf.getvalue()


def page(text: str, base: str, start_mb: str) -> str:
    text = re.sub(r'\b(href|src)="/(?!/)', rf'\1="{base}/', text)
    text = re.sub(r"<!-- local:start -->.*?<!-- local:end -->\n?", "", text, flags=re.S)
    text = re.sub(r"<!-- online:start\n(.*?)online:end -->\n?", r"\1", text, flags=re.S)
    text = text.replace("__START_MB__", start_mb)
    first = re.search(rf'<script src="{re.escape(base)}/', text)
    if text.count("<title>") != 1 or not first:
        raise SystemExit("a page has no title or loads no script")
    # browser.js comes before every script of the page: each of them reads the folder's name from it
    text = text[:first.start()] + f'<script src="{base}/engine/browser.js"></script>\n' + text[first.start():]
    text = text.replace("<title>", HEAD + "<title>", 1)
    return text.replace("</head>", f'<link rel="stylesheet" href="{base}/engine/engine.css">\n</head>', 1)


def build(out: Path, base: str, tgz: str | None, whl: str | None = None) -> None:
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty")
    files = runtime(tgz)
    zipped = program(zones(whl))
    total = len(zipped) + sum(len(files[n]) for n in STARTS)
    # what travels when the host compresses text and WebAssembly, as static hosts do; the two zip files travel as they are
    sent = len(zipped) + len(files["python_stdlib.zip"]) + sum(len(gzip.compress(files[n], 6)) for n in RUNTIME if n != "python_stdlib.zip")
    shutil.copytree(ROOT / "site", out, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".DS_Store"))
    for p in out.rglob("*.html"):
        p.write_text(page(p.read_text(encoding="utf-8"), base, f"{sent / 1e6:.0f}"), encoding="utf-8")
    engine = out / "engine"
    (engine / FOLDER).mkdir(parents=True)
    for name, data in files.items():
        (engine / FOLDER / name).write_bytes(data)
    (engine / FOLDER / "NOTICE.txt").write_text(NOTICE, encoding="utf-8")
    (engine / "NOTICE.txt").write_text(TZ_NOTICE, encoding="utf-8")
    shutil.copyfile(ROOT / "pages" / "engine.css", engine / "engine.css")
    (engine / "program.zip").write_bytes(zipped)
    for name, mark, value in (("browser.js", "__BASE__", base), ("worker.js", "__TOTAL_BYTES__", str(total))):
        text = (ROOT / "pages" / name).read_text(encoding="utf-8").replace("__PYODIDE__", FOLDER)
        if text.count(mark) != 1:
            raise SystemExit(f"pages/{name}: {mark} should appear once")
        (engine / name).write_text(text.replace(mark, value), encoding="utf-8")
    print(f"built {out}: {sum(1 for p in out.rglob('*') if p.is_file())} files for {base}/; the first page needs none of the program, "
          f"the first step after it downloads {sent / 1e6:.1f} MB compressed ({total / 1e6:.1f} MB unpacked)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--base", default="/counter")
    ap.add_argument("--pyodide", help="a pyodide npm tarball already downloaded")
    ap.add_argument("--tzdata", help="a tzdata wheel already downloaded")
    a = ap.parse_args()
    if a.base and not re.fullmatch(r"(/[A-Za-z0-9._-]+)+", a.base):
        sys.exit("--base must look like /name")
    build(a.out, a.base, a.pyodide, a.tzdata)
