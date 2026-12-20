"""Short offline entry point. Build the standalone n.py with make_short.py."""

import hashlib
import time

from nb_check import (
    Path,
    clean,
    local_json,
    os,
    psi,
    re,
    read,
    snapshot,
    stat,
    stop_reason,
    sys,
)

ROOT = Path(__file__).resolve().parent
PACK = "nanbeige-numa-v1.1.0-linux-aarch64"
SHA = "d975f7d1d0696dc3870d0867a32855d34a38a2b49bc18e30513219b74e94982d"
MANIFESTS = {
    "7f988eb6480ec9c0f1fe816a35c4f06fa282e1464666605d43676aefc2b26561": "1.0.0",
    "9ab31419a88c422fd7647c0752ed533a63a8e634da9e75a73b037b55113612d4": "1.1.0",
}
NAME = re.compile(r"nb-n2-\d{8}-\d{6}-\d+")
ALERTS = {
    "LOCKUP": r"(?:soft|hard) lockup|watchdog:.*lockup",
    "STALL": r"blocked for more than|rcu:.*stall|hung task|starved for \d+ jiffies",
    "OOM": r"oom[-_]kill|out of memory:|killed process \d+|invoked oom-killer",
    "IO": r"blk_update_request|I/O error|EXT4-fs error|Buffer I/O|nvme.*timeout",
    "NET": r"NETDEV WATCHDOG|transmit queue .*timed out|link (?:is )?down|tx timeout|carrier lost",
    "SSH_TIMEOUT": r"sshd.*(?:timeout, client not responding|connection timed out|client not responding)",
    "THERMAL": r"critical temperature|thermal.*throttl|temperature above threshold",
    "HW": r"hardware error|machine check exception|uncorrected (?:error|ecc)",
    "FAULT": r"segfault at|illegal instruction|general protection fault|Oops:|kernel panic",
}
PATTERNS = [(k, re.compile(v, re.I)) for k, v in ALERTS.items()]
DATE = re.compile(r"^(\[\s*[0-9.]+\]|[A-Z][a-z]{2}\s+\d+ \d\d:\d\d:\d\d|\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)")
TESTS = {"s": ["smoke"], "1": ["lite"], "2": ["lite", "--threads", "2"]}


def chunk(path, cap=32768, tail=False):
    """Do not follow a final symlink or block on a pipe. Only read bounded regular files."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return None
            if tail:
                f.seek(max(st.st_size - cap, 0))
            elif st.st_size > cap:
                return None
            return f.read(cap)
    except OSError:
        return None


def digest(blob):
    return hashlib.sha256(blob).hexdigest() if blob is not None else ""


def package(where):
    data = chunk(where / "FILES.sha256", 8192)
    ver = MANIFESTS.get(digest(data))
    if not ver:
        if (where / "run.sh").exists() or "v1.0.0-linux-aarch64" in where.name:
            return "unverified installation | do not use run.sh"
        return None
    bad = 0
    for line in data.decode("ascii").splitlines():
        expected, name = line.split()
        if digest(chunk(where / name, 131072)) != expected:
            bad += 1
    probe = where / "build/probe"
    ok = os.access(probe, os.X_OK)
    check = "ok" if not bad else f"{bad} different/missing"
    label = f"v{ver}  files={check}  probe_exec={'yes' if ok else 'no'}"
    if ver == "1.0.0":
        label += "  OLD - avoid run.sh"
    return label


def counters_now():
    cpu = []
    net = [0, 0, 0, 0]
    for line in read("/proc/stat").splitlines():
        if line.startswith("cpu "):
            cpu = [int(v) for v in line.split()[1:9]]
            break
    links = 0
    for line in read("/proc/net/dev").splitlines():
        name, sep, row = line.partition(":")
        values = row.split()
        if sep and name.strip() != "lo" and len(values) >= 16:
            for i, j in enumerate((2, 3, 10, 11)):
                net[i] += int(values[j])
            links += 1
    return cpu, net if links else None


def sample():
    old, net0 = counters_now()
    time.sleep(0.4)
    new, net = counters_now()
    change = [b - a for a, b in zip(old, new)]
    total = sum(change)
    if len(change) >= 8 and total > 0:
        print(
            "CPU 0.4s   busy %.1f%%   iowait %.1f%%   steal %.1f%%"
            % (
                100 * sum(change[i] for i in (0, 1, 2, 5, 6)) / total,
                100 * change[4] / total,
                100 * change[7] / total,
            )
        )
    if net is not None:
        delta = "?" if net0 is None or any(b < a for a, b in zip(net0, net)) else str(sum(net) - sum(net0))
        print("NIC rx err/drop %s/%s  tx %s/%s  cumulative, delta %s" % (*net, delta))


def alerts(data):
    # Keep category, count and timestamp only. Do not echo arbitrary log text.
    hits = {}
    for raw in data.splitlines():
        line = raw[:2048].decode("utf8", "replace")
        for label, rx in PATTERNS:
            if rx.search(line):
                m = DATE.match(line)
                stamp = m.group(1) if m else "?"
                hits[label] = (hits.get(label, (0, ""))[0] + 1, stamp)
                break
    return [f"{k} x{n} last {stamp}" for k, (n, stamp) in hits.items()]


def file_alerts():
    for name in ("kern.log", "syslog", "messages"):
        data = chunk(Path("/var/log") / name, 65536, tail=True)
        if data:
            found = alerts(data)
            print("Log tail", name, len(data), "bytes", "matches:" if found else "no matching lines")
            for x in found[:4]:
                print(" ", x)
            return
    print("Log tails unavailable. Optional: python n.py j")


def search_runs():
    roots = [
        Path(os.getenv("NB_OUT") or "/storage/tmp"),
        Path("/storage/tmp"),
        ROOT,
        ROOT.parent,
        Path.cwd(),
        Path("/tmp"),
        Path.home() / "nb-results",
    ]
    seen = set()
    found = []
    other = archives = 0
    clipped = False
    for p in roots:
        try:
            if p == Path("/") or p.is_symlink():
                continue
            st = p.stat()
            ident = (st.st_dev, st.st_ino)
            if ident in seen:
                continue
            seen.add(ident)
            if NAME.fullmatch(p.name) and st.st_uid == os.getuid():
                found.append((st.st_mtime_ns, p))
                continue
            with os.scandir(p) as entries:
                for i, e in enumerate(entries):
                    if i >= 1024:
                        clipped = True
                        break
                    if not e.name.startswith("nb-n2-"):
                        continue
                    if e.name.endswith(".tar.gz") and NAME.fullmatch(e.name[:-7]):
                        archives += 1
                    if not NAME.fullmatch(e.name) or not e.is_dir(follow_symlinks=False):
                        continue
                    meta = e.stat(follow_symlinks=False)
                    if meta.st_uid == os.getuid():
                        found.append((meta.st_mtime_ns, Path(e.path)))
                    else:
                        other += 1
        except OSError:
            continue
    folders = list(dict.fromkeys(p for _, p in sorted(found, reverse=True)))
    return folders, other, archives, clipped


def progress():
    folders, other, archives, clipped = search_runs()
    print(
        "Runs  own", len(folders), "other", other, "archives", archives, "(partial scan)" if clipped else ""
    )
    if not folders:
        print("No saved run located. Crash site unknown.")
        return
    p = folders[0]
    info = local_json(p / "system.json")
    entry = local_json(p / "current.json")
    errs = []
    last = local_json(p / "cases.jsonl", True, errs)
    print(
        "Newest",
        p.name,
        clean(info.get("version", "?")),
        clean(info.get("preset", "?")),
        "finished",
        clean(info.get("finished", "?")),
    )
    if info.get("version") == "1.0.0":
        print(
            "Old plan: workers/node",
            clean(info.get("threads", "?")),
            "read MiB",
            clean(info.get("read_mib", "?")),
        )
    for label, row in [("Saved", last), ("Marker", entry)]:
        if row:
            print(label, *[clean(row.get(k, "-"))[:18] for k in ("state", "phase", "op", "label", "isa")])
    if entry.get("reason"):
        reason = clean(entry["reason"])
        print("Stop", reason.split(" ", 1)[0] if reason.startswith("rc=") else reason)
    if errs:
        status = re.search(r"rc=-?\d+", str(errs[0]["error"]))
        print("Recent error", status[0] if status else "recorded")
    if not (last or entry):
        print("No saved cases in this folder.")


def inspect():
    print("NB 1.2 | READ ONLY | no benchmark |", time.strftime("%Y-%m-%d %H:%M %z"))
    u = os.uname()
    print(
        "Linux",
        clean(u.release)[:24],
        clean(u.machine),
        "Python",
        sys.version.split()[0],
        "python3",
        "yes" if any(os.access(Path(d) / "python3", os.X_OK) for d in os.get_exec_path()[:32]) else "?",
    )
    s = snapshot()

    def get(k):
        return "?" if s[k] is None else s[k]

    print("Uptime", get("uptime_s"), "s   CPUs", s["cpus"], "quota", get("cpu_quota"), "load1", get("load1"))
    print(
        "MiB available",
        get("host_mib"),
        "visible",
        get("avail_mib"),
        "OOM kills host/cg",
        get("oom"),
        "/",
        s["events"].get("oom_kill", "?"),
    )
    io = psi(read("/proc/pressure/io"))
    print(
        "PSI avg10 %   CPU", get("cpu_psi"), "memory", get("memory_psi"), "IO", io if io is not None else "?"
    )
    why = stop_reason(s)
    if why or (io is not None and io >= 5):
        print("Guard:", why or "I/O pressure")
    sample()
    for folder in dict.fromkeys([ROOT, Path.cwd()]):
        check = package(folder)
        if check:
            print("Nearby", check)
    base = Path(os.getenv("NB_OUT") or "/storage/tmp")
    print(
        "Output",
        "NB_OUT" if os.getenv("NB_OUT") else "default",
        "writable" if base.is_dir() and os.access(base, os.W_OK | os.X_OK) else "missing or not writable",
    )
    progress()
    file_alerts()
    print("Snapshot only. No cause inferred. End.")


def journal():
    """Optional bounded tail. Inaccessible journal data stays unknown."""
    import resource
    import selectors
    import subprocess

    print("NB 1.2 | journal only | no benchmark")
    s = snapshot()
    io = psi(read("/proc/pressure/io"))
    if stop_reason(s) or (io is not None and io >= 5):
        print("Resource guard: skip journal")
        return 1
    binary = next((p for p in ("/usr/bin/journalctl", "/bin/journalctl") if os.access(p, os.X_OK)), None)
    if not binary:
        print("Journal unavailable.")
        return 1

    def limits():
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        for kind, cap in ((resource.RLIMIT_CPU, 1), (resource.RLIMIT_AS, 256 * 1024 * 1024)):
            lim = min(v for v in (*resource.getrlimit(kind), cap) if v != resource.RLIM_INFINITY)
            resource.setrlimit(kind, (lim, lim))
        os.nice(10)

    args = [binary, "-q", "-b", "-k", "--no-pager", "-o", "short-monotonic", "-n", "160"]
    data = bytearray()
    done = False
    deadline = time.monotonic() + 2
    try:
        with subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            preexec_fn=limits,
            env={"LC_ALL": "C", "SYSTEMD_COLORS": "0"},
        ) as proc:
            try:
                with selectors.DefaultSelector() as poll:
                    poll.register(proc.stdout, selectors.EVENT_READ)
                    while len(data) < 131072 and time.monotonic() < deadline:
                        if not poll.select(max(0, deadline - time.monotonic())):
                            break
                        block = os.read(proc.stdout.fileno(), min(4096, 131072 - len(data)))
                        if not block:
                            done = proc.wait(timeout=max(0.01, deadline - time.monotonic())) == 0
                            break
                        data.extend(block)
            finally:
                if proc.poll() is None:
                    proc.kill()
    except (OSError, subprocess.SubprocessError):
        pass
    if not data:
        print("No visible kernel journal or time limit reached. No retry needed.")
        return 1
    print(
        "Kernel lines",
        len(data.splitlines()),
        "current boot; timestamps since boot",
        "" if done else "(partial)",
    )
    found = alerts(data)
    print("\n".join(found) or "No matching lines in the visible tail.")
    return 0


def report(page):
    folders, *_ = search_runs()
    if folders:
        p = folders[0]
        data = chunk(p / ("%02d.txt" % page))
        if data:
            print(p.name)
            print(re.sub(r"[^\x20-\x7e\n]", "?", data.decode("utf8", "replace")), end="")
            return 0
    print("No saved page for the most recent run.")
    return 1


def find_asset():
    for name in ("t.tgz", PACK + ".tar.gz"):
        p = ROOT / name
        if p.exists():
            blob = chunk(p, 131072)
            if digest(blob) != SHA:
                raise ValueError("unrecognized package or bad checksum")
            return blob
    raise ValueError("optional t.tgz missing beside n.py")


def unpack(blob, dest):
    import io
    import tarfile

    if digest(blob) != SHA:
        raise ValueError("unrecognized test package")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        for name in ("suite.py", "nb_check.py", "report.py", "build/probe"):
            obj = tar.getmember(PACK + "/" + name)
            if not obj.isfile() or obj.size > 131072:
                raise ValueError("unexpected member")
            out = dest / name
            out.parent.mkdir(exist_ok=True)
            with tar.extractfile(obj) as member:
                out.write_bytes(member.read())
            out.chmod(0o700 if name == "build/probe" else 0o600)


def test_mode(key):
    # Never load a module or executable from an existing installation.
    import fcntl
    import runpy
    import tempfile

    if os.uname().machine not in ("aarch64", "arm64"):
        print("STOP: tests require Linux AArch64")
        return 1
    blob = find_asset()
    s = snapshot()
    reason = stop_reason(s)
    io = psi(read("/proc/pressure/io"))
    if reason or (io is not None and io >= 5):
        print("STOP:", reason or "I/O pressure")
        return 1
    with open(__file__, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix=".nb-", dir=ROOT) as d:
            folder = Path(d)
            unpack(blob, folder)
            sys.dont_write_bytecode = True
            sys.path.insert(0, d)
            for name in ("nb_check", "report", "suite"):
                sys.modules.pop(name, None)
            sys.argv = [str(folder / "suite.py"), *TESTS[key]]
            print("Verified v1.1.0 limited CPU probe. Ctrl+C to stop.", flush=True)
            runpy.run_path(sys.argv[0], run_name="__main__")


def main(argv):
    if sys.platform != "linux" or sys.version_info < (3, 8):
        print("Linux and Python 3.8+ required.")
        return 2
    if not argv:
        inspect()
        return 0
    if len(argv) == 1:
        key = argv[0]
        if key == "j":
            return journal()
        if key in ("r", "r1", "r2", "r3", "r4", "r5"):
            return report(int(key[-1]) if len(key) > 1 else 1)
        if key in TESTS:
            return test_mode(key)
    print("No action. python n.py = read only, j = journal, r = latest summary.")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError) as exc:
        sys.exit("STOP: " + (str(exc) if isinstance(exc, ValueError) else exc.strerror or type(exc).__name__))
