# Writes four made-up agent runs to examples/runs/. They are scripted: no model was called and
# no tool was run. The numbers are only meant to look like the real thing.
#   clean.jsonl     answers the question in a handful of steps
#   looping.jsonl   the same task, going round the same two calls until it is stopped
#   flaky.jsonl     a tool that times out three times in a row, and one huge result
#   subagent.jsonl  hands the research to a sub-agent, which runs two searches at once
import json
import random
import sys
from pathlib import Path


class Script:
    def __init__(self, seed):
        self.rng, self.ms, self.lines, self.n = random.Random(seed), 0, [], 0
        self.context = {None: 1800}  # tokens each agent sends: the prompt so far

    def emit(self, **event):
        self.lines.append(json.dumps(event))

    def id(self, kind):
        self.n += 1
        return f"{kind}{self.n}"

    def wait(self, low, high):
        self.ms += self.rng.randint(low, high)

    def model(self, stop="tool", agent=None, finish=True):
        id = self.id("m")
        self.emit(type="model_start", id=id, parent=agent, ms=self.ms)
        out = self.rng.randint(120, 520)
        self.wait(1200 + out * 4, 2400 + out * 8)
        if finish:
            tokens_in = self.context[agent]
            cached = tokens_in - self.rng.randint(300, 900) if tokens_in > 3000 else 0
            self.emit(type="model_end", id=id, ms=self.ms, input_tokens=tokens_in, cached_tokens=max(0, cached), output_tokens=out, stop_reason=stop)
            self.context[agent] += out
        self.wait(20, 90)

    def tool(self, name, arguments, result_bytes, ms, agent=None, error=None, end=True):
        id = self.id("t")
        self.emit(type="tool_start", id=id, parent=agent, name=name, arguments=arguments, ms=self.ms)
        if end:
            self.ms += ms + self.rng.randint(0, ms // 5)
            self.end_tool(id, result_bytes, error, agent)
        return id

    def end_tool(self, id, result_bytes, error, agent=None):
        self.emit(type="tool_end", id=id, ms=self.ms, ok=error is None, error=error, result_bytes=result_bytes)
        self.context[agent] += result_bytes // 4 + 40
        self.wait(10, 40)

    def text(self):
        return "\n".join(line.replace(', "parent": null', "").replace(', "error": null', "") for line in self.lines) + "\n"


QUERY = "SELECT order_id, promised, shipped FROM orders WHERE shipped > promised AND week = 48"


def clean(s):
    s.model()
    s.tool("search_docs", {"query": "late shipment definition"}, 3200, 700)
    s.model()
    s.tool("run_sql", {"sql": QUERY}, 5400, 1800)
    s.model()
    s.tool("read_file", {"path": "notes/carriers.md"}, 2600, 120)
    s.model()
    s.tool("write_file", {"path": "out/late-orders.md"}, 90, 150)
    s.model(stop="final")


def looping(s):
    s.model()
    s.tool("search_docs", {"query": "late shipment definition"}, 3200, 700)
    s.model()
    for _ in range(6):  # it never notices that it has read this before
        s.tool("search_docs", {"query": "orders shipped late week 48"}, 1500, 650)
        s.model()
        s.tool("read_file", {"path": "exports/orders-2026.csv"}, 30000, 300)
        s.model()
    # and then the harness stops it, mid-way through asking for the same search again
    s.tool("search_docs", {"query": "orders shipped late week 48"}, 0, 0, end=False)


def flaky(s):
    s.model()
    s.tool("run_sql", {"sql": QUERY}, 5400, 1800)
    s.model()
    for _ in range(3):
        s.tool("fetch_rates", {"currency": "EUR", "date": "2026-11-27"}, 0, 30000, error="timed out after 30 s")
        s.wait(200, 400)
    s.ms += 14000  # nothing happens: the tool runner backs off before trying again
    s.tool("fetch_rates", {"currency": "EUR", "date": "2026-11-27"}, 180, 900)
    s.model()
    s.tool("run_sql", {"sql": "SELECT * FROM order_lines WHERE week = 48"}, 120000, 4200)
    s.model()
    s.tool("write_file", {"path": "out/late-orders.md"}, 90, 150)
    s.model(stop="final")


def subagent(s):
    s.model()
    delegate = s.tool("delegate", {"agent": "researcher", "task": "find every order shipped late in week 48"}, 0, 0, end=False)
    s.wait(30, 80)
    agent = "a1"
    s.emit(type="agent_start", id=agent, parent=delegate, name="researcher", ms=s.ms)
    s.context[agent] = 2400
    s.model(agent=agent)
    for _ in range(3):
        # two searches at once
        start = s.ms
        a = s.tool("search_docs", {"query": s.rng.choice(["carrier delays", "warehouse backlog", "late shipment definition"])}, 0, 0, agent, end=False)
        s.ms = start + 40
        b = s.tool("run_sql", {"sql": QUERY}, 0, 0, agent, end=False)
        s.ms = start + 700 + s.rng.randint(0, 300)
        s.end_tool(a, 3200, None, agent)
        s.ms = start + 1700 + s.rng.randint(0, 400)
        s.end_tool(b, 5400, None, agent)
        s.model(agent=agent)
        s.model(agent=agent)
    s.model(stop="final", agent=agent)
    s.emit(type="agent_end", id=agent, ms=s.ms)
    s.wait(20, 60)
    s.end_tool(delegate, 1400, None)
    s.model()
    s.tool("write_file", {"path": "out/late-orders.md"}, 90, 150)
    s.model(stop="final")


if __name__ == "__main__":
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 48
    out = Path(__file__).parent / "runs"
    out.mkdir(exist_ok=True)
    for n, make in enumerate([clean, looping, flaky, subagent]):
        s = Script(seed + n)
        make(s)
        (out / f"{make.__name__}.jsonl").write_text(s.text(), encoding="utf-8", newline="\n")
        print(f"wrote {out / make.__name__}.jsonl, {len(s.lines)} events")
