"""Remove the build machine's home path from a release bundle, then check it is gone.

    python scripts/scrub_bundle.py dist/Peek.app           scrub, then check
    python scripts/scrub_bundle.py dist/Peek.app --check   check only

Compiled Python files carry the path they were compiled from (co_filename), and the
standard library's _sysconfigdata records where the build's Python lives. Both can
sit loose in the bundle or inside its compressed python3xx.zip, where a plain grep
cannot see them. Every such string has the home folder replaced with "~"; nothing
in Peek reads them at runtime (they show up only in tracebacks and sysconfig).

The check scans every file, and every member of every zip, for the home path and
exits 1 when it finds one. Run it with the bundle's own Python version (the build
venv), since .pyc files are rewritten with that marshal format.
"""

from __future__ import annotations

import marshal
import os
import sys
import tempfile
import types
import zipfile
from pathlib import Path

HOME = os.path.expanduser("~").rstrip("/")
NEEDLE = (HOME + "/").encode()
HEADER = 16  # .pyc header: magic, flags, source mtime/hash, source size


def _fix(value):
    if isinstance(value, str):
        return value.replace(HOME, "~")
    if isinstance(value, tuple):
        return tuple(_fix(v) for v in value)
    if isinstance(value, frozenset):
        return frozenset(_fix(v) for v in value)
    if isinstance(value, types.CodeType):
        return value.replace(
            co_filename=_fix(value.co_filename), co_consts=tuple(_fix(c) for c in value.co_consts)
        )
    return value


def scrub_pyc(data: bytes) -> bytes:
    return data[:HEADER] + marshal.dumps(_fix(marshal.loads(data[HEADER:])))


def scrub_zip(path: Path) -> int:
    with zipfile.ZipFile(path) as z:
        members = [(info, z.read(info)) for info in z.infolist()]
    changed = 0
    out = []
    for info, data in members:
        if info.filename.endswith(".pyc") and NEEDLE in data:
            data = scrub_pyc(data)
            changed += 1
        out.append((info, data))
    if changed:
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".zip")
        os.close(fd)
        with zipfile.ZipFile(tmp, "w") as z:
            for info, data in out:
                z.writestr(info, data, compress_type=info.compress_type)
        os.replace(tmp, path)
    return changed


def scrub(app: Path) -> int:
    changed = 0
    for path in sorted(app.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix == ".pyc":
            data = path.read_bytes()
            if NEEDLE in data:
                path.write_bytes(scrub_pyc(data))
                changed += 1
        elif path.suffix == ".zip":
            changed += scrub_zip(path)
    return changed


def leftovers(app: Path) -> list[str]:
    found = []
    for path in sorted(app.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if NEEDLE in data:
            found.append(str(path.relative_to(app)))
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as z:
                found += [
                    f"{path.relative_to(app)}:{info.filename}"
                    for info in z.infolist()
                    if NEEDLE in z.read(info)
                ]
    return found


def main(argv: list[str]) -> int:
    app = Path(argv[0])
    if "--check" not in argv:
        print(f"    scrubbed the home path from {scrub(app)} compiled file(s)")
    found = leftovers(app)
    for name in found:
        print(f"scrub_bundle: the home path is still in {name}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
