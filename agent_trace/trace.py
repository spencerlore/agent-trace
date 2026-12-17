import json
from dataclasses import dataclass, field


@dataclass
class Span:
    kind: str           # model, tool or agent
    id: str
    parent: str | None  # what it ran inside, or None for the main agent
    name: str
    start: int
    end: int | None = None
    arguments: object = None
    ok: bool = True
    error: str | None = None
    result_bytes: int = 0
    tokens_in: int = 0  # everything sent, cached or not
    tokens_out: int = 0
    cached: int = 0
    stop: str | None = None
    done: bool = False
    depth: int = 0
    agent: str | None = None  # the sub-agent it belongs to, or None for the main one
    wraps: bool = False  # a tool call whose work is a sub-agent

    @property
    def ms(self):
        return self.end - self.start

    @property
    def call(self):
        """The tool and its arguments as one string, the same for the same call."""
        return f"{self.name} {json.dumps(self.arguments, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}"


@dataclass
class Run:
    spans: list = field(default_factory=list)     # in the order they ran, each after what it ran inside
    problems: list = field(default_factory=list)  # (line number, what is wrong with it)
    start: int = 0
    end: int = 0

    def by_agent(self, kind):
        """The steps of one kind under the agent that took them, in order."""
        out = {}
        for s in self.spans:
            if s.kind == kind:
                out.setdefault(s.agent, []).append(s)
        return out


def get(event, name, kind, default=...):
    value = event.get(name)
    if value is None:
        if default is ...:
            raise ValueError(f"no {name}")
        return default
    if kind is int and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
        raise ValueError(f"{name} should be a whole number")
    if kind is str and not isinstance(value, str) or kind is bool and not isinstance(value, bool):
        raise ValueError(f"{name} should be {'text' if kind is str else 'true or false'}")
    return value


def take(event, spans):
    """Start or finish a span from one line of the log."""
    if not isinstance(event, dict):
        raise ValueError("not an object")
    kind, _, edge = get(event, "type", str).partition("_")
    if kind not in ("model", "tool", "agent") or edge not in ("start", "end"):
        raise ValueError(f"unknown type {event['type']}")
    id, ms = get(event, "id", str), get(event, "ms", int)

    if edge == "start":
        if id in spans:
            raise ValueError(f"{id} has already started")
        parent = get(event, "parent", str, None)
        if parent is not None and (parent not in spans or spans[parent].kind == "model"):
            raise ValueError(f"its parent {parent} is not a tool call or an agent that has started")
        name = get(event, "name", str, "model" if kind == "model" else ...)
        spans[id] = Span(kind, id, parent, name, ms, arguments=event.get("arguments"))
        return

    s = spans.get(id)
    if s is None or s.kind != kind:
        raise ValueError(f"{id} ends but never started")
    if s.done:
        raise ValueError(f"{id} has already ended")
    if ms < s.start:
        raise ValueError(f"{id} ends before it starts")
    if kind == "model":
        got = {"tokens_in": get(event, "input_tokens", int), "tokens_out": get(event, "output_tokens", int),
               "cached": get(event, "cached_tokens", int, 0), "stop": get(event, "stop_reason", str)}
        if got["cached"] > got["tokens_in"]:
            raise ValueError("more cached_tokens than input_tokens")
    elif kind == "tool":
        got = {"ok": get(event, "ok", bool), "error": get(event, "error", str, None), "result_bytes": get(event, "result_bytes", int, 0)}
    else:
        got = {}
    for name, value in got.items():  # only once every field has been checked
        setattr(s, name, value)
    s.end, s.done = ms, True


def read(text):
    """Read a log. Lines that make no sense are listed and left out."""
    run, spans = Run(), {}
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            take(json.loads(line), spans)
        except json.JSONDecodeError:
            run.problems.append((n, "not JSON"))
        except ValueError as e:
            run.problems.append((n, str(e)))
    if not spans:
        return run

    run.start = min(s.start for s in spans.values())
    run.end = max(max(s.start, s.end or 0) for s in spans.values())
    inside = {}
    for s in spans.values():
        if not s.done:
            s.end = run.end  # still going when the log stops
        inside.setdefault(s.parent, []).append(s)
        if s.kind == "agent" and s.parent is not None and spans[s.parent].kind == "tool":
            spans[s.parent].wraps = True

    stack = sorted(inside.get(None, []), key=lambda s: s.start, reverse=True)
    while stack:
        s = stack.pop()
        run.spans.append(s)
        for c in sorted(inside.get(s.id, []), key=lambda c: c.start, reverse=True):
            c.depth, c.agent = s.depth + 1, s.id if s.kind == "agent" else s.agent
            stack.append(c)
    return run
