def stretches(run):
    """Cut the run wherever something starts or ends: (from, to, is a model running, is a tool running)."""
    edges = []
    for s in run.spans:
        # A tool call that wraps a sub-agent is only waiting for it. What the sub-agent does is counted instead.
        if s.kind != "agent" and not s.wraps:
            edges += [(s.start, s.kind, 1), (s.end, s.kind, -1)]
    running, at = {"model": 0, "tool": 0}, run.start
    for ms, kind, change in sorted(edges):
        if ms > at:
            yield at, ms, running["model"] > 0, running["tool"] > 0
            at = ms
        running[kind] += change
    if run.end > at:
        yield at, run.end, False, False


def account(run):
    """Where the wall time went. The four parts never overlap, and add up to the whole."""
    out = {"wall": run.end - run.start, "model": 0, "tool": 0, "both": 0, "idle": 0}
    for a, b, model, tool in stretches(run):
        out["both" if model and tool else "model" if model else "tool" if tool else "idle"] += b - a
    return out


def gaps(run):
    out = []
    for a, b, model, tool in stretches(run):
        if not model and not tool:
            if out and out[-1][1] == a:
                out[-1][1] = b
            else:
                out.append([a, b])
    return out
