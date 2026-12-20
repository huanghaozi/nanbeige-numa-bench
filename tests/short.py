"""Functional checks on the distributed shortcut. Optional --qemu runs only smoke."""

import argparse
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

DIST = Path(__file__).resolve().parents[1] / "dist"


def main(where, emulate):
    spec = importlib.util.spec_from_file_location("n", where / "n.py")
    n = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(n)
    out = where / "reports"
    os.environ["NB_OUT"] = str(out)
    os.chdir(where)

    def cli(*args):
        return subprocess.run([sys.executable, "n.py", *args], text=True, capture_output=True, timeout=6)

    (where / "nb_check.py").write_text("raise RuntimeError('loaded untrusted old helper')")
    (where / "suite.py").write_text("raise RuntimeError('loaded untrusted old suite')")
    (where / "run.sh").write_text("exit 19")
    (where / "build").mkdir()
    (where / "build/probe").write_text("this is not an executable")
    before = set(where.iterdir())
    result = cli()
    assert result.returncode == 0 and "READ ONLY" in result.stdout, result
    print(result.stdout)
    for option in ("deep", "quick", "--threads", "0", "-h"):
        assert cli(option).returncode == 2
    assert before == set(where.iterdir()) and not out.exists()
    assert not list(where.glob(".nb-*"))
    assert n.alerts(
        b"[  456.1] CPU soft lockup user=private\nI/O error at 192.0.2.1\nNETDEV WATCHDOG: eth0"
    ) == ["LOCKUP x1 last [  456.1]", "IO x1 last ?", "NET x1 last ?"]
    assert n.alerts(b"Dec 11 12:35:23 private kernel: rcu: detected stalls on CPUs")[0].startswith(
        "STALL x1 last Dec 11"
    )

    def fixture_popen(args, **kwargs):
        assert args[1:] == ["-q", "-b", "-k", "--no-pager", "-o", "short-monotonic", "-n", "160"]
        return real_popen(
            [sys.executable, "-S", "-c", "print('[ 123.0] watchdog: soft lockup host=private')"], **kwargs
        )

    real_popen = subprocess.Popen
    cap = io.StringIO()
    with (
        patch("os.access", return_value=True),
        patch("subprocess.Popen", fixture_popen),
        patch.object(n, "stop_reason", return_value=""),
        patch.object(n, "psi", return_value=0),
        redirect_stdout(cap),
    ):
        assert n.journal() == 0
    assert "LOCKUP x1" in cap.getvalue() and "private" not in cap.getvalue()
    print("PASS bounded journal with synthetic input, identifiers excluded")
    saved = out / "nb-n2-20261111-101010-11"
    saved.mkdir(parents=True)
    (saved / "cases.jsonl").write_text('{"phase":"fabric","op":"read"}\n{"incomplete"')
    (saved / "system.json").write_text('{"version":"1.0.0","preset":"deep"}')
    (saved / "01.txt").write_text("Summary\n")
    with patch.object(n, "search_runs", return_value=([saved], 0, 0, False)):
        n.progress()
        assert n.report(1) == 0
        assert n.report(3) == 1
    # Verify an actual old manifest if the developer has the earlier archive.
    prior = DIST / "nanbeige-numa-v1.0.0-linux-aarch64.tar.gz"
    if prior.is_file():
        assert (
            n.digest(prior.read_bytes()) == "92d528b6daa531a5be7c62acf9a1496132c6f6856d6c5cee82e837a19aa6d6c6"
        )
        old = where / "old"
        old.mkdir()
        with tarfile.open(prior) as tf:
            for item in tf:
                dest = old / item.name.split("/", 1)[1]
                dest.parent.mkdir(exist_ok=True)
                dest.write_bytes(tf.extractfile(item).read())
        assert n.package(old).endswith("OLD - avoid run.sh") and "files=ok" in n.package(old)
        print("PASS recognized original v1.0.0 package")
    blob = (DIST / "t.tgz").read_bytes()
    for bad in (None, b"broken", blob[:-1]):
        if bad is not None:
            (where / "t.tgz").write_bytes(bad)
        try:
            n.find_asset()
        except ValueError:
            pass
        else:
            raise AssertionError("bad archive accepted")
    (where / "t.tgz").write_bytes(blob)
    target = where / "stage"
    target.mkdir()
    n.unpack(n.find_asset(), target)
    assert (
        n.digest((target / "build/probe").read_bytes())
        == "3963edb0a7e53cd0f84cd75a50c8a34529869f09d93f6532d2e6079bcdf0dab3"
    )
    assert cli("deep").returncode == 2
    assert n.TESTS == {"s": ["smoke"], "1": ["lite"], "2": ["lite", "--threads", "2"]}
    print(
        "PASS default read-only, old neighbors ignored, log filter, truncated record, package pin and extraction"
    )
    if not emulate:
        return
    original = subprocess.run

    def qemu(args, **kwargs):
        # The translator is not a native probe and needs its own virtual address space.
        assert Path(args[0]).parent.parent.name.startswith(".nb-"), args
        kwargs.pop("preexec_fn")
        return original(["qemu-aarch64", "-cpu", "neoverse-n2", *args], **kwargs)

    with (
        patch.object(n.os, "uname", return_value=os.uname_result(("Linux", "local", "0", "0", "aarch64"))),
        patch("subprocess.run", qemu),
    ):
        try:
            n.main(["s"])
        except SystemExit as ex:
            assert ex.code == 0
        else:
            raise AssertionError("missing runner exit code")
    assert not list(where.glob(".nb-*"))
    assert len(list(out.glob("nb-n2-*.tar.gz"))) == 1
    assert "smoke | COMPLETE" in cli("r").stdout
    print("PASS verified archive -> QEMU smoke -> saved report -> cleaned private stage")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--qemu", action="store_true")
    args = parser.parse_args()
    parent = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        try:
            shutil.copyfile(DIST / "n.py", Path(d) / "n.py")
            main(Path(d), args.qemu)
        finally:
            os.chdir(parent)
