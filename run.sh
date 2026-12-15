#!/bin/sh
set -eu
root=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
if ! command -v python3 >/dev/null 2>&1; then
  echo 'Python 3.8+ required (standard library only).' >&2
  exit 2
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,8) else "Python 3.8+ required")'
if [ ! -x "$root/build/probe" ]; then
  echo 'Missing executable. Extract the Linux AArch64 release tarball or run bash build.sh first.' >&2
  exit 2
fi
if [ -f "$root/FILES.sha256" ] && command -v sha256sum >/dev/null 2>&1; then
  (cd "$root" && sha256sum -c FILES.sha256 >/dev/null) || { echo 'Package integrity check failed' >&2; exit 2; }
fi
exec python3 -B "$root/suite.py" "$@"
