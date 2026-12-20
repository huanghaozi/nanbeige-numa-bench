"""Create the offline archive with an explicit public-file allowlist. Does not publish."""

import gzip
import hashlib
import io
import tarfile
from pathlib import Path

root = Path(__file__).resolve().parent
dest = root / "dist"
dest.mkdir(exist_ok=True)
# Keep the pinned 1.1.0 archive intact when building the local development tree.
name = "nanbeige-numa-dev-linux-aarch64"
files = [
    "README.md",
    "run.sh",
    "show.sh",
    "build.sh",
    "suite.py",
    "nb_check.py",
    "report.py",
    "build_static.py",
    "release.py",
    "src/kern.h",
    "src/ref.c",
    "src/dot.c",
    "src/mm.c",
    "src/sv128.c",
    "src/worker.c",
    "tests/check.py",
    "build/probe",
]
payload = {key: (root / key).read_bytes() for key in files}
exe = payload["build/probe"]
if not (
    exe[:4] == b"\x7fELF" and exe[18:20] == b"\xb7\x00" and b"ld-linux" not in exe and b"ld-musl" not in exe
):
    raise ValueError("Need static AArch64 executable")
for path, data in payload.items():
    if any(s in data for s in (b":\\Users\\", b"/mnt/" + b"host/", b"/" + b"home/", b"gh" + b"p_", b"github_" + b"pat_")):
        raise ValueError(f"Unexpected private build path in {path}")
digest = lambda data: hashlib.sha256(data).hexdigest()
payload["FILES.sha256"] = "".join(f"{digest(data)}  {key}\n" for key, data in payload.items()).encode()
archive = dest / (name + ".tar.gz")
with archive.open("wb") as data:
    with gzip.GzipFile(filename="", fileobj=data, mode="wb", mtime=0) as gz:
        with tarfile.open(mode="w", fileobj=gz, format=tarfile.USTAR_FORMAT) as t:
            for key, data in payload.items():
                obj = tarfile.TarInfo(name + "/" + key)
                obj.size = len(data)
                obj.mode = 0o755 if key == "build/probe" or key.endswith(".sh") else 0o644
                t.addfile(obj, io.BytesIO(data))
checksum = f"{digest(archive.read_bytes())}  {archive.name}\n"
(dest / (archive.name + ".sha256")).write_bytes(checksum.encode())
print(checksum, end="")
