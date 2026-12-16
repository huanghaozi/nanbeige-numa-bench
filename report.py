"""Compact offline terminal pages. Only show measured microbenchmarks."""

import html
from collections import defaultdict


def quality(r):
    if not r["valid"]:
        return "INVALID"
    flags = []
    if r["start"]:
        pages = (r["page_start"], r["page_end"])
        if None in pages:
            flags.append("page?")
        elif min(pages) < 0.95:
            flags.append("page!")
    if r["mad_pct"] >= 10:
        flags.append("jitter")
    return ",".join(flags) or "ok"


def render(dest, env, raw):
    pages = {}
    status = "COMPLETE" if env["finished"] else "STOPPED"
    title = f"Nanbeige | {env['version']} {env['preset']} | {status}"
    rows = [r for r in raw if r["valid"]]
    lines = [title]
    if not env["finished"]:
        last = env.get("last", {})
        lines += [
            "STOP  " + env.get("reason", "unknown"),
            "Last action  "
            + " ".join(str(last.get(k, "-")) for k in ("state", "phase", "op", "label", "isa", "b")),
        ]
    lines += [
        f"Nodes {env['selected']}  CPUs {env['cpus']}  max workers {env['threads']}",
        "VL bits %s   kernels checked %s" % (env.get("vl", "?"), " ".join(env["checks"])),
        f"Saved {len(raw)}  valid {len(rows)}  elapsed {env['elapsed']:.2f} s  CPU {env['cpu_s']:.3f} s",
        "Headroom MiB %s -> %s   CPU quota %s"
        % (env["before"]["avail_mib"], env["after"]["avail_mib"], env["before"]["cpu_quota"]),
        "Peak case buffers %.2f MiB   max worker process RSS %.2f MiB"
        % (
            max((r["mapped"] for r in raw), default=0) / 1048576,
            max((r["rss_kib"] for r in raw), default=0) / 1024,
        )
        if raw
        else "No timed cases",
        "Placement warnings %d  MAD >= 10%% %d"
        % (sum("page" in quality(r) for r in rows), sum(r["mad_pct"] >= 10 for r in rows)),
        "Synthetic small shapes only. No model or token-rate estimate.",
        "02 memory / sync   03 operators   04 FFN   05 health",
        "page? unknown  page! below 95%  jitter MAD >= 10%",
    ]
    if env["preset"] == "smoke":
        lines.append("Smoke checks functionality only.")
    if env["threads"] < 2:
        lines.append("One worker. No ping, split or pipeline test.")
    if len(env["selected"]) < 2:
        lines.append("Only one node selected. No cross-node results.")
    pages[1] = lines
    lines = [
        "02 | 4 MiB read / 1 MiB chase | medians",
        "A@B = worker on A, first touch B. Small arrays may fit in cache.",
        "Ping = two copies plus blocking wakeups. 0 B = sync baseline.",
        "test        layout     median     unit    MAD%   quality",
    ]
    for r in sorted(rows, key=lambda x: (x["op"], x["d"], x["label"])):
        k = r["op"]
        if k not in ("barrier", "ping", "chase", "read"):
            continue
        name = k + (" " + str(r["d"] // 1024) + "KiB" if k == "ping" else "")
        v, unit = (
            (r["gbps"], "GB/s")
            if k == "read"
            else (r["ns"], "ns")
            if k == "chase"
            else (r["ns"] / 1000, "us")
        )
        lines.append(f"{name:12} {r['label']:6} {v:10.2f}     {unit:4} {r['mad_pct']:6.1f}   {quality(r)}")
    pages[2] = lines
    lines = [
        "03 | operator medians in us | 1 worker on A",
        "UP 3072x256   DOWN 10752x128   KQ 128 positions   RMS 3072",
        "B = batch. ? page unknown, ! page off target, * high noise.",
    ]
    groups = defaultdict(dict)
    for r in rows:
        if r["phase"] == "operators":
            groups[(r["b"], r["label"])][r["isa"]] = r
    kernels = env["passed"]
    lines.append(" B  shape  " + "".join(f"{k:>11}" for k in kernels))

    def cell(r):
        if not r:
            return "-"
        mark = quality(r)
        flags = ("?" if "page?" in mark else "!" if "page!" in mark else "") + (
            "*" if "jitter" in mark else ""
        )
        return "%.2f" % (r["ns"] / 1000) + flags

    for (b, name), data in sorted(groups.items()):
        lines.append(f"{b:2}  {name:6} " + "".join(f"{cell(data.get(k)):>11}" for k in kernels))
    if env["preset"] == "smoke":
        lines[1] = "Tiny 256x128. Functional check only."
    pages[3] = lines
    lines = [
        "04 | two reduced FFN blocks, D 3072 H 256 | median us",
        "solo 1 worker / split 2 workers / serial 2 stages, 1 active",
        "pipe = two streams, steady-state time per batch, not latency",
        "B   method       ISA       median us    MAD%    quality",
    ]
    for r in sorted(rows, key=lambda x: (x["b"], x["label"])):
        if r["op"] == "ffn":
            lines.append(
                f"{r['b']}   {r['label']:12} {r['isa']:6} {r['ns'] / 1000:11.2f} {r['mad_pct']:7.1f}    {quality(r)}"
            )
    pages[4] = lines
    lines = [
        "05 | resource snapshot | cumulative counters are not causality",
        "metric                  before         after",
    ]
    for k in (
        "uptime_s",
        "host_mib",
        "avail_mib",
        "load1",
        "cpu_quota",
        "cpu_psi",
        "memory_psi",
        "nr_throttled",
        "oom",
    ):
        lines.append(f"{k:16} {str(env['before'][k]):>14} {str(env['after'][k]):>13}")
    for m in ("before", "after"):
        lines.append(m + " cgroup events " + str(env[m]["events"]))
    lines.append("Kernel self-tests")
    for k, d in env["checks"].items():
        lines.append(
            "%6s   %s  max norm diff %.3g" % (k, "ok" if d.get("ok") else "FAILED", d.get("norm_max_abs", 0))
        )
    pages[5] = lines
    blocks = []
    for number, lines in pages.items():
        content = "\n".join(lines) + "\n"
        (dest / ("%02d.txt" % number)).write_text(content, encoding="utf8")
        blocks.append("<pre>" + html.escape(content) + "</pre>")
    (dest / "report.html").write_text(
        '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Nanbeige CPU report</title><style>body{background:#eef2f5;color:#152433}"
        "pre{font:15px/1.55 monospace;background:white;border-left:4px solid #09796c;"
        "padding:1em;max-width:88ch;overflow:auto;margin:1em auto}</style>" + "".join(blocks),
        encoding="utf8",
    )
