#!/usr/bin/env python3
"""Only the child times kernels. No network, system changes, or dependencies beyond Python 3.8+."""

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import random
import resource
import statistics
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import weights
from report import render

HERE = Path(__file__).resolve().parent
PROBE = HERE / "build/probe"
VERSION = "1.0.0"


def read(p):
    try:
        return Path(p).read_text().strip()
    except OSError:
        return ""


def ids(s):
    result = set()
    for group in s.split(","):
        if not group:
            continue
        pair = list(map(int, group.split("-")))
        result.update(range(pair[0], pair[-1] + 1))
    return result


def cpu_list(cpus):
    return ",".join(map(str, cpus))


def discover():
    allowed = set(os.sched_getaffinity(0))
    memline = next(
        (s for s in read("/proc/self/status").splitlines() if s.startswith("Mems_allowed_list:")), ""
    )
    mems = ids(memline.split(":")[-1].strip())
    nodes = {}
    for d in sorted(Path("/sys/devices/system/node").glob("node[0-9]*")):
        n = int(d.name[4:])
        cs = sorted(ids(read(d / "cpulist")) & allowed)
        if cs and (not mems or n in mems):
            nodes[n] = cs
    if not nodes:
        nodes[-1] = sorted(allowed)
    return nodes


def usage():
    line = read("/proc/stat").splitlines()[0].split()[1:9]
    nums = list(map(int, line))
    return [sum(nums), nums[3], nums[7] if len(nums) > 7 else 0]


def monitor():
    return dict(
        cpu=usage(),
        load1=read("/proc/loadavg").split()[0],
        cgroup=dict(
            line.split() for line in read("/sys/fs/cgroup/cpu.stat").splitlines() if len(line.split()) == 2
        ),
    )


def envdata():
    mem = next(
        (
            int(s.split()[1]) // 1024
            for s in read("/proc/meminfo").splitlines()
            if s.startswith("MemAvailable:")
        ),
        None,
    )
    caps = [mem] if mem else []
    for name, used in [
        ("memory.max", "memory.current"),
        ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes"),
    ]:
        cap = read("/sys/fs/cgroup/" + name)
        use = read("/sys/fs/cgroup/" + used)
        if cap.isdigit() and use.isdigit():
            caps.append(max(0, int(cap) - int(use)) // 1048576)
    return dict(
        kernel=platform.release().split("-")[0],
        arch=platform.machine(),
        avail_mib=min(caps) if caps else None,
        quota=read("/sys/fs/cgroup/cpu.max") or "unknown",
        numa_balancing=read("/proc/sys/kernel/numa_balancing") or "?",
        page_size=os.sysconf("SC_PAGE_SIZE"),
        allowed=sorted(os.sched_getaffinity(0)),
        nodes=discover(),
    )


def run(args, timeout=100):
    cmd = [str(PROBE)] + list(map(str, args))
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, text=True)
    if r.returncode:
        raise RuntimeError("rc=" + str(r.returncode) + " " + r.stderr[-160:].strip())
    return json.loads(r.stdout)


def save(p, obj):
    temp = p.with_suffix(p.suffix + ".tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    temp.replace(p)


def fidelity(snap, expected):
    if not snap:
        return None
    ok = total = 0
    for x in snap:
        n = x["pages"]
        seen = sum(x["nodes"].values())
        if seen < 0.95 * n or seen > 1.05 * n:
            return None
        if x["home"] == -1:
            for i, label in enumerate(expected):
                ok += min(x["nodes"].get(str(label), 0), (n + 1 - i) // 2)
        else:
            ok += x["nodes"].get(str(expected[x["home"]]), 0)
        total += n
    return min(1, ok / total)


def add_case(out, kind, op, label, isa, b, d, h, cpus, homes, mode=0):
    out.append(dict(kind=kind, op=op, label=label, isa=isa, b=b, d=d, h=h, cpus=cpus, homes=homes, mode=mode))


def topology(env, args):
    nodes = env["nodes"]
    names = list(sorted(nodes))[:2] if not args.nodes else [int(i) for i in args.nodes.split(",")]
    if not 1 <= len(names) <= 2 or len(names) != len(set(names)) or set(names) - nodes.keys():
        raise SystemExit("Select one or two distinct, available NUMA node IDs via --nodes 0,1")
    n = min([min(args.threads, 64)] + [len(nodes[k]) for k in names])
    if n > 1:
        n -= n % 2
    if not n:
        raise SystemExit("No usable CPU")
    cs = [nodes[k][:n] for k in names]
    if any(c >= 1024 for team in cs for c in team):
        raise SystemExit("This build accepts logical CPU numbers below 1024")
    env.update(selected=names, cpus=cs, threads=n)
    env["distance"] = [read("/sys/devices/system/node/node%d/distance" % k) for k in names]
    env["policies"] = [
        read("/sys/devices/system/cpu/cpu%d/cpufreq/scaling_governor" % c[0]) or "?" for c in cs
    ]
    return cs


def plan(env, phase):
    smoke = env["preset"] == "smoke"
    deep = env["preset"] == "deep"
    a, *rest = env["cpus"]
    dual = bool(rest)
    z = rest[0] if dual else a
    n = len(a)
    u = a[0]
    v = z[0]
    aa = [u, u]
    bb = [v, v]
    ab = [u, v]
    both = a + z
    mix = a[: n // 2] + z[: n // 2]
    q = []
    methods = env["passed"]
    dot = [x for x in methods if x in ("neon", "s128", "sve2", "ref")]
    mm = [x for x in methods if x in ("i8mm", "svmm")]

    def impl(b):
        return dot + (mm if b > 1 else [])

    def add(*args):
        add_case(q, *args)

    def layouts(full=True):
        yield "A", a, aa, 0
        if not dual:
            return
        yield "B", z, bb, 0
        yield "A@B", a, bb, 0
        yield "B@A", z, aa, 0
        if n >= 2:
            yield "equal", mix, ab, 1
            yield "all-A", mix, aa, 1
            yield "stripe", mix, ab, 2
        if full:
            yield "double", both, ab, 1

    if phase == "fabric":
        mem = 2 if smoke else env["read_mib"]
        for label, cs, homes, mode in layouts():
            add("memory", "read", label, "ref", 1, mem, 0, cs, homes, mode)
            if not mode:
                add("memory", "chase", label, "ref", 1, 1 if smoke else min(mem, 128), 0, cs[:1], homes)
                if n > 1:
                    add("memory", "read", label + "-1", "ref", 1, mem, 0, cs[:1], homes)
        if dual:
            for label, cs, homes in [
                ("AA", a[:2], aa),
                ("BB", z[:2], bb),
                ("AB", [u, v], ab),
                ("BA", [v, u], [v, u]),
            ]:
                if len(cs) != 2:
                    continue
                for size in [0, 12288] if smoke else [0, 64, 12288, 98304, 344064, 1048576]:
                    add("transfer", "ping", label, "ref", 1, size, 0, cs, homes, 1)
        elif n > 1:
            for size in [0, 12288, 98304]:
                add("transfer", "ping", "AA", "ref", 1, size, 0, a[:2], aa, 1)
        for label, cs, homes, _ in layouts():
            if label in ("A", "B", "equal", "double"):
                add("sync", "barrier", label, "ref", 1, 0, 0, cs, homes, 0)
    if phase == "operators":
        shapes = (
            [("Q", 256, 128), ("UP", 256, 256)]
            if smoke
            else [
                ("KV", 3072, 1024),
                ("Q", 3072, 6144),
                ("O", 6144, 3072),
                ("UP", 3072, 10752),
                ("DOWN", 10752, 3072),
            ]
        )
        if deep:
            shapes.extend([("HEAD", 3072, 166144), ("DRAFT", 3072, 768)])
        for name, d, h in shapes:
            for b in [1, 2, 4, 8] if deep and name != "HEAD" else [1, 8]:
                for isa in impl(b):
                    add("matrix", "mat", name, isa, b, d, h, a, aa)
        for b in [1, 8]:
            for isa in dot:
                for ctx in [64] if smoke else [512, 2048, 8192] if not deep else [512, 2048, 8192, 32768]:
                    add("attention", "kq", "KQ", isa, b, ctx, 0, a, aa)
                add("norm", "rms", "RMS", isa, b, 3072, 0, [u], aa)
        # Warm in-cache control on a single core, separate from full layer shapes.
        for b in [1, 8] if not deep else [1, 2, 4, 8]:
            for isa in impl(b):
                add("hot", "mat", "L1", isa, b, 256, 64, [u], aa)
    if phase == "scaling":
        d, h = (256, 256) if smoke else (3072, 10752)
        for b in (1, 8):
            isa = env["chosen"][str(b)]
            grid = sorted({t for t in [1, 2, 4, 8, 12, 16, 24, 32, n] if t <= n})
            if smoke:
                grid = sorted({1, n})
            for t in grid:
                add("scaling", "mat", "A", isa, b, d, h, a[:t], aa)
                if dual:
                    add("scaling", "mat", "B", isa, b, d, h, z[:t], bb)
                    add("scaling", "mat", "AB", isa, b, d, h, a[:t] + z[:t], ab, 1)
            for label, cs, homes, mode in layouts():
                if label not in ("A", "B", "double", "equal"):
                    add("scaling", "mat", label, isa, b, d, h, cs, homes, mode)
            for label, cs, homes, mode in layouts():
                if label in ("B@A", "stripe"):
                    continue
                add("ffn", "ffn", label, isa, b, d, h, cs, homes, mode)
            if n >= 2:
                add("ffn", "ffn", "serial-AA", isa, b, d, h, a, aa, 3)
                add("ffn", "ffn", "pipe-AA", isa, b, d, h, a, aa, 4)
            if dual:
                for label, cs in [("equal", mix), ("double", both)]:
                    if not cs:
                        continue
                    for mode in [3, 4]:
                        tag = ("serial-" if mode == 3 else "pipe-") + label
                        add("ffn", "ffn", tag, isa, b, d, h, cs, ab, mode)
            if deep and dual:
                for tag, width, height in [
                    ("KV", 3072, 1024),
                    ("Q", 3072, 6144),
                    ("O", 6144, 3072),
                    ("DOWN", 10752, 3072),
                    ("HEAD", 3072, 166144),
                ]:
                    for label, cs, homes, mode in layouts():
                        if label not in ("A", "B", "equal", "double"):
                            continue
                        add("split-" + tag, "mat", label, isa, b, width, height, cs, homes, mode)
    return q


def evaluate(env, r):
    node_for = {c: k for cs, k in zip(env["cpus"], env["selected"]) for c in cs}
    expected = [node_for[h] for h in r["homes"]]
    times = r["samples_ns"]
    if len(times) != env["samples"] or min(times) <= 0:
        raise ValueError("invalid sample")
    for field in ["start", "end"]:
        r["page_" + field] = fidelity(r[field], expected)
    med = statistics.median(times)
    mad = statistics.median(abs(x - med) for x in times)
    r.update(
        ns=med,
        mad_pct=round(mad * 100 / med, 2),
        p95_ns=sorted(times)[math.ceil(0.95 * len(times)) - 1],
        gbps=r["bytes"] / med,
        threads=len(r["cpus"]),
        valid=True,
    )


def audit(rows):
    groups = {}
    for r in rows:
        if "ns" not in r or r["op"] not in ("ffn", "mat", "kq"):
            continue
        key = r["op"], r["b"], r["d"], r["h"]
        groups.setdefault(key, []).append(r)
    for group in groups.values():
        if len({r["hash"] for r in group}) != 1:
            for r in group:
                r.update(valid=False, error="HASH mismatch across implementations or layouts")


def rows_merged(rows):
    groups = {}
    for r in rows:
        if not r.get("valid"):
            continue
        key = tuple(r[k] for k in ("kind", "label", "isa", "b", "d", "h", "threads"))
        groups.setdefault(key, []).append(r)
    out = []
    for group in groups.values():
        r = group[0].copy()
        times = [x for t in group for x in t["samples_ns"]]
        med = statistics.median(times)
        r.update(
            ns=med,
            mad_pct=100 * statistics.median(abs(x - med) for x in times) / med,
            p95_ns=sorted(times)[math.ceil(0.95 * len(times)) - 1],
            runs=len(group),
            gbps=r["bytes"] / med,
            drift=max(g["ns"] for g in group) / min(g["ns"] for g in group) - 1,
        )
        pages = [v for g in group for v in (g["page_start"], g["page_end"])]
        r["residency"] = None if None in pages else min(pages)
        out.append(r)
    return out


def choose(env, rows):
    env["chosen"] = {}
    for b in [1, 8]:
        pool = [r for r in rows_merged(rows) if r["kind"] == "matrix" and r["label"] == "UP" and r["b"] == b]
        if not pool:
            return False
        env["chosen"][str(b)] = min(pool, key=lambda x: x["ns"])["isa"]
    return True


def dump(dest, env, rows):
    save(dest / "system.json", env)
    fields = "phase turn kind source op label isa b d h threads cpus homes mode valid error ns mad_pct p95_ns bytes gbps rss_kib loops hash page_start page_end samples_ns".split()
    with (dest / "raw.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    render(dest, env, rows, rows_merged(rows))


def optional(env, args):
    # External stock CPU runner. Keep no paths, hostnames, prompts or model names in the report.
    env["stock"] = []
    for label, cs in [("A", env["cpus"][0]), ("B", env["cpus"][-1]), ("AB", sum(env["cpus"], []))]:
        if label != "A" and len(env["cpus"]) == 1:
            continue
        cmd = [
            str(args.llama_bench.resolve()),
            "-m",
            str(args.model.resolve()),
            "-ngl",
            "0",
            "-p",
            "0",
            "-n",
            "64",
            "-t",
            str(len(cs)),
            "-r",
            "3",
            "-o",
            "json",
        ]
        print("Optional CPU llama-bench", label, flush=True)
        try:
            data = subprocess.run(
                cmd, preexec_fn=lambda: os.sched_setaffinity(0, cs), timeout=900, capture_output=True
            )
            rec = json.loads(data.stdout)[0]
            if data.returncode or int(rec["n_gen"]) != 64 or int(rec["n_gpu_layers"]) != 0:
                raise ValueError()
            env["stock"].append(dict(label=label, t=len(cs), tg64=round(float(rec["avg_ts"]), 3)))
        except Exception as exc:
            env["stock"].append(dict(label=label, error=type(exc).__name__))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("preset", choices=["smoke", "quick", "deep"], default="quick", nargs="?")
    parser.add_argument("--nodes", help="one or two node IDs, e.g. 0,1")
    parser.add_argument(
        "--threads",
        type=int,
        default=16,
        choices=range(1, 65),
        metavar="1..64",
        help="per node, odd values above one round down",
    )
    parser.add_argument("--out", type=Path, default=Path(os.getenv("NB_OUT", "/storage/tmp")))
    parser.add_argument("--llama-bench", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument(
        "--g256", type=Path, help="local Nanbeige G256 GGUF, optional, for real weight probes"
    )
    args = parser.parse_args()
    if bool(args.llama_bench) != bool(args.model):
        parser.error("--llama-bench and --model must be given together")
    if args.model and (not args.model.is_file() or not args.llama_bench.is_file()):
        parser.error("model or llama-bench file missing")
    if args.g256 and args.preset == "smoke":
        parser.error("--g256 requires quick or deep")
    tensor_offsets = weights.offsets(args.g256) if args.g256 else {}
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = args.out.resolve() / ("nb-n2-" + stamp + "-" + str(os.getpid()))
    try:
        dest.mkdir(parents=True)
    except OSError:
        parser.error("Output directory unavailable. Set --out to a writable directory.")
    env = envdata()
    print("Output:", dest, flush=True)
    topology(env, args)
    samples, usec, turns = {"quick": (5, 18000, 1), "deep": (7, 36000, 2), "smoke": (3, 1000, 1)}[args.preset]
    if args.preset != "smoke" and env["avail_mib"] is not None and env["avail_mib"] < 640:
        raise SystemExit("Less than 640 MiB currently available. Use smoke or rerun when memory is free.")
    env.update(
        g256=bool(tensor_offsets),
        version=VERSION,
        preset=args.preset,
        samples=samples,
        budget_us=usec,
        turns=turns,
        read_mib=512 if args.preset == "deep" and (env["avail_mib"] or 0) > 1536 else 256,
        probe_sha256=hashlib.sha256(PROBE.read_bytes()).hexdigest(),
        before=monitor(),
    )
    env.update(run(["info"]))
    passed = []
    env.update(checks={}, passed=passed)
    print(
        "Nodes:",
        env["selected"],
        "threads/node:",
        env["threads"],
        "SVE VL:",
        env["vl"],
        "ISA:",
        env["isa"],
        flush=True,
    )
    for name in env["isa"]:
        try:
            c = run(["check", name], 20)
            env["checks"][name] = c
            if c["ok"] and name != "ref":
                passed.append(name)
        except Exception as exc:
            env["checks"][name] = dict(error=str(exc)[:180])
    if not set(passed).intersection({"neon", "s128", "sve2"}):
        if args.preset == "smoke" and env["checks"]["ref"].get("ok"):
            passed[:] = ["ref"]
        else:
            save(dest / "system.json", env)
            raise SystemExit("No verified ARM dot kernel available. See system.json")
    if not env["checks"]["ref"].get("ok"):
        raise SystemExit("Scalar reference failed")
    rows = []
    start = time.monotonic()
    env["finished"] = False
    env["plan"] = {}
    save(dest / "system.json", env)
    interrupted = False
    try:
        for phase in ["fabric", "operators", "scaling"]:
            if phase == "scaling" and not choose(env, rows):
                print("No valid UP kernel. Skipping dependent scaling tests.")
                break
            todo = plan(env, phase)
            random.Random(4311).shuffle(todo)
            env["plan"][phase] = len(todo) * turns
            for i in range(turns):
                for index, job in enumerate(todo if i == 0 else reversed(todo)):
                    if index % 8 == 0:
                        print(
                            "[%s %d/%d] %d/%d  %ds"
                            % (phase, i + 1, turns, index + 1, len(todo), time.monotonic() - start),
                            flush=True,
                        )
                    r = dict(job, phase=phase, turn=i + 1)
                    cmd = [
                        r["op"],
                        r["isa"],
                        r["b"],
                        r["d"],
                        r["h"],
                        cpu_list(r["cpus"]),
                        *r["homes"],
                        r["mode"],
                        samples,
                        usec,
                    ]
                    offsets = weights.selected(r, tensor_offsets)
                    r["source"] = "G256" if offsets else "synthetic"
                    if offsets:
                        cmd.extend([str(args.g256.resolve())] + offsets)
                    try:
                        r.update(run(cmd, 180))
                        evaluate(env, r)
                    except Exception as exc:
                        error = (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)[:180]
                        r.update(error=error, valid=False)
                        print("Case failed:", job["label"], error, flush=True)
                    rows.append(r)
                    with (dest / "cases.jsonl").open("a", encoding="utf8") as f:
                        f.write(json.dumps(r) + "\n")
            audit(rows)
            env.update(elapsed=round(time.monotonic() - start, 2), after=monitor())
            dump(dest, env, rows)
        if args.model:
            optional(env, args)
        env["finished"] = len(env["plan"]) == 3
    except KeyboardInterrupt:
        interrupted = True
    finally:
        audit(rows)
        env.update(elapsed=round(time.monotonic() - start, 2), after=monitor())
        dump(dest, env, rows)
        archive = dest.with_suffix(".tar.gz")
        with tarfile.open(archive, "w:gz") as f:
            for p in sorted(dest.iterdir()):
                if p.is_file() and not p.is_symlink():
                    f.add(p, arcname=dest.name + "/" + p.name)
        print((dest / "01.txt").read_text(encoding="utf8"))
        print("HTML:", dest / "report.html", "\nArchive:", archive)
        print("Screens:  cat '" + str(dest) + "'/0?.txt")
    if interrupted:
        return 130
    return int(
        not env["finished"]
        or any(not x.get("valid") for x in rows)
        or any("error" in x for x in env["checks"].values())
    )


if __name__ == "__main__":
    sys.exit(main())
