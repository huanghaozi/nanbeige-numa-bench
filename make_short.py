"""Build a standalone, offline launcher and pin the existing limited release."""

import ast
from hashlib import sha256
from pathlib import Path

from shortcuts import PACK, SHA

BASE = Path(__file__).resolve().parent
OUT = BASE / "dist"


def build():
    OUT.mkdir(exist_ok=True)
    checks = (BASE / "nb_check.py").read_text(encoding="utf8")
    helpers = checks.split("\ndef display(", 1)[0]
    entry = (BASE / "shortcuts.py").read_text(encoding="utf8")
    imports = [
        node
        for node in ast.parse(entry).body
        if isinstance(node, ast.ImportFrom) and node.module == "nb_check"
    ]
    assert len(imports) == 1
    part = imports[0]
    lines = entry.splitlines()
    source = helpers + "\n" + "\n".join(lines[: part.lineno - 1] + lines[part.end_lineno :]) + "\n"
    source = source.replace(
        '"""Read-only Linux snapshot. Standalone, bounded reads, no command or benchmark execution."""',
        '"""Offline Linux diagnostics. No arguments = read only. Tests require an explicit option and a pinned archive."""',
    )
    compile(source, "n.py", "exec")
    (OUT / "n.py").write_bytes(source.encode("utf8"))
    raw = (OUT / (PACK + ".tar.gz")).read_bytes()
    if sha256(raw).hexdigest() != SHA:
        raise ValueError("Provide the original v1.1.0 release tarball in dist/ (do not rebuild it)")
    (OUT / "t.tgz").write_bytes(raw)
    checksum = "".join(f"{sha256((OUT / n).read_bytes()).hexdigest()}  {n}\n" for n in ("n.py", "t.tgz"))
    (OUT / "SHA256SUMS").write_bytes(checksum.encode("ascii"))
    print(checksum, end="")


if __name__ == "__main__":
    build()
