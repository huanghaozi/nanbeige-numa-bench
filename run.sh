#!/bin/sh
set -eu
root=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
if ! command -v python3 >/dev/null 2>&1; then
  echo 'Python 3.8+ required (standard library only).' >&2
  exit 2
fi
case "${1:-inspect}" in
  inspect|quick|deep)
    case "${1:-inspect}" in quick|deep) echo 'Legacy load tests disabled. Inspect only.' ;; esac
    if [ "$#" -le 1 ]; then exec python3 -B "$root/nb_check.py"; fi
    shift
    exec python3 -B "$root/suite.py" inspect "$@"
    ;;
  lite|smoke) ;;
  -h|--help) exec python3 -B "$root/suite.py" -h ;;
  *) echo 'Use sh run.sh [inspect|smoke|lite] [options]' >&2; exit 2 ;;
esac
if [ -f "$root/FILES.sha256" ] && command -v sha256sum >/dev/null 2>&1; then
  (cd "$root" && sha256sum -c FILES.sha256 >/dev/null) || { echo 'Package integrity check failed' >&2; exit 2; }
fi
exec python3 -B "$root/suite.py" "$@"
