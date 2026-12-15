"""Locate the supported Q4_0 tensors in a local little-endian GGUF. No tokenizers or imports."""

import os
import struct


def offsets(path):
    f = path.open("rb")
    size = os.fstat(f.fileno()).st_size

    def require(ok):
        if not ok:
            raise ValueError("Unsupported or incomplete GGUF header")

    def get(fmt):
        return struct.unpack("<" + fmt, f.read(struct.calcsize("<" + fmt)))[0]

    def skip(n):
        require(0 <= n <= size - f.tell())
        f.seek(n, 1)

    def string():
        n = get("Q")
        require(n <= 4096)
        return f.read(n).decode("utf-8")

    def discard(typ, n=1):
        if typ == 8:
            for _ in range(n):
                skip(get("Q"))
        elif typ == 9:
            require(n == 1)
            t = get("I")
            length = get("Q")
            require(t != 9 and length <= 100000000)
            discard(t, length)
        else:
            require(typ in [0, 1, 2, 3, 4, 5, 6, 7, 10, 11, 12])
            skip([1, 1, 2, 2, 4, 4, 4, 1, 0, 0, 8, 8, 8][typ] * n)

    with f:
        require(f.read(4) == b"GGUF" and get("I") in (2, 3))
        n, kv = get("Q"), get("Q")
        require(max(n, kv) <= 1000000)
        align = 32
        for _ in range(kv):
            k, t = string(), get("I")
            if k == "general.alignment":
                require(t == 4)
                align = get("I")
                require(0 < align <= 65536 and align & (align - 1) == 0)
            else:
                discard(t)
        found = {}
        for _ in range(n):
            key = string()
            dims = get("I")
            require(1 <= dims <= 4)
            shape = tuple(get("Q") for _ in range(dims))
            typ = get("I")
            pos = get("Q")
            found[key] = (shape, typ, pos)
        start = (f.tell() + align - 1) // align * align

        def locate(layer, key, d, h):
            name = "blk.%d.%s.weight" % (layer, key)
            shape, t, pos = found.get(name, (None, None, None))
            require(shape == (d, h) and t == 2 and start + pos + 18 * d * h // 32 <= size)
            f.seek(start + pos)
            sample = f.read(144)
            if len(sample) != 144 or len({sample[j : j + 2] for j in range(0, 144, 18)}) != 1:
                raise ValueError("Expected G256 shared scales, not conventional Q4_0")
            return start + pos

        rows = {
            "KV": locate(0, "attn_k", 3072, 1024),
            "Q": locate(0, "attn_q", 3072, 6144),
            "O": locate(0, "attn_output", 6144, 3072),
        }
        layers = []
        for i in [0, 1]:
            layers.extend(
                [
                    locate(i, "ffn_gate", 3072, 10752),
                    locate(i, "ffn_up", 3072, 10752),
                    locate(i, "ffn_down", 10752, 3072),
                ]
            )
        rows.update(UP=layers[1], DOWN=layers[2], ffn=layers)
        return rows


def selected(row, index):
    if not index:
        return []
    if row["op"] == "ffn":
        return index["ffn"]
    if row["op"] != "mat":
        return []
    name = (
        row["label"]
        if row["kind"] == "matrix"
        else "UP"
        if row["kind"] == "scaling"
        else row["kind"][6:]
        if row["kind"].startswith("split-")
        else ""
    )
    return [index[name]] if name in index else []
