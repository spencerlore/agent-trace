from .findings import CONTEXT_LIMIT, findings
from .times import account
from .words import call_text, count, number, percent, seconds, short

SLOWEST = 5
WIDTH = 50  # columns for the bars of the waterfall
BARS = {"model": "=", "tool": "#", "agent": "-"}


def cost(run, prices):
    """What the model calls cost, from the user's own prices per million tokens, and how many calls had no price."""
    total, missing = 0.0, 0
    for s in run.spans:
        if s.kind == "model" and s.done:
            p = prices.get(s.name) or prices.get("default")
            if p is None:
                missing += 1
            else:
                total += ((s.tokens_in - s.cached) * p["input"] + s.cached * p.get("cached", p["input"]) + s.tokens_out * p["output"]) / 1e6
    return {"total": round(total, 6), "unpriced_calls": missing}


def report(run, prices=None, context_limit=CONTEXT_LIMIT):
    """Everything there is to say about a run, as plain data."""
    models, tools = ([s for s in run.spans if s.kind == k] for k in ("model", "tool"))
    by_tool = {}
    for t in tools:
        row = by_tool.setdefault(t.name, {"name": t.name, "calls": 0, "failed": 0, "ms": 0, "result_bytes": 0})
        row["calls"] += 1
        row["failed"] += not t.ok
        row["ms"] += t.ms
        row["result_bytes"] += t.result_bytes
    out = {
        "time": account(run),
        "steps": {"model_calls": len(models), "tool_calls": len(tools), "failed_tool_calls": sum(not t.ok for t in tools),
                  "sub_agents": sum(s.kind == "agent" for s in run.spans), "unfinished": sum(not s.done for s in run.spans)},
        "tokens": {"input": sum(m.tokens_in for m in models), "cached": sum(m.cached for m in models), "output": sum(m.tokens_out for m in models)},
        "tools": sorted(by_tool.values(), key=lambda r: (-r["calls"], r["name"])),
        "slowest": [s.id for s in sorted((s for s in run.spans if s.kind != "agent" and not s.wraps), key=lambda s: (-s.ms, s.start))[:SLOWEST]],
        "findings": [{"id": f.id, "level": f.level, "about": f.about, "text": f.text, "spans": f.spans, "gaps": f.gaps} for f in findings(run, context_limit)],
        "spans": [{"id": s.id, "kind": s.kind, "name": s.name, "depth": s.depth, "start": s.start - run.start, "ms": s.ms, "done": s.done, "ok": s.ok} for s in run.spans],
        "problems": [{"line": n, "text": text} for n, text in run.problems],
    }
    if prices is not None:
        out["cost"] = cost(run, prices)
    return out


def turns(run):
    return {s.id: n for steps in run.by_agent("model").values() for n, s in enumerate(steps, 1)}


def title(s, turn):
    return f"{s.name}, turn {turn[s.id]}" if s.kind == "model" else call_text(s) if s.kind == "tool" else s.name


def waterfall(run):
    wall, turn = max(1, run.end - run.start), turns(run)
    lines = []
    for s in run.spans:
        a = min(WIDTH - 1, (s.start - run.start) * WIDTH // wall)
        b = max(a + 1, -((run.start - s.end) * WIDTH // wall))  # rounded up, so nothing is too short to see
        mark = "x" if not s.ok else BARS["agent" if s.wraps else s.kind]
        note = "" if s.done else "  still running"
        if s.kind == "model" and s.done:
            note = f"  {number(s.tokens_in)} in, {number(s.tokens_out)} out"
        elif s.error:
            note = f"  {s.error}"
        lines.append(f"{short('  ' * s.depth + title(s, turn), 34):34} |{' ' * a}{mark * (b - a)}{' ' * (WIDTH - b)}| {seconds(s.ms):>8}{note}")
    return "\n".join(lines)


def text(run, r, name):
    """The same report, to read."""
    t, steps, tokens = r["time"], r["steps"], r["tokens"]
    share = lambda k: f"{seconds(t[k]):>10}  {percent(t[k], t['wall']):>4}"  # noqa: E731
    failed = f" ({steps['failed_tool_calls']} failed)" if steps["failed_tool_calls"] else ""
    head = [count(steps["model_calls"], "model call"), count(steps["tool_calls"], "tool call") + failed]
    if steps["sub_agents"]:
        head.append(count(steps["sub_agents"], "sub-agent"))
    if steps["unfinished"]:
        head.append(f"{steps['unfinished']} still running when the log stops")
    out = [f"{name}: {', '.join(head)}", "",
           f"wall time     {seconds(t['wall']):>10}", f"  model only  {share('model')}", f"  tools only  {share('tool')}",
           f"  both        {share('both')}", f"  idle        {share('idle')}",
           f"tokens        {number(tokens['input'])} in ({number(tokens['cached'])} of them cached), {number(tokens['output'])} out"]
    if "cost" in r:
        missing = r["cost"]["unpriced_calls"]
        out.append(f"cost          {r['cost']['total']:.4f} at your prices" + (f", leaving out {count(missing, 'call')} with no price" if missing else ""))
    if r["tools"]:
        wide = max(len(x["name"]) for x in r["tools"])
        out += ["", "tools"] + [f"  {x['name']:{wide}}  {count(x['calls'], 'call'):>9}  {x['failed']:>3} failed ({percent(x['failed'], x['calls'])})  {seconds(x['ms']):>8}" for x in r["tools"]]
    by_id, turn = {s.id: s for s in run.spans}, turns(run)
    out += ["", "slowest steps"] + [f"  {seconds(by_id[i].ms):>8}  {title(by_id[i], turn)}" for i in r["slowest"]]
    out += ["", waterfall(run), f"{'':34}  = model   # tool   x failed tool   - sub-agent", ""]
    out += ["findings"] + [f"  {f['level']:5}  {f['id']}: {f['text']}" for f in r["findings"]] if r["findings"] else ["no findings"]
    return "\n".join(out)


def diff(a, b):
    """What changed from one report to another. A finding is the same if it has the same id and is about the same thing."""
    rows = [(name, r(a), r(b)) for name, r in {
        "wall_ms": lambda r: r["time"]["wall"], "model_ms": lambda r: r["time"]["model"] + r["time"]["both"],
        "tool_ms": lambda r: r["time"]["tool"] + r["time"]["both"], "idle_ms": lambda r: r["time"]["idle"],
        "model_calls": lambda r: r["steps"]["model_calls"], "tool_calls": lambda r: r["steps"]["tool_calls"],
        "failed_tool_calls": lambda r: r["steps"]["failed_tool_calls"], "input_tokens": lambda r: r["tokens"]["input"],
        "cached_tokens": lambda r: r["tokens"]["cached"], "output_tokens": lambda r: r["tokens"]["output"]}.items()]
    keys = [{(f["id"], f["about"]): f for f in r["findings"]} for r in (a, b)]
    return {"numbers": [{"name": name, "a": x, "b": y, "change": y - x} for name, x, y in rows],
            "gained": [f for k, f in keys[1].items() if k not in keys[0]], "lost": [f for k, f in keys[0].items() if k not in keys[1]]}


def diff_text(d, a, b):
    def show(name, n):
        return seconds(n) if name.endswith("_ms") else number(n)
    cells = [["", a, b, "change"]]
    for r in d["numbers"]:
        sign = "+" if r["change"] > 0 else "-" if r["change"] < 0 else ""
        cells.append([r["name"].removesuffix("_ms").replace("_", " "), show(r["name"], r["a"]), show(r["name"], r["b"]), sign + show(r["name"], abs(r["change"]))])
    wide = [max(len(row[i]) for row in cells) for i in range(4)]
    out = ["  ".join([row[0].ljust(wide[0]), *(c.rjust(w) for c, w in zip(row[1:], wide[1:]))]) for row in cells]
    for word in ("gained", "lost"):
        out += ["", f"findings {word}"] + [f"  {f['level']:5}  {f['id']}: {f['text']}" for f in d[word]] if d[word] else []
    return "\n".join(out)
