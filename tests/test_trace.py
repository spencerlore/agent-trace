import contextlib
import io
import json
import random
import tempfile
import unittest
from pathlib import Path

from agent_trace import diff, findings, read, report
from agent_trace.__main__ import main
from agent_trace.times import account, gaps

EXAMPLES = Path(__file__).parent.parent / "examples" / "runs"


class Log:
    """Writes a log in a few words: log.model(0, 2000, 1500, 300).tool(...)."""

    def __init__(self):
        self.lines, self.n = [], 0

    def add(self, **event):
        self.lines.append(json.dumps({k: v for k, v in event.items() if v is not None}))
        return self

    def model(self, start, end, tokens_in=1000, tokens_out=100, stop="tool", parent=None, cached=None):
        self.n += 1
        self.add(type="model_start", id=f"m{self.n}", parent=parent, ms=start)
        if end is not None:
            self.add(type="model_end", id=f"m{self.n}", ms=end, input_tokens=tokens_in, output_tokens=tokens_out, cached_tokens=cached, stop_reason=stop)
        return self

    def tool(self, start, end, name="search", arguments=None, ok=True, error=None, result_bytes=500, parent=None, id=None):
        self.n += 1
        id = id or f"t{self.n}"
        self.add(type="tool_start", id=id, parent=parent, name=name, arguments=arguments if arguments is not None else {"q": "x"}, ms=start)
        if end is not None:
            self.add(type="tool_end", id=id, ms=end, ok=ok, error=error, result_bytes=result_bytes)
        return self

    def agent(self, id, start, end, parent, name="helper"):
        self.add(type="agent_start", id=id, parent=parent, name=name, ms=start)
        if end is not None:
            self.add(type="agent_end", id=id, ms=end)
        return self

    def run(self):
        return read("\n".join(self.lines))

    def found(self):
        return [(f.id, f.about) for f in findings(self.run())]


def ids(log):
    return [f[0] for f in log.found()]


class Reading(unittest.TestCase):
    def test_spans_and_nesting(self):
        log = Log().model(0, 1000).tool(1000, 5000, name="delegate", id="d")
        log.agent("a", 1100, 4900, "d").model(1200, 2000, parent="a").tool(2000, 2500, parent="a").model(2500, 4800, stop="final", parent="a")
        log.model(5000, 6000, stop="final")
        run = log.run()
        self.assertEqual([(s.id, s.depth, s.agent) for s in run.spans],
                         [("m1", 0, None), ("d", 0, None), ("a", 1, None), ("m3", 2, "a"), ("t4", 2, "a"), ("m5", 2, "a"), ("m6", 0, None)])
        self.assertTrue(run.spans[1].wraps)
        self.assertEqual((run.start, run.end), (0, 6000))
        self.assertEqual(run.problems, [])

    def test_bad_lines_are_listed_by_number_and_left_out(self):
        text = "\n".join([
            '{"type": "model_start", "id": "m1", "ms": 0}',
            "not json",
            '{"type": "model_end", "id": "m1", "ms": 900, "input_tokens": 10, "output_tokens": 5, "stop_reason": "final"}',
            "",
            '{"type": "tool_end", "id": "nope", "ms": 1}',
            '{"type": "model_start", "id": "m1", "ms": 5}',
            '{"type": "tool_start", "id": "t1", "ms": "soon", "name": "x"}',
            '{"type": "tool_start", "id": "t2", "ms": 10}',
            '{"type": "tool_start", "id": "t3", "ms": 10, "name": "x", "parent": "m1"}',
            '{"type": "model_start", "id": "m2", "ms": 1000}',
            '{"type": "model_end", "id": "m2", "ms": 1100, "input_tokens": 10, "output_tokens": 5, "cached_tokens": 11, "stop_reason": "final"}',
            '{"type": "model_end", "id": "m2", "ms": 900, "input_tokens": 10, "output_tokens": 5, "stop_reason": "final"}',
            '{"type": "dance", "id": "x", "ms": 1}',
            "[1, 2]",
            '{"type": "model_end", "id": "m1", "ms": 950, "input_tokens": 10, "output_tokens": 5, "stop_reason": "final"}',
            '{"type": "model_start", "id": "m3", "ms": true}',
        ])
        run = read(text)
        self.assertEqual(run.problems, [
            (2, "not JSON"), (5, "nope ends but never started"), (6, "m1 has already started"), (7, "ms should be a whole number"),
            (8, "no name"), (9, "its parent m1 is not a tool call or an agent that has started"), (11, "more cached_tokens than input_tokens"),
            (12, "m2 ends before it starts"), (13, "unknown type dance"), (14, "not an object"), (15, "m1 has already ended"),
            (16, "ms should be a whole number")])
        self.assertEqual([(s.id, s.done, s.end) for s in run.spans], [("m1", True, 900), ("m2", False, 1000)])

    def test_an_unfinished_run_still_reports(self):
        run = Log().model(0, 1000).tool(1000, 3000).model(3000, None).tool(500, None, name="slow").run()
        r = report(run)
        self.assertEqual(r["steps"]["unfinished"], 2)
        self.assertEqual(r["time"]["wall"], 3000)
        self.assertEqual([(s["id"], s["ms"], s["done"]) for s in r["spans"]], [("m1", 1000, True), ("t4", 2500, False), ("t2", 2000, True), ("m3", 0, False)])
        self.assertIn("no-answer", [f["id"] for f in r["findings"]])

    def test_nothing_readable(self):
        self.assertEqual(read("").spans, [])
        self.assertEqual(read("{}\n").problems, [(1, "no type")])


class Time(unittest.TestCase):
    def test_overlaps_are_counted_once(self):
        # model 0-4, tool 2-6, tool 3-5 (parallel), nothing 6-8, model 8-10
        log = Log().model(0, 4000).tool(2000, 6000).tool(3000, 5000).model(8000, 10000, stop="final")
        self.assertEqual(account(log.run()), {"wall": 10000, "model": 4000, "tool": 2000, "both": 2000, "idle": 2000})
        self.assertEqual(gaps(log.run()), [[6000, 8000]])

    def test_a_sub_agent_counts_and_its_wrapper_does_not(self):
        log = Log().tool(0, 10000, name="delegate", id="d").agent("a", 0, 10000, "d").model(1000, 3000, parent="a").tool(3000, 4000, parent="a")
        self.assertEqual(account(log.run()), {"wall": 10000, "model": 2000, "tool": 1000, "both": 0, "idle": 7000})

    def test_it_all_adds_up(self):
        rng = random.Random(7)
        for _ in range(300):
            log = Log()
            for _ in range(rng.randrange(1, 12)):
                start = rng.randrange(0, 5000)
                end = start + rng.randrange(0, 3000) if rng.random() < 0.9 else None
                log.model(start, end) if rng.random() < 0.5 else log.tool(start, end)
            run = log.run()
            t = account(run)
            self.assertEqual(t["model"] + t["tool"] + t["both"] + t["idle"], t["wall"])
            self.assertEqual(t["wall"], run.end - run.start)
            # and the same, checked one millisecond at a time
            spans = [(s.kind, s.start, s.end) for s in run.spans]
            want = {"model": 0, "tool": 0, "both": 0, "idle": 0}
            for ms in range(run.start, run.end):
                kinds = {k for k, a, b in spans if a <= ms < b}
                want["both" if len(kinds) == 2 else kinds.pop() if kinds else "idle"] += 1
            self.assertEqual({k: t[k] for k in want}, want)
            self.assertEqual(sum(b - a for a, b in gaps(run)), t["idle"])


class Findings(unittest.TestCase):
    def test_a_clean_run_has_none(self):
        log = Log().model(0, 1000).tool(1000, 2000).model(2000, 3000).tool(3000, 3500, name="read").model(3500, 4000, stop="final")
        self.assertEqual(log.found(), [])

    def test_no_answer(self):
        self.assertEqual(ids(Log().model(0, 1000).tool(1000, 2000)), ["no-answer"])
        self.assertEqual(ids(Log().model(0, 1000, stop="length")), ["no-answer"])
        self.assertEqual(ids(Log().model(0, None)), ["no-answer"])
        self.assertEqual(ids(Log().tool(0, 1000)), ["no-answer"])
        self.assertIn("still running", findings(Log().model(0, 1000).tool(1000, None, name="fetch").run())[0].text)

    def test_loops(self):
        log = Log()
        for n in range(3):
            log.tool(n * 10, n * 10 + 5, arguments={"q": "same"})
        self.assertEqual(log.model(100, 200, stop="final").found(), [("loop", "search")])
        log = Log()
        for n in range(3):
            log.tool(n * 10, n * 10 + 1, name="search").tool(n * 10 + 2, n * 10 + 3, name="read")
        self.assertEqual(log.model(100, 200, stop="final").found(), [("loop", "search, read")])

    def test_repeats_that_are_not_loops(self):
        log = Log()
        for n in range(4):  # run the tests, change something, run them again
            log.tool(n * 10, n * 10 + 1, name="test", arguments={}).tool(n * 10 + 2, n * 10 + 3, name="edit", arguments={"n": n})
        log.tool(50, 51).tool(52, 53).model(100, 200, stop="final")  # only twice
        self.assertEqual(log.found(), [])

    def test_a_retry_that_works_is_fine(self):
        log = Log().tool(0, 1, ok=False).tool(2, 3, ok=False).tool(4, 5).model(10, 20, stop="final")
        self.assertEqual(log.found(), [])

    def test_repeated_failure(self):
        log = Log()
        for n in range(3):
            log.tool(n * 10, n * 10 + 5, name="fetch", ok=False, error="timed out")
        found = findings(log.model(100, 200, stop="final").run())
        self.assertEqual([(f.id, f.about) for f in found], [("repeat-failure", "fetch")])
        self.assertIn("(timed out)", found[0].text)
        self.assertEqual(found[0].spans, ["t1", "t2", "t3"])

    def test_failures_with_something_between_are_not_repeated(self):
        log = Log()
        for n in range(3):
            log.tool(n * 10, n * 10 + 5, name="fetch", ok=False).tool(n * 10 + 6, n * 10 + 7, name="look", arguments={"n": n})
        self.assertEqual(log.model(100, 200, stop="final").found(), [])

    def test_each_agent_is_looked_at_on_its_own(self):
        log = Log().tool(0, 1000, name="delegate", id="d").agent("a", 0, 1000, "d").tool(1, 2, parent="a").tool(3, 4).tool(5, 6, parent="a")
        self.assertEqual(log.model(2000, 3000, stop="final").found(), [])

    def test_context_growth(self):
        log = Log()
        for n in range(6):
            log.model(n * 10, n * 10 + 5, tokens_in=10_000 * (n + 1))
        self.assertEqual(ids(log.model(100, 200, tokens_in=1000, stop="final")), ["context-growth"])
        self.assertEqual(Log().model(0, 1, tokens_in=60_000).model(2, 3, tokens_in=70_000, stop="final").found(), [])
        log = Log()
        for n in range(6):  # growing, but never past the limit
            log.model(n * 10, n * 10 + 5, tokens_in=1000 * (n + 1), stop="final")
        self.assertEqual(log.found(), [])
        self.assertEqual([f.id for f in findings(log.run(), context_limit=5000)], ["context-growth"])

    def test_large_result(self):
        log = Log().tool(0, 1, result_bytes=200).tool(2, 3, result_bytes=900).tool(4, 5, result_bytes=40_000, name="dump").tool(6, 7, result_bytes=3000)
        self.assertEqual(log.model(10, 20, stop="final").found(), [("large-result", "dump")])
        log = Log().tool(0, 1, result_bytes=200).tool(2, 3, result_bytes=9000, name="a").tool(4, 5, result_bytes=40_000, name="b").tool(6, 7, result_bytes=3000)
        self.assertEqual(log.model(10, 20, stop="final").found(), [])  # not far enough ahead of the next
        log = Log().tool(0, 1, result_bytes=0, name="a").tool(2, 3, result_bytes=0, name="b").tool(4, 5, result_bytes=9_999).tool(6, 7, result_bytes=0)
        self.assertEqual(log.model(10, 20, stop="final").found(), [])  # not big enough to matter

    def test_idle_gap(self):
        found = findings(Log().model(0, 1000).tool(12_000, 13_000).model(13_000, 14_000, stop="final").run())
        self.assertEqual([(f.id, f.gaps) for f in found], [("idle-gap", [[1000, 12000]])])
        self.assertEqual(Log().model(0, 1000).tool(10_999, 13_000).model(13_000, 14_000, stop="final").found(), [])

    def test_heavy_subagent(self):
        log = Log().model(0, 10, tokens_in=1000).tool(10, 100, name="delegate", id="d").agent("a", 10, 100, "d", name="research")
        log.model(20, 50, tokens_in=3000, parent="a").model(50, 90, tokens_in=4000, stop="final", parent="a").model(100, 110, stop="final")
        self.assertEqual(log.found(), [("heavy-subagent", "research")])
        log = Log().model(0, 10, tokens_in=9000).tool(10, 100, name="delegate", id="d").agent("a", 10, 100, "d")
        self.assertEqual(log.model(20, 50, tokens_in=3000, parent="a", stop="final").model(100, 110, stop="final").found(), [])

    def test_the_examples(self):
        found = {p.stem: {f.id for f in findings(read(p.read_text()))} for p in EXAMPLES.glob("*.jsonl")}
        self.assertEqual(found, {"clean": set(), "looping": {"loop", "no-answer", "context-growth"},
                                 "flaky": {"repeat-failure", "large-result", "idle-gap"}, "subagent": {"heavy-subagent"}})


class Reports(unittest.TestCase):
    def test_summary(self):
        log = Log().model(0, 1000, 1000, 100, cached=600).tool(1000, 1500, ok=False, error="no").tool(1500, 2000).tool(2000, 2100, name="read")
        r = report(log.model(2100, 3000, 1500, 50, stop="final").run(), prices={"model": {"input": 3, "cached": 0.3, "output": 15}})
        self.assertEqual(r["tokens"], {"input": 2500, "cached": 600, "output": 150})
        self.assertEqual(r["tools"], [{"name": "search", "calls": 2, "failed": 1, "ms": 1000, "result_bytes": 1000},
                                      {"name": "read", "calls": 1, "failed": 0, "ms": 100, "result_bytes": 500}])
        self.assertEqual(r["slowest"][:2], ["m1", "m5"])
        self.assertEqual(r["cost"], {"total": round((1900 * 3 + 600 * 0.3 + 150 * 15) / 1e6, 6), "unpriced_calls": 0})
        self.assertEqual(report(log.run(), prices={"other": {"input": 1, "output": 1}})["cost"], {"total": 0.0, "unpriced_calls": 2})

    def test_diff(self):
        a = report(read((EXAMPLES / "clean.jsonl").read_text()))
        b = report(read((EXAMPLES / "looping.jsonl").read_text()))
        d = diff(a, b)
        self.assertEqual({f["id"] for f in d["gained"]}, {"loop", "no-answer", "context-growth"})
        self.assertEqual(d["lost"], [])
        calls = next(r for r in d["numbers"] if r["name"] == "tool_calls")
        self.assertEqual((calls["a"], calls["b"], calls["change"]), (4, 14, 10))
        back = diff(b, a)
        self.assertEqual((back["gained"], {f["id"] for f in back["lost"]}), ([], {"loop", "no-answer", "context-growth"}))


class CommandLine(unittest.TestCase):
    def run_it(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_report(self):
        code, out, err = self.run_it("report", EXAMPLES / "looping.jsonl")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("looping.jsonl: 14 model calls, 14 tool calls, 1 still running when the log stops", out)
        self.assertIn("error  loop: The same 2 calls (search_docs, read_file) were made 6 times over.", out)
        code, out, _ = self.run_it("report", EXAMPLES / "looping.jsonl", "--format", "json")
        self.assertEqual(json.loads(out)["steps"]["tool_calls"], 14)

    def test_exit_codes(self):
        self.assertEqual(self.run_it("report", EXAMPLES / "looping.jsonl", "--fail-on", "loop,repeat-failure")[0], 1)
        self.assertEqual(self.run_it("report", EXAMPLES / "flaky.jsonl", "--fail-on", "loop")[0], 0)
        self.assertEqual(self.run_it("report", EXAMPLES / "clean.jsonl", "--fail-on", "loop,repeat-failure,no-answer")[0], 0)
        self.assertEqual(self.run_it("diff", EXAMPLES / "clean.jsonl", EXAMPLES / "looping.jsonl", "--fail-on", "loop")[0], 1)
        self.assertEqual(self.run_it("diff", EXAMPLES / "looping.jsonl", EXAMPLES / "clean.jsonl", "--fail-on", "loop")[0], 0)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            main(["report", str(EXAMPLES / "clean.jsonl"), "--fail-on", "loops"])
        self.assertEqual(e.exception.code, 2)
        self.assertEqual(self.run_it("report", EXAMPLES / "nothing.jsonl")[0], 2)

    def test_bad_lines_go_to_stderr(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.jsonl"
            path.write_text((EXAMPLES / "clean.jsonl").read_text() + "oops\n")
            code, out, err = self.run_it("report", path)
            self.assertEqual(code, 0)
            self.assertEqual(err, f"{path}, line 19: not JSON\n")
            path.write_text("oops\n")
            self.assertEqual(self.run_it("report", path)[2].splitlines()[-1], f"agent-trace: {path} has nothing in it that can be read")
            (Path(d) / "prices.json").write_text('{"model": {"input": 1}}')
            self.assertEqual(self.run_it("report", EXAMPLES / "clean.jsonl", "--prices", Path(d) / "prices.json")[0], 2)


if __name__ == "__main__":
    unittest.main()
