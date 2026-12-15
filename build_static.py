"""Cross-build the standalone AArch64 Linux/musl binary with Zig 0.14.1."""

import subprocess as sp
import sys
from pathlib import Path


def main():
    zig = sys.argv[1] if len(sys.argv) > 1 else "zig"
    root = Path(__file__).resolve().parent
    (root / "build").mkdir(exist_ok=True)

    def call(args):
        sp.run(
            [
                zig,
                "cc",
                "-target",
                "aarch64-linux-musl",
                "-O3",
                "-g0",
                "-std=gnu11",
                "-fno-strict-aliasing",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-pthread",
            ]
            + args,
            cwd=root,
            check=True,
        )

    files = [
        ("dot", "dot", "+v8_2a+dotprod"),
        ("sve", "dot", "+v8_2a+sve2 -DUSE_SVE"),
        ("sv128", "sv128", "+v8_2a+sve2 -msve-vector-bits=128"),
        ("mm", "mm", "+v8_2a+i8mm"),
        ("sm", "mm", "+v8_2a+sve2+i8mm -msve-vector-bits=128 -DUSE_SVE"),
        ("ref", "ref", ""),
        ("worker", "worker", ""),
    ]
    objs = []
    for name, src, flags in files:
        obj = f"build/{name}.o"
        call(("-mcpu=generic" + flags).split() + ["-c", "src/" + src + ".c", "-o", obj])
        objs.append(obj)
    call(objs + ["-static", "-s", "-lm", "-o", "build/probe"])


if __name__ == "__main__":
    main()
