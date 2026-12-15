#!/bin/sh
set -eu
exec python3 -B - "$@" <<'PY'
from pathlib import Path
import os,sys
base=Path(os.environ.get("NB_OUT","/storage/tmp"))
where=sorted((d for d in base.glob("nb-n2-*") if d.is_dir() and not d.is_symlink() and (d/"01.txt").is_file()),key=lambda d:(d/"01.txt").stat().st_mtime_ns)
if not where:sys.exit("No report found in "+str(base)+" (set NB_OUT if using a custom directory)")
folder=where[-1]
print(folder)
for item in sys.argv[1:] or ['01']:
    if not (item.isdigit() and 1<=int(item)<=7):sys.exit("Use 01 ... 07")
    p=folder/("%02d.txt"%int(item))
    if p.is_file():print(p.read_text(encoding='utf8'))
    else:print("Page not available:",item)
PY
