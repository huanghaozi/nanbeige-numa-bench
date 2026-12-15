"""Offline acceptance tests for an ARM host or qemu-aarch64 user mode. No timing claims."""

import argparse
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import suite
import weights


def require(v):
    if not v:
        raise RuntimeError("diagnostic regression")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--qemu", action="store_true")
    parser.add_argument("--g256", type=Path)
    args = parser.parse_args()
    cpus = sorted(os.sched_getaffinity(0))
    require(len(cpus) >= 4)

    def run(command, timeout=90, cpu="neoverse-n2"):
        cmd = (
            (["qemu-aarch64", "-cpu", cpu] if args.qemu else [])
            + [str(suite.PROBE)]
            + list(map(str, command))
        )
        return json.loads(subprocess.check_output(cmd, timeout=timeout))

    caps = run(["info"])
    print("capabilities", caps, flush=True)
    if args.qemu:
        require(set(caps["isa"]) == {"ref", "neon", "i8mm", "sve2", "s128", "svmm"})
        require(run(["info"], cpu="neoverse-n1")["isa"] == ["ref", "neon"])
        require(run(["info"], cpu="cortex-a53")["isa"] == ["ref"])
        for vl in (2, 4):
            cpu = "max,sve-max-vq=" + str(vl)
            info = run(["info"], cpu=cpu)
            require("s128" not in info["isa"] and "svmm" not in info["isa"])
            require(run(["check", "sve2"], cpu=cpu)["ok"])
    for kernel in caps["isa"]:
        require(run(["check", kernel])["ok"])
    require(suite.fidelity([{"home": 0, "pages": 10, "nodes": {"1": 10}}], [0, 1]) == 0)
    require(suite.fidelity([{"home": -1, "pages": 10, "nodes": {"1": 5, "0": 5}}], [0, 1]) == 1)
    require(suite.fidelity([{"home": 1, "pages": 10, "nodes": {}}], [0, 1]) is None)
    original = suite.discover
    suite.run = run
    with tempfile.TemporaryDirectory() as temp:
        for split in [False, True]:
            suite.discover = lambda: {0: cpus[:2], 1: cpus[2:4]} if split else {0: cpus[:2]}
            sys.argv = ["suite.py", "smoke", "--out", temp, "--threads", "2"]
            require(suite.main() == 0)
            archive = max(Path(temp).glob("*.tar.gz"), key=lambda p: p.stat().st_mtime_ns)
            with tarfile.open(archive) as tar:
                names = [Path(n).name for n in tar.getnames()]
                require(
                    set(["01.txt", "05.txt", "06.txt", "system.json", "report.html", "raw.csv"]) <= set(names)
                )
            folder = Path(str(archive)[:-7])
            env = json.loads((folder / "system.json").read_text())
            require(
                env["finished"]
                and sum(env["plan"].values()) == len((folder / "cases.jsonl").read_text().splitlines())
            )
            if split:
                require("CHECK PAGES" in (folder / "01.txt").read_text() or len(original()) > 1)
                env.update(preset="deep", cpus=[list(range(16)), list(range(16, 32))], threads=16, turns=2)
                plans = [
                    job for phase in ["fabric", "operators", "scaling"] for job in suite.plan(env, phase)
                ]
                count = len(plans)
                require(any(r["h"] == 166144 for r in plans))
                require(any(r["mode"] == 4 and len(r["cpus"]) == 32 for r in plans))
                # Exercise the deep HTML layout without publishing fictitious timings.
                for job in plans:
                    job.update(
                        valid=True,
                        ns=1000,
                        samples_ns=[1000] * 7,
                        page_start=1,
                        page_end=1,
                        threads=len(job["cpus"]),
                        bytes=1024,
                    )
                suite.render(folder, env, plans, suite.rows_merged(plans))
                require((folder / "07.txt").is_file())
                print("deep jobs including reverse pass:", 2 * count)
    if args.g256:
        index = weights.offsets(args.g256)

        def full(op, isa, b, d, h, mode, off):
            return run(
                [op, isa, b, d, h, suite.cpu_list(cpus[:4]), cpus[0], cpus[2], mode, 1, 1, args.g256, *off]
            )["hash"]

        ks = [k for k in ["neon", "sve2", "s128"] if k in caps["isa"]]
        require(len(set(full("mat", k, 1, 3072, 1024, 1, [index["KV"]]) for k in ks)) == 1)
        ks = [k for k in ["i8mm", "svmm"] if k in caps["isa"]] or ks[:1]
        hs = [full("ffn", ks[m % len(ks)], 8, 3072, 10752, m, index["ffn"]) for m in [0, 1, 2, 3, 4]]
        require(len(set(hs)) == 1)
        print("G256: FFN and K match across layouts")
    print("PASS: control flow and arithmetic only. Synthetic topology is not a measurement.")


if __name__ == "__main__":
    main()
