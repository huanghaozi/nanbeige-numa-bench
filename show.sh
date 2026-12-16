#!/bin/sh
set -eu
root=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
exec python3 -B - "$root" "$@" <<'PY'
import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import nb_check
base=Path(os.environ.get("NB_OUT","/storage/tmp"))
folder=nb_check.latest(base)
if not folder:sys.exit("No report found. Check NB_OUT.")
print(folder)
for item in sys.argv[2:] or ['01']:
    if not (item.isdigit() and 1<=int(item)<=5):sys.exit("Use 01 ... 05")
    p=folder/("%02d.txt"%int(item))
    if p.is_file() and not p.is_symlink():print(nb_check.read(p,32768))
    else:print("No page saved. Use sh run.sh inspect for the last action.")
PY
