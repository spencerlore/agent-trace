from dataclasses import dataclass, field
from .times import gaps
from .words import call_text, count, number, percent, seconds

RULES = {
    "no-answer": "error",        # the run ended without a final answer
    "loop": "error",             # the same calls over and over
    "repeat-failure": "error",   # the same call failing again and again
    "context-growth": "warn",    # each turn sends more than the last, past a limit
    "large-result": "warn",      # one tool result far bigger than the rest
    "idle-gap": "warn",          # a long time with nothing running
    "heavy-subagent": "info",    # a sub-agent took most of the tokens
}
TIMES_ROUND = 3             # a loop, or a call that keeps failing, has gone round this often
LONGEST_LOOP = 4            # calls
CONTEXT_LIMIT = 50_000      # tokens
GROWING_TURNS = 5
LARGE_BYTES, LARGE_TIMES = 10_000, 10
IDLE_MS = 10_000


@dataclass
class Finding:
    id: str
    about: str  # the tool, agent or thing it is about, so two runs can be compared
    text: str
    spans: list = field(default_factory=list)
    gaps: list = field(default_factory=list)

    @property
    def level(self):
        return RULES[self.id]


def rounds(calls):
    """Stretches where the same 1 to 4 calls are made over and over: (start, length, times)."""
    at = 0
    while at < len(calls):
        best = None
        for size in range(1, LONGEST_LOOP + 1):
            times = 1
            while calls[at:at + size] == calls[at + size * times:at + size * (times + 1)]:
                times += 1
            if times >= TIMES_ROUND and (best is None or size * times > best[0] * best[1]):
                best = size, times
        if best:
            yield at, *best
            at += best[0] * best[1]
        else:
            at += 1


def no_answer(run):
    turns = run.by_agent("model").get(None, [])
    if not turns:
        return [Finding("no-answer", "run", "The main agent never called a model.")]
    last = turns[-1]
    going = next((s for s in run.spans if s.kind == "tool" and not s.done and s.agent is None), None)
    if not last.done:
        why = "The log stops in the middle of a model call."
    elif going:
        why = f"The log stops while {going.name} is still running."
    elif last.stop == "final":
        return []
    elif last.stop == "length":
        why = "The last answer was cut off for being too long."
    elif last.stop == "tool":
        why = "The run ends with the model asking for a tool. It never gave a final answer."
    else:
        why = f"The last model call stopped with {last.stop}, not a final answer."
    return [Finding("no-answer", "run", why, [going.id if going and last.done else last.id])]


def loops_and_failures(run):
    out = []
    for calls in run.by_agent("tool").values():
        # A call that worked and one that failed are different, so a retry that gets there is no loop.
        for at, size, times in rounds([(c.call, c.ok) for c in calls]):
            part, ids = calls[at:at + size], [c.id for c in calls[at:at + size * times]]
            if size == 1 and not part[0].ok:
                why = f" ({part[0].error})" if part[0].error else ""
                out.append(Finding("repeat-failure", part[0].name, f"{call_text(part[0])} failed {times} times in a row with nothing changed{why}.", ids))
            elif size == 1:
                out.append(Finding("loop", part[0].name, f"{call_text(part[0])} was called {times} times in a row with the same arguments.", ids))
            else:
                names = ", ".join(c.name for c in part)
                out.append(Finding("loop", names, f"The same {size} calls ({names}) were made {times} times over.", ids))
    return out


def context_growth(run, limit):
    out = []
    for turns in run.by_agent("model").values():
        turns, at = [t for t in turns if t.done], 0
        while at < len(turns):
            end = at + 1
            while end < len(turns) and turns[end].tokens_in > turns[end - 1].tokens_in:
                end += 1
            first, last = turns[at], turns[end - 1]
            if end - at >= GROWING_TURNS and last.tokens_in > limit:
                out.append(Finding("context-growth", "context", f"Input grew on every one of {end - at} turns, from {number(first.tokens_in)} to {number(last.tokens_in)} tokens.", [t.id for t in turns[at:end]]))
            at = end
    return out


def large_result(run):
    tools = sorted((s for s in run.spans if s.kind == "tool" and s.done and s.ok), key=lambda s: -s.result_bytes)
    if len(tools) < 4:
        return []
    big, next = tools[0], tools[1].result_bytes
    if big.result_bytes < LARGE_BYTES or big.result_bytes < LARGE_TIMES * next:
        return []
    than = f"{big.result_bytes // next} times the next biggest" if next else "and the rest returned nothing"
    return [Finding("large-result", big.name, f"{call_text(big)} returned {number(big.result_bytes)} bytes, {than}.", [big.id])]


def idle_gap(run):
    long = [g for g in gaps(run) if g[1] - g[0] >= IDLE_MS]
    if not long:
        return []
    total, longest = sum(b - a for a, b in long), max(b - a for a, b in long)
    text = f"Nothing ran for {seconds(total)}." if len(long) == 1 else f"Nothing ran for {seconds(total)}, in {len(long)} gaps. The longest was {seconds(longest)}."
    return [Finding("idle-gap", "idle", text, gaps=[[a - run.start, b - run.start] for a, b in long])]


def heavy_subagent(run):
    spans = {s.id: s for s in run.spans}
    total = sum(s.tokens_in + s.tokens_out for s in run.spans)
    used, out = {}, []
    for s in run.spans:
        at = s.parent
        while at is not None:  # a step counts towards every agent it is inside
            used[at] = used.get(at, 0) + s.tokens_in + s.tokens_out
            at = spans[at].parent
    heavy = [s for s in run.spans if s.kind == "agent" and used.get(s.id, 0) * 2 > total]
    for s in heavy[:1]:  # any others are inside it
        steps = sum(t.kind == "model" and t.agent == s.id for t in run.spans)
        out.append(Finding("heavy-subagent", s.name, f"The sub-agent {s.name} took {percent(used[s.id], total)} of all tokens, {number(used[s.id])} in {count(steps, 'model call')} of its own.", [s.id]))
    return out


def findings(run, context_limit=CONTEXT_LIMIT):
    found = [*no_answer(run), *loops_and_failures(run), *context_growth(run, context_limit), *large_result(run), *idle_gap(run), *heavy_subagent(run)]
    return sorted(found, key=lambda f: ["error", "warn", "info"].index(f.level))
