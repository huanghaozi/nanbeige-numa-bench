#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
cc="${CC:-cc}"
dir="${BUILD:-build}"
mkdir -p "$dir"
base=(-std=gnu11 -O3 -fno-strict-aliasing -Wall -Wextra -Werror -pthread)
obj=()
part(){
    local name="$1" src="$2"
    shift 2
    "$cc" "${base[@]}" "$@" -c "src/$src.c" -o "$dir/$name.o"
    obj+=("$dir/$name.o")
}
arch="${ARCH:-$(uname -m)}"
if [[ $arch == aarch64 || $arch == arm64 ]]; then
    part dot dot -march=armv8.2-a+dotprod
    part sve dot -march=armv8.2-a+sve2 -DUSE_SVE
    part sv128 sv128 -march=armv8.2-a+sve2 -msve-vector-bits=128
    part mm mm -march=armv8.2-a+i8mm
    part sm mm -march=armv8.2-a+sve2+i8mm -DUSE_SVE -msve-vector-bits=128
    base+=(-march=armv8-a)
fi
part ref ref
part worker worker
"$cc" "${obj[@]}" -pthread -lm ${LDFLAGS:-} -o "$dir/probe"
