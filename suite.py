#!/usr/bin/env python3
"""Only the child times kernels. No network, system changes, or dependencies beyond Python 3.8+."""

import argparse
import csv
import fcntl
import hashlib
import json
import math
import os
import platform
import random
import resource
import signal
import statistics
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from nb_check import MIB, display, levels, read, snapshot, stop_reason
from report import render

HERE = Path(__file__).resolve().parent
PROBE = HERE / "build/probe"
VERSION = "1.1.0"


WALL_SECONDS = 20
CPU_SECONDS = 1.5
PAUSE = 0.15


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
    n = min([min(args.threads, 2)] + [len(nodes[k]) for k in names])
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
    a, *rest = env["cpus"]
    u = a[0]
    aa = [u, u]
    q = []

    def add(*args):
        add_case(q, *args)

    local = [("A", [u], aa)]
    teams = [("AA", a, aa, 0)] if len(a) == 2 else []
    if rest:
        v = rest[0][0]
        bb = [v, v]
        local += [("A@B", [u], bb), ("B", [v], bb), ("B@A", [v], aa)]
        if teams:
            teams.append(("AB", [u, v], [u, v], 1))

    dot = [x for x in env["passed"] if x in ("ref", "neon", "sve2", "s128")]
    mm = [x for x in env["passed"] if x in ("i8mm", "svmm")]
    if env["preset"] == "smoke":
        if phase == "operators":
            for b in (1, 8):
                add("matrix", "mat", "tiny", dot[0], b, 256, 128, [u], aa)
        return q
    if phase == "fabric":
        for tag, cs, home in local:
            add("memory", "read", tag, "ref", 1, 4, 0, cs, home)
            add("memory", "chase", tag, "ref", 1, 1, 0, cs, home)
        for tag, cs, home, _ in teams:
            add("sync", "barrier", tag, "ref", 1, 0, 0, cs, home)
            for d in (0, 12288, 98304):
                add("transfer", "ping", tag, "ref", 1, d, 0, cs, home, 1)
    if phase == "operators":
        for b in (1, 8):
            for isa in dot + (mm if b == 8 else []):
                for tag, d, h in (("UP", 3072, 256), ("DOWN", 10752, 128)):
                    add("matrix", "mat", tag, isa, b, d, h, [u], aa)
            for isa in dot:
                add("attention", "kq", "KQ", isa, b, 128, 0, [u], aa)
                add("norm", "rms", "RMS", isa, b, 3072, 0, [u], aa)
    if phase == "scaling":
        for b in (1, 8):
            isa = env["chosen"][str(b)]
            add("ffn", "ffn", "solo", isa, b, 3072, 256, [u], aa)
            for tag, cs, home, mode in teams:
                for prefix, m in (("split-", mode), ("serial-", 3), ("pipe-", 4)):
                    add("ffn", "ffn", prefix + tag, isa, b, 3072, 256, cs, home, m)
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


def choose(env, rows):
    env["chosen"] = {}
    for b in [1, 8]:
        pool = [r for r in rows if r["kind"] == "matrix" and r["label"] == "UP" and r["b"] == b]
        if not pool:
            return False
        env["chosen"][str(b)] = min(pool, key=lambda x: x["ns"])["isa"]
    return True


def dump(dest, env, rows):
    save(dest / "system.json", env)
    fields = "phase kind op label isa b d h threads cpus homes mode valid error ns mad_pct p95_ns bytes gbps rss_kib mapped cpu_us loops hash page_start page_end samples_ns".split()
    with (dest / "raw.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    render(dest, env, rows)


def child_limits():
    # Set in the single-threaded parent immediately after fork. The exec starts fresh.
    cur, hard = resource.getrlimit(resource.RLIMIT_AS)
    limit = min(x for x in (32 * MIB, cur, hard) if x != resource.RLIM_INFINITY)
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def run(args, timeout):
    r = subprocess.run(
        [str(PROBE)] + list(map(str, args)),
        capture_output=True,
        text=True,
        preexec_fn=child_limits,
        timeout=timeout,
    )
    if r.returncode:
        code = "rc=" + str(r.returncode)
        if r.returncode < 0:
            code += " " + signal.Signals(-r.returncode).name
        raise RuntimeError(code + " " + r.stderr.strip()[-110:])
    return json.loads(r.stdout)


def cpu_time():
    return sum(
        r.ru_utime + r.ru_stime
        for r in (resource.getrusage(resource.RUSAGE_CHILDREN), resource.getrusage(resource.RUSAGE_SELF))
    )


def execute(args, env, dest, paths):
    start = time.monotonic()
    initial_cpu = cpu_time()
    rows = []
    marker = dest / "current.json"
    current = {}
    prior = env["before"]
    interrupted = False
    save(dest / "system.json", env)

    def guard():
        nonlocal prior
        cur = snapshot(paths)
        why = stop_reason(cur, prior)
        prior = cur
        if why:
            raise RuntimeError(why)
        if cur["cpu_quota"] is not None and cur["cpu_quota"] < env["threads"]:
            raise RuntimeError("CPU quota reduced")
        if cpu_time() - initial_cpu >= CPU_SECONDS:
            raise RuntimeError("suite CPU budget reached")
        if time.monotonic() - start >= WALL_SECONDS:
            raise RuntimeError("suite time budget reached")

    def launch(cmd, details):
        nonlocal current
        current = dict(details, state="pending")
        guard()
        current["state"] = "running"
        save(marker, current)
        remaining = WALL_SECONDS - (time.monotonic() - start)
        if remaining <= 0:
            raise RuntimeError("suite time budget reached")
        then = cpu_time()
        data = run(cmd, min(remaining, 2.0))
        delay = max(PAUSE, 4 * (cpu_time() - then))
        current["state"] = "returned"
        return data, delay

    def pause(delay):
        current["state"] = "saved"
        save(marker, current)
        time.sleep(min(delay, max(0, WALL_SECONDS - (time.monotonic() - start))))

    try:
        info, delay = launch(["info"], dict(phase="setup", op="info"))
        env.update(info)
        pause(delay)
        for isa in env["isa"]:
            c, delay = launch(["check", isa], dict(phase="setup", op="check", isa=isa))
            env["checks"][isa] = c
            if not c["ok"]:
                raise RuntimeError("failed self-test " + isa)
            if isa != "ref":
                env["passed"].append(isa)
            pause(delay)
            if args.preset == "smoke" and isa in ("neon", "s128", "sve2"):
                break
        if not env["checks"].get("ref", {}).get("ok"):
            raise RuntimeError("no reference check")
        if not set(env["passed"]).intersection({"neon", "sve2", "s128"}):
            if args.preset != "smoke":
                raise RuntimeError("no ARM dot product kernel")
            env["passed"] = ["ref"]
        save(dest / "system.json", env)
        for phase in ("fabric", "operators", "scaling"):
            if phase == "scaling" and args.preset != "smoke" and not choose(env, rows):
                raise RuntimeError("no valid UP measurement")
            todo = plan(env, phase)
            random.Random(4311).shuffle(todo)
            env["plan"][phase] = len(todo)
            if todo:
                print(phase, len(todo), "small cases", flush=True)
            for job in todo:
                r = dict(job, phase=phase)
                cmd = [
                    r["op"],
                    r["isa"],
                    r["b"],
                    r["d"],
                    r["h"],
                    cpu_list(r["cpus"]),
                    *r["homes"],
                    r["mode"],
                    env["samples"],
                    env["budget_us"],
                ]
                result, delay = launch(cmd, r)
                r.update(result)
                evaluate(env, r)
                rows.append(r)
                audit(rows)
                with (dest / "cases.jsonl").open("a", encoding="utf8") as f:
                    f.write(json.dumps(r) + "\n")
                if not r["valid"]:
                    raise RuntimeError(r["error"])
                pause(delay)
            save(dest / "system.json", env)
        guard()
        env["finished"] = True
    except KeyboardInterrupt:
        env["reason"] = "interrupted"
        interrupted = True
    except subprocess.TimeoutExpired:
        env["reason"] = "probe timeout"
    except Exception as exc:
        env["reason"] = (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)[:160]
    finally:
        elapsed = time.monotonic() - start
        env.update(
            elapsed=round(elapsed, 3),
            cpu_s=round(cpu_time() - initial_cpu, 4),
            after=snapshot(paths),
            count=len(rows),
        )
        if not env["finished"]:
            env["last"] = dict(current)
            print("STOP", env.get("reason", "unexpected exit"), flush=True)
        save(
            marker,
            dict(
                current,
                step=current.get("state"),
                state="finished" if env["finished"] else "stopped",
                reason=env.get("reason", ""),
            ),
        )
        dump(dest, env, rows)
        print((dest / "01.txt").read_text(encoding="utf8"), flush=True)
        if env["finished"]:
            archive = dest.with_suffix(".tar.gz")
            with tarfile.open(archive, "x:gz", compresslevel=1) as f:
                for p in sorted(dest.iterdir()):
                    if p.is_file() and not p.is_symlink():
                        f.add(p, arcname=dest.name + "/" + p.name)
            print("Archive", archive)
    return 130 if interrupted else int(not env["finished"])


def interrupted(sig, frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "preset", choices=["inspect", "smoke", "lite", "quick", "deep"], default="inspect", nargs="?"
    )
    parser.add_argument("--nodes", help="one or two node IDs")
    parser.add_argument("--threads", type=int, default=1, help="1 (default) or 2 total for lite")
    parser.add_argument("--out", type=Path, default=Path(os.getenv("NB_OUT", "/storage/tmp")))
    args = parser.parse_args(argv)
    if args.preset in ("inspect", "quick", "deep"):
        if args.preset != "inspect":
            print("Legacy load tests disabled. Inspect only.")
        display(args.out)
        return 0
    if args.threads not in (1, 2) or (args.preset == "smoke" and args.threads != 1):
        parser.error("Only one worker for smoke. Lite accepts 1 or 2 total.")
    if not PROBE.is_file() or not os.access(PROBE, os.X_OK):
        parser.error("Executable probe missing. Use the new Linux AArch64 archive.")
    paths = levels()
    before = snapshot(paths)
    why = stop_reason(before)
    if why:
        print("STOP before first probe:", why)
        return 1
    if before["cpu_quota"] is not None and before["cpu_quota"] < 2:
        args.threads = 1
    env = dict(
        arch=platform.machine(),
        kernel=platform.release().split("-")[0],
        nodes=discover(),
        before=before,
        version=VERSION,
        preset=args.preset,
        samples=3,
        budget_us=500,
        finished=False,
        plan={},
        passed=[],
        checks={},
        probe_sha256=hashlib.sha256(PROBE.read_bytes()).hexdigest(),
    )
    topology(env, args)
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.nice(10)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    # Lock the runner file to prevent duplicate runs from this installation, even with different --out.
    with open(__file__, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            parser.error("Cannot lock this installation. No probe started.")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest = args.out.resolve() / ("nb-n2-" + stamp + "-" + str(os.getpid()))
        try:
            dest.mkdir(parents=True)
        except OSError:
            parser.error("Output directory unavailable. Set --out to a writable directory.")
        print("Output", dest, "max workers", env["threads"], flush=True)
        return execute(args, env, dest, paths)


if __name__ == "__main__":
    sys.exit(main())
