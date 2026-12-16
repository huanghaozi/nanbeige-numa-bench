"""Developer tests. Default checks use no model, native code or benchmark subprocess."""

import argparse
import contextlib
import fcntl
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import nb_check
import suite


def guards(base):
    mock = base / "cg"
    mock.mkdir()

    def put(name, v):
        (mock / name).write_text(str(v))

    put("memory.current", 90 * nb_check.MIB)
    put("memory.max", 600 * nb_check.MIB)
    put("memory.high", 100 * nb_check.MIB)
    put("cpu.max", "50000 100000")
    s = nb_check.snapshot([("", mock)])
    assert s["avail_mib"] <= 10 and s["cpu_quota"] == 0.5
    put("memory.limit_in_bytes", 128 * nb_check.MIB)
    put("memory.usage_in_bytes", 120 * nb_check.MIB)
    assert nb_check.snapshot([("memory", mock)])["avail_mib"] <= 8
    ok = dict(
        s,
        avail_mib=768,
        host_mib=1000,
        cpu_quota=2,
        cpu_psi=0,
        memory_psi=0,
        oom=1,
        load1=0,
        nr_throttled=1,
        events={"oom_kill": 1},
    )
    assert not nb_check.stop_reason(ok)
    for values in [
        dict(unresolved=True),
        dict(host_mib=None),
        dict(avail_mib=255),
        dict(cpu_quota=0.5),
        dict(cpu_psi=22),
        dict(memory_psi=1),
        dict(oom=2),
        dict(events={"oom_kill": 2}),
        dict(nr_throttled=2),
        dict(timeline=[{"high": 1}]),
    ]:
        assert nb_check.stop_reason(dict(ok, **values), ok), values

    root = base / "inspect"
    prior = root / "nb-n2-20260101-111111-123"
    prior.mkdir(parents=True)
    suite.save(prior / "system.json", dict(version="1.0.0", finished=False, preset="deep"))
    (prior / "cases.jsonl").write_text(
        '{"op":"ping","error":"rc=-9"}\n{"phase":"fabric","label":"A","op":"read"}\n{"partial":'
    )
    output = io.StringIO()
    args = ["--out", str(root)]
    with contextlib.redirect_stdout(output), patch.object(suite, "run") as run:
        for prefix in [[], ["quick"], ["deep", "--threads", "16"], ["inspect"]]:
            assert suite.main(prefix + args) == 0
        assert not run.called
    assert output.getvalue().count("last saved fabric read A") == 4
    assert "rc=-9" in output.getvalue()
    assert len(list(root.iterdir())) == 1
    with (
        patch.object(suite, "PROBE", Path(sys.executable)),
        patch.object(suite, "snapshot", return_value=dict(ok, avail_mib=1)),
        patch.object(suite, "run") as run,
    ):
        assert suite.main(["lite"] + args) == 1 and not run.called
    for tag, exc in [
        ("timeout", subprocess.TimeoutExpired("probe", 1)),
        ("signal", RuntimeError("rc=-4 SIGILL")),
        ("ctrl", KeyboardInterrupt()),
        ("pressure", None),
        ("budget", None),
    ]:
        folder = base / tag
        snapshots = [ok, ok, dict(ok, memory_psi=2) if tag == "pressure" else ok, ok]
        with (
            patch.object(suite, "PROBE", Path(sys.executable)),
            patch.object(suite, "snapshot", side_effect=snapshots),
            patch.object(suite, "PAUSE", 0),
            patch.object(suite, "CPU_SECONDS", 0 if tag == "budget" else 1.5),
            patch.object(suite, "run", side_effect=[dict(isa=["ref"], vl=0), exc]) as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            assert suite.main(["smoke", "--out", str(folder)]) in (1, 130)
            assert run.call_count == {"pressure": 1, "budget": 0}.get(tag, 2)
        dest = nb_check.latest(folder)
        marker = nb_check.local_json(dest / "current.json")
        assert marker["state"] == "stopped" and marker["reason"]
        assert marker["op"] == ("info" if tag == "budget" else "check")
        assert "STOPPED" in (dest / "01.txt").read_text()
        assert not list(folder.glob("*.tar.gz"))
    with (
        open(suite.__file__, "rb") as lock,
        patch.object(suite, "PROBE", Path(sys.executable)),
        patch.object(suite, "snapshot", return_value=ok),
        patch.object(suite, "run") as run,
        contextlib.redirect_stderr(io.StringIO()),
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            suite.main(["lite"] + args)
        except SystemExit as ex:
            assert ex.code == 2
        else:
            raise AssertionError("lock bypass")
        assert not run.called
    print("PASS read-only fallback, partial logs, v1/v2, pressure, interrupt, lock, timeouts and budgets")


def emulated(base, part):
    cpus = sorted(os.sched_getaffinity(0))
    assert len(cpus) >= 4
    prefix = ["qemu-aarch64", "-cpu", "neoverse-n2", str(suite.PROBE)]

    def qemu(args, timeout):
        proc = subprocess.run(prefix + list(map(str, args)), capture_output=True, text=True, timeout=timeout)
        if proc.returncode:
            raise RuntimeError(str(args) + " " + str(proc.returncode) + " " + proc.stderr)
        result = json.loads(proc.stdout)
        assert result.get("mapped", 0) <= 8 * nb_check.MIB
        return result

    def split(env, phase):
        # Keep the production CPU/time guards. Check expensive emulated phases separately.
        if part == "matrix" and phase == "scaling":
            return []
        todo = original(env, phase)
        if part == "ffn" and phase == "operators":
            return [r for r in todo if r["label"] == "UP" and r["isa"] == "neon"]
        if part == "ffn" and phase == "fabric":
            return []
        return todo

    if part == "limits":
        for bad in [
            "read ref 1 512 0 0 0 0 0 3 500",
            "read ref 1 1 0 0,1,2 0 1 0 3 500",
            "read ref 1 1 0 0 0 0 0 7 500",
            "read ref 1 1 0 0 0 0 0 3 36000",
            "ffn neon 8 3072 10752 0 0 0 0 3 500",
            "mat neon 1 3072 166144 0 0 0 0 3 500",
            "kq neon 8 32768 0 0 0 0 0 3 500",
            "mat neon 1 256 256 0 0 0 0 3 500 file 0",
        ]:
            p = subprocess.run(prefix + bad.split(), capture_output=True, timeout=2)
            assert p.returncode == 2 and b"probe:" in p.stderr, bad
            time.sleep(0.15)
        print("PASS native rejection of old sizes, counts, weights and excessive workers")
        return
    original = suite.plan
    with (
        patch.object(suite, "discover", return_value={0: cpus[:2], 1: cpus[2:4]}),
        patch.object(suite, "run", qemu),
        patch.object(suite, "plan", split),
    ):
        assert suite.main(["lite", "--threads", "2", "--out", str(base)]) == 0
    dest = nb_check.latest(base)
    rows = [json.loads(r) for r in (dest / "cases.jsonl").read_text().splitlines()]
    assert all(r["valid"] and r["threads"] <= 2 for r in rows)
    assert len(rows) == (44 if part == "matrix" else 16)
    assert (dest / "report.html").exists() and dest.with_suffix(".tar.gz").exists()
    print("PASS QEMU", part, "functional only, simulated placement")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--qemu", choices=["limits", "matrix", "ffn"])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        if args.qemu:
            emulated(Path(tmp), args.qemu)
        else:
            guards(Path(tmp))
