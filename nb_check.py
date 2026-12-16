#!/usr/bin/env python3
"""Read-only Linux snapshot. Standalone, bounded reads, no command or benchmark execution."""

import json
import os
import re
import stat
import sys
from pathlib import Path

MIB = 1024 * 1024
RESERVE = 256


def read(path, cap=16384):
    try:
        with open(path, "rb") as f:
            return f.read(cap).decode("utf-8", "replace").strip()
    except OSError:
        return ""


def number(s):
    return int(s) if s.isdecimal() else None


def levels():
    """Visible cgroup v1 and v2 ancestors including nested systemd scopes."""
    memberships = {}
    for entry in read("/proc/self/cgroup").splitlines():
        fields = entry.split(":", 2)
        if len(fields) != 3:
            continue
        for typ in fields[1].split(","):
            if typ in ("", "memory", "cpu"):
                memberships[typ] = fields[2]
    result = []
    for line in read("/proc/self/mountinfo", 262144).splitlines():
        parts = line.split(" - ")
        if len(parts) != 2:
            continue
        head, tail = parts[0].split(), parts[1].split()
        if len(head) < 5 or len(tail) < 3 or tail[0] not in ("cgroup2", "cgroup"):
            continue
        root, base = [Path(k.replace(r"\040", " ")) for k in head[3:5]]
        controllers = [""] if tail[0] == "cgroup2" else tail[2].split(",")
        for typ in controllers:
            if typ not in memberships:
                continue
            here = Path(memberships[typ])
            try:
                rel = here.relative_to(root)
            except ValueError:
                rel = here.relative_to("/")
            if ".." in rel.parts:
                continue
            p = base / rel
            while True:
                if (typ, p) not in result:
                    result.append((typ, p))
                if p == base:
                    break
                p = p.parent
    return result


def counters(text):
    out = {}
    for line in text.splitlines():
        a = line.split()
        if len(a) >= 2 and a[1].isdigit():
            out[a[0].rstrip(":")] = int(a[1])
    return out


def psi(s):
    m = re.search(r"^some avg10=([0-9.]+)", s, re.M)
    return float(m[1]) if m else None


def snapshot(paths=None):
    paths = levels() if paths is None else paths
    ma = counters(read("/proc/meminfo")).get("MemAvailable")
    free = [] if ma is None else [ma // 1024]
    pressure = {"memory": [], "cpu": []}
    quotas = []
    events = {}
    throttle = None
    unknown = not paths
    timeline = []
    for name in pressure:
        pressure[name].append(psi(read("/proc/pressure/" + name)))
    for typ, p in paths:
        if not p.is_dir():
            unknown = True
            continue
        ev = {}
        t = None
        if typ == "":
            for name in pressure:
                pressure[name].append(psi(read(p / (name + ".pressure"))))
            limits = [read(p / f) for f in ("memory.max", "memory.high")]
            used = number(read(p / "memory.current"))
            q = read(p / "cpu.max").split()
            ev = counters(read(p / "memory.events"))
            for key in ["oom", "oom_kill", "high", "max"]:
                if key in ev:
                    events[key] = max(events.get(key, 0), ev[key])
        elif typ == "memory":
            limits = [read(p / "memory.limit_in_bytes")]
            used = number(read(p / "memory.usage_in_bytes"))
            q = []
            fail = number(read(p / "memory.failcnt"))
            if fail is not None:
                ev["max"] = fail
                events["max"] = max(events.get("max", 0), fail)
        else:
            limits = []
            used = None
            q = [read(p / "cpu.cfs_quota_us"), read(p / "cpu.cfs_period_us")]
        if typ != "memory":
            t = counters(read(p / "cpu.stat")).get("nr_throttled")
            if t is not None and throttle is None:
                throttle = t
        timeline.append(
            {**{k: ev.get(k, 0) for k in ("oom", "oom_kill", "high", "max")}, "nr_throttled": t or 0}
        )
        for limit in limits:
            cap = number(limit)
            if cap is not None:
                if used is None:
                    unknown = True
                else:
                    free.append(max(0, cap - used) // MIB)
        if len(q) == 2 and q[0].isdigit() and q[1].isdigit() and int(q[1]) > 0:
            quotas.append(int(q[0]) / int(q[1]))

    def peak(v):
        return max((x for x in pressure[v] if x is not None), default=None)

    up = read("/proc/uptime").split()
    load = read("/proc/loadavg").split()
    return dict(
        avail_mib=min(free) if free else None,
        host_mib=ma // 1024 if ma is not None else None,
        cpu_quota=min(quotas) if quotas else None,
        oom=counters(read("/proc/vmstat", 65536)).get("oom_kill"),
        memory_psi=peak("memory"),
        cpu_psi=peak("cpu"),
        events=events,
        levels=len(paths),
        timeline=timeline,
        unresolved=unknown,
        nr_throttled=throttle,
        cpus=len(os.sched_getaffinity(0)),
        load1=float(load[0]) if load else None,
        uptime_s=int(float(up[0])) if up else None,
    )


def stop_reason(s, prior=None):
    if s["unresolved"]:
        return "cgroup path or usage unavailable"
    if s["host_mib"] is None or s["avail_mib"] is None:
        return "memory headroom unknown"
    if s["avail_mib"] < RESERVE:
        return "headroom below %d MiB" % RESERVE
    if s["cpu_quota"] is not None and s["cpu_quota"] < 1:
        return "CPU quota below 1 core"
    if (s["memory_psi"] or 0) >= 1:
        return "memory pressure (avg10 at least 1%)"
    if (s["cpu_psi"] or 0) >= 20:
        return "CPU pressure (avg10 at least 20%)"
    if s["load1"] is not None and s["load1"] >= max(1, 0.85 * (os.cpu_count() or s["cpus"])):
        return "high system load"
    if prior:
        for k in ["oom", "oom_kill", "high", "max"]:
            if s["events"].get(k, 0) > prior["events"].get(k, 0):
                return "memory.events increased: " + k
        if (s["oom"] or 0) > (prior["oom"] or 0):
            return "host OOM count increased"
        if (s["nr_throttled"] or 0) > (prior["nr_throttled"] or 0):
            return "CPU quota throttling increased"
        for old, new in zip(prior.get("timeline", []), s.get("timeline", [])):
            for k, v in new.items():
                if v > old.get(k, 0):
                    return "cgroup counter increased: " + k
    return ""


def local_json(p, tail=False, recent_errors=None):
    try:
        if not stat.S_ISREG(p.lstat().st_mode):
            return {}
        with p.open("rb") as f:
            if tail:
                f.seek(max(0, os.fstat(f.fileno()).st_size - 32768))
            data = f.read(32768)
        last = None
        for line in reversed(data.splitlines() if tail else [data]):
            try:
                result = json.loads(line)
                if isinstance(result, dict):
                    if recent_errors is None:
                        return result
                    if last is None:
                        last = result
                    if result.get("error"):
                        recent_errors.append(result)
                        break
            except (ValueError, UnicodeError, RecursionError):
                continue
        return last or {}
    except OSError:
        return {}


def latest(base):
    try:
        found = []
        with os.scandir(base) as entries:
            for i, f in enumerate(entries):
                if i >= 2048:
                    break
                if (
                    re.fullmatch(r"nb-n2-\d{8}-\d{6}-\d+", f.name)
                    and f.is_dir(follow_symlinks=False)
                    and f.stat(follow_symlinks=False).st_uid == os.getuid()
                ):
                    found.append(Path(f.path))
        return max(found, key=lambda p: p.stat().st_mtime_ns, default=None)
    except OSError:
        return None


def clean(x):
    return re.sub(r"[^a-zA-Z0-9_., +@=-]", "?", str(x))[:54]


def display(base):
    s = snapshot()

    def val(k):
        return s[k] if s[k] is not None else "?"

    print("NB 1.1.0 | INSPECT ONLY | no benchmark started")
    print(
        "uptime_s",
        val("uptime_s"),
        " allowed CPUs",
        val("cpus"),
        " quota cores",
        val("cpu_quota"),
        " load1",
        val("load1"),
    )
    print(
        "MiB host available",
        val("host_mib"),
        " min visible headroom",
        val("avail_mib"),
        " cgroup levels",
        val("levels"),
    )
    print("PSI some avg10 %   CPU", val("cpu_psi"), " memory", val("memory_psi"))
    print("cumulative only: host oom_kill", val("oom"), " cgroup counters", s["events"] or "?")
    print("guard:", stop_reason(s) or "no threshold exceeded at snapshot")
    p = base if re.fullmatch(r"nb-n2-\d{8}-\d{6}-\d+", base.name) and base.is_dir() else latest(base)
    if not p:
        print("No recent same-user run in this output directory.")
        return
    env = local_json(p / "system.json")
    errors = []
    entry = local_json(p / "cases.jsonl", True, errors)
    pending = local_json(p / "current.json")
    print(
        "last directory",
        p.name,
        " version",
        clean(env.get("version", "?")),
        " mode",
        clean(env.get("preset", "?")),
        "finished",
        clean(env.get("finished", "?")),
    )

    def case(tag, r):
        if not r:
            return
        print(
            tag,
            *[clean(r.get(k, "-")) for k in ("phase", "op", "label", "isa")],
            "B",
            clean(r.get("b", "-")),
            "workers",
            len(r.get("cpus", [])) if isinstance(r.get("cpus"), list) else "?",
        )
        if r.get("error"):
            print("recorded error:", clean(r["error"]))

    if env.get("version") == "1.0.0":
        print(
            "old run: threads/node",
            clean(env.get("threads", "?")),
            "planned read MiB",
            clean(env.get("read_mib", "?")),
        )
    checks = env.get("checks")
    if isinstance(checks, dict):
        for name, data in list(checks.items())[:6]:
            if isinstance(data, dict) and data.get("error"):
                print("self-test error", clean(name), clean(data["error"]))
    case("last saved", entry)
    if errors and errors[0] != entry:
        case("recent error", errors[0])
    if pending.get("state") == "running":
        case("last started", pending)
    elif pending.get("reason"):
        case("blocked before launch" if pending.get("step") == "pending" else "last action", pending)
        print("last stop:", clean(pending["reason"]))
    elif not env.get("finished"):
        print("Last saved case does not identify the crash site.")
    if env.get("version") == "1.0.0":
        print("v1.0.0 kept no pre-launch marker. Do not resume its load test.")


if __name__ == "__main__":
    display(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(os.environ.get("NB_OUT", "/storage/tmp")))
