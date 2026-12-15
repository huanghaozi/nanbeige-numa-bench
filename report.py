"""Text and offline HTML views. All times are measured medians of batch means."""

from html import escape


def value(r, unit=1, field="ns", dec=2):
    return ("%.*f" % (dec, r[field] / unit)) if r else "-"


def med(r):
    return value(r, 1e6, dec=3)


def ratio(base, r):
    return "%.2fx" % (base["ns"] / r["ns"]) if base and r else "-"


def render(dest, env, raw, rows):
    n = env["threads"]
    dual = len(env["cpus"]) == 2

    def find(kind, label=None, b=None, **kwargs):
        def match(r):
            return (
                r["kind"] == kind
                and (label is None or r["label"] == label)
                and (b is None or r["b"] == b)
                and all(r[k] == v for k, v in kwargs.items())
            )

        return [r for r in rows if match(r)]

    def get(*a, **kw):
        return next(iter(find(*a, **kw)), None)

    def best(*a, **kw):
        return min(find(*a, **kw), key=lambda x: x["ns"], default=None)

    def info(r):
        if not r:
            return "-"
        return "%s %s ms" % (r["isa"], med(r))

    def vpage(r):
        return "-" if not r or r["residency"] is None else "%.0f%%" % (100 * r["residency"])

    memory = lambda lab: get("memory", lab, op="read")
    ffn = lambda label, b: get("ffn", label, b)
    quiet = [r for r in rows if r["op"] != "barrier"]
    bad = [r for r in raw if not r.get("valid")]
    failed = [k for k, v in env["checks"].items() if not v.get("ok")]
    unverified = [r for r in quiet if r["residency"] is None]
    missed = [r for r in quiet if r["residency"] is not None and r["residency"] < 0.95]
    noise = [r for r in rows if r["mad_pct"] > 10 or r["drift"] > 0.2]
    pre, post = env["before"], env["after"]
    x = [t - u for u, t in zip(pre["cpu"], post["cpu"])]
    steal = "%.2f%%" % (100 * x[2] / max(1, x[0]))
    throttle = "-"
    if "nr_throttled" in pre["cgroup"] and "nr_throttled" in post["cgroup"]:
        throttle = str(int(post["cgroup"]["nr_throttled"]) - int(pre["cgroup"]["nr_throttled"]))
    tags = []
    if env["preset"] == "smoke":
        tags.append("SMOKE ONLY")
    if not env["finished"]:
        tags.append("PARTIAL")
    if not dual:
        tags.append("ONE NODE")
    if bad or failed:
        tags.append("CHECK FAIL")
    if missed or unverified:
        tags.append("CHECK PAGES")
    if noise:
        tags.append("JITTER")
    status = " | ".join(tags) or "OK"
    summary = [
        f"ARM NUMA {env['version']}   {env['preset']}   {status}",
        f"nodes {env['selected']}   t/node {n}   VL {env['vl']} bits   ISA {' '.join(env['passed'])}",
        f"runs {len(raw)}   bad {len(bad)}   checkFail {','.join(failed) or '-'}   noisy {len(noise)}/{len(rows)}",
        f"pages: wrong {len(missed)}  unknown {len(unverified)}   steal {steal}  throttle +{throttle}",
        f"read GB/s   A {value(memory('A'), 1, 'gbps')}   A@B {value(memory('A@B'), 1, 'gbps')}   B {value(memory('B'), 1, 'gbps')}   B@A {value(memory('B@A'), 1, 'gbps')}",
        f"read GB/s   equal {value(memory('equal'), 1, 'gbps')}  stripe {value(memory('stripe'), 1, 'gbps')}  double {value(memory('double'), 1, 'gbps')}",
        "RTT us       0B       12KiB     96KiB    336KiB",
    ]
    for label in ["AA", "AB"]:
        summary.append(
            "%-8s" % label
            + "".join("%9s" % value(get("transfer", label, d=d), 1000) for d in [0, 12288, 98304, 344064])
        )
    for b in [1, 8]:
        a = ffn("A", b)
        e = ffn("equal", b)
        z = ffn("double", b)
        summary += [
            "",
            "B%d  UP %s  |  DOWN %s" % (b, info(best("matrix", "UP", b)), info(best("matrix", "DOWN", b))),
            "FFN ms   A %s   B %s   equal %s   double %s" % (med(a), med(ffn("B", b)), med(e), med(z)),
            "vs A     equal %s  double %s  serial %s  pipe(2) %s"
            % (ratio(a, e), ratio(a, z), ratio(a, ffn("serial-equal", b)), ratio(a, ffn("pipe-equal", b))),
        ]
    summary += [
        "",
        "equal: same total CPUs   double: twice CPUs   pipe(2): throughput only",
        "B = positions. FFN weight source: "
        + ("G256" if env.get("g256") else "synthetic")
        + ". Not model tokens/s.",
    ]
    fabric = [
        "Memory and synchronization     GB/s = decimal payload bytes / ns",
        "placement    GB/s    1t GB/s    chase ns    pages   MAD%   p95 ms",
    ]
    for label in ["A", "A@B", "B", "B@A", "equal", "all-A", "stripe", "double"]:
        r = memory(label)
        fabric.append(
            "%-9s %7s %10s %11s %8s %6s %8s"
            % (
                label,
                value(r, 1, "gbps"),
                value(memory(label + "-1"), 1, "gbps"),
                value(get("memory", label, op="chase")),
                vpage(r),
                value(r, 1, "mad_pct", 1),
                value(r, 1e6, "p95_ns", 3),
            )
        )
    fabric += ["", "RTT, us    AA        BB        AB        BA"]
    for d in sorted({r["d"] for r in find("transfer")}):
        fabric.append(
            "%7d" % d
            + "".join(
                "%10s" % value(get("transfer", lab, d=d), 1000, dec=3) for lab in ["AA", "BB", "AB", "BA"]
            )
        )
    fabric += [
        "",
        "barrier ns    A %s   B %s   equal %s   double %s"
        % tuple(value(get("sync", lab)) for lab in ("A", "B", "equal", "double")),
        "A@B: compute A, pages B.  RTT = two handoffs, not half latency.",
        'pages: worst observed match at start/end; "-" is NOT proof.',
    ]
    isa = ["neon", "sve2", "s128", "i8mm", "svmm"]
    if env["passed"] == ["ref"]:
        isa = ["ref"]
    kernels = [
        "Kernel time (us)  fixed CPU count within row, lower is better",
        "%-10s" % ("op/B") + "".join("%10s" % k for k in isa) + "     best",
    ]
    groups = [("matrix", s) for s in ["KV", "Q", "O", "UP", "DOWN", "DRAFT", "HEAD"]] + [
        ("attention", "KQ"),
        ("norm", "RMS"),
        ("hot", "L1"),
    ]
    for kind, label in groups:
        for b, d in sorted(set((r["b"], r["d"]) for r in find(kind, label))):
            key = (str(d) if label == "KQ" else label) + "/" + str(b)
            metrics = [get(kind, label, b, isa=k, d=d) for k in isa]
            w = best(kind, label, b, d=d)
            kernels.append(
                "%-10s" % key
                + "".join("%10s" % value(r, 1000, dec=3 if r and r["ns"] < 10000 else 1) for r in metrics)
                + "  "
                + w["isa"]
            )
    kernels += [
        "KQ rows use context/B. L1 and RMS are 1-thread controls.",
        "sve2: scalable SVE   s128: fixed SVE2   svmm: SVE-I8MM",
    ]
    scaling = ["UP matrix by total threads  |  ms   |  AB(t+t) compared to A(2t)"]
    for b in (1, 8):
        scaling += [
            "",
            "B=%d  kernel %s" % (b, env.get("chosen", {}).get(str(b), "-")),
            " t     A(t)     B(t)    AB(t+t)   A(2t)/AB  AB MAD%   pages",
        ]
        for t in sorted(r["threads"] for r in find("scaling", "A", b)):
            g = lambda l, t: get("scaling", l, b, threads=t)
            r = g("AB", 2 * t)
            scaling.append(
                "%2d %8s %8s %10s %10s %8s %7s"
                % (
                    t,
                    med(g("A", t)),
                    med(g("B", t)),
                    med(r),
                    ratio(g("A", 2 * t), r),
                    value(r, 1, "mad_pct", 1),
                    vpage(r),
                )
            )
        scaling += [
            "A@B %s ms   B@A %s   all-A %s   stripe %s"
            % tuple(med(get("scaling", lab, b)) for lab in ("A@B", "B@A", "all-A", "stripe"))
        ]
    stages = [
        "2 x FFN   per completed item    |   ratio vs single-node A",
        "mode            CPUs   B1 ms    gain    B8 ms    gain    B8 p95   pages",
    ]
    for lab in [
        "A",
        "B",
        "A@B",
        "all-A",
        "equal",
        "double",
        "serial-AA",
        "serial-equal",
        "serial-double",
        "pipe-AA",
        "pipe-equal",
        "pipe-double",
    ]:
        r, t = ffn(lab, 1), ffn(lab, 8)
        if not r and not t:
            continue
        stages.append(
            "%-15s %4d %8s %7s %8s %7s %9s %7s"
            % (
                lab,
                (r or t)["threads"],
                med(r),
                ratio(ffn("A", 1), r),
                med(t),
                ratio(ffn("A", 8), t),
                value(t, 1e6, "p95_ns", 3),
                vpage(t),
            )
        )
    stages += [
        "",
        "AA: two half teams on A. Compare serial-AA vs serial-equal.",
        "serial: 1 dependent stream, other group waits",
        "pipe: 2 independent streams in flight. Latency ~2 ticks per item.",
        "equal/double: row-sharded, reads both halves of hidden state.",
    ]
    if env.get("stock"):
        stages += ["", "External llama-bench   CPU tg64 (not DFlash)"]
        for r in env["stock"]:
            stages.append("%s   %s" % (r["label"], r.get("tg64", r.get("error"))))
    diag = [
        "Quality / guest-visible counters",
        str(env["arch"]) + "   Linux " + env["kernel"] + "    probe " + env["probe_sha256"][:16],
        "cpu.max "
        + env["quota"]
        + "  NUMA balancing "
        + env["numa_balancing"]
        + "   page "
        + str(env["page_size"]),
        "load1 %s -> %s   guest steal %s  throttle delta %s" % (pre["load1"], post["load1"], steal, throttle),
        "run %.1f s   samples %d x %d pass(es)" % (env["elapsed"], env["samples"], env["turns"]),
    ]
    for node, cs in zip(env["selected"], env["cpus"]):
        diag.append("N%d CPUs %s" % (node, ",".join(map(str, cs))))
    diag.append("ISA     integer matches   max norm error")
    for k, v in env["checks"].items():
        diag.append(
            "%-7s %9s       %s"
            % (
                k,
                v.get("integer", "FAIL"),
                v.get("norm_max_abs", "-") if k not in ["i8mm", "svmm"] else "n/a",
            )
        )
    diag += ["", "Largest dispersion / forward-vs-reverse difference"]
    for r in sorted(noise, key=lambda r: -max(r["mad_pct"], 100 * r["drift"]))[:5]:
        diag.append(
            "%s %s B%d %s t%d    MAD %.1f%%   drift %.1f%%"
            % (r["kind"], r["label"], r["b"], r["isa"], r["threads"], r["mad_pct"], 100 * r["drift"])
        )
    for r in bad[:3]:
        diag.append("FAIL %s %s %s" % (r["op"], r["isa"], r["error"][:60]))
    extra = [
        "Deep run: row-shard controls in ms  | fixed ISA per B",
        "op      B   A        B        equal    double    equal gain  double gain",
    ]
    for kind in sorted({r["kind"] for r in rows if r["kind"].startswith("split-")}):
        for b in (1, 8):
            a, c, e, h = [get(kind, l, b) for l in ["A", "B", "equal", "double"]]
            extra.append(
                "%-7s %d %8s %8s %8s %8s %10s %10s"
                % (kind[6:], b, med(a), med(c), med(e), med(h), ratio(a, e), ratio(a, h))
            )
    cards = [
        ("核心对照", summary),
        ("访问方向与往返", fabric),
        ("指令集与算子", kernels),
        ("线程数扫描", scaling),
        ("双层前馈与流水线", stages),
        ("质量与环境", diag),
    ]
    if len(extra) > 2:
        cards.append(("不同矩阵的分片收益", extra))
    docs = []
    for i, (title, lines) in enumerate(cards, 1):
        body = "\n".join(lines) + "\n"
        (dest / ("%02d.txt" % i)).write_text("[%02d] " % i + body, encoding="utf8")
        docs.append("<section><h2>%02d　%s</h2><pre>%s</pre></section>" % (i, title, escape(body)))
    css = """*{box-sizing:border-box}body{margin:auto;padding:22px;background:#eef3f5;color:#143342;font:16px/1.55 system-ui,sans-serif;max-width:970px}
    h1{font-size:26px;margin:0}header,section{background:white;border-radius:12px;padding:20px 26px;margin:0 0 16px;break-inside:avoid}
    header{background:#113447;color:white}header p{margin:8px 0 0}h2{font-size:18px;color:#036c65;margin:0 0 12px}
    pre{font:16px/1.52 'Cascadia Mono',Consolas,monospace;overflow:auto;margin:0}
    .note{color:#ffd58b}a{color:#057069} @media(max-width:750px){body{padding:6px}section,header{padding:12px}pre{font-size:13px}}
    @media print{body{background:white;padding:0}pre{font-size:11pt}section{border:1px solid #ccc}}"""
    html = (
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
    <title>Nanbeige · 双 NUMA 诊断</title><style>"""
        + css
        + """</style><header><h1>Nanbeige　/　ARM 双 NUMA 诊断</h1>
    <p class="note">"""
        + escape(status)
        + """</p><p>使用合成输入。可选 G256 只更换部分矩阵和 FFN 权重。时间越低越好。增益超过 1 表示比对照快。优先截图 01、03、05，异常时加 02、04、06。</p></header>"""
    )
    html += (
        "".join(docs)
        + """<section><h2>读数说明</h2>
    <p>A、B 为选中节点。A@B 表示 A 计算、B 首触页。equal 在两节点平分与 A 相同的总线程数，double 两端各使用 A 的线程数。all-A 两端共同计算但页都在 A，stripe 逐页交错。</p>
    <p>每次调用先预热，再取每组平均时延的中位数。p95 来自这些组均值。MAD 超过 10% 或正反两轮中位数相差超过 20% 标为 JITTER。页命中低于 95% 或无法查看时，不能直接归因于 NUMA。访存位置仅代表来宾系统可见状态。</p>
    <p>FFN 流水线显示两个独立请求的稳态完成间隔。单条有依赖的序列请看 serial。B1 和 B8 表示一次计算 1 和 8 个位置。不能将 B8 除以耗时直接作为模型输出速度。</p>
    <a href="raw.csv">原始计时 CSV</a>　<a href="system.json">环境与校验</a>　<a href="cases.jsonl">完整记录</a></section></html>"""
    )
    (dest / "report.html").write_text(html, encoding="utf8")
