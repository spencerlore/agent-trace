import argparse
import json
import sys
from pathlib import Path

from .findings import CONTEXT_LIMIT, RULES
from .report import diff, diff_text, report, text
from .trace import read


class Trouble(Exception):
    pass


def load(path):
    try:
        run = read(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        raise Trouble(f"cannot read {path}: {e}") from None
    for n, what in run.problems:
        print(f"{path}, line {n}: {what}", file=sys.stderr)
    if not run.spans:
        raise Trouble(f"{path} has nothing in it that can be read")
    return run


def load_prices(path):
    try:
        prices = json.loads(Path(path).read_text(encoding="utf-8"))
        for p in prices.values():
            p["input"] + p["output"] + p.get("cached", 0)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise Trouble(f"{path} should be JSON like {{\"model-name\": {{\"input\": 1, \"cached\": 0.1, \"output\": 5}}}}, per million tokens") from None
    return prices


def rules(names):
    out = [n.strip() for n in names.split(",") if n.strip()]
    wrong = [n for n in out if n not in RULES]
    if wrong:
        raise argparse.ArgumentTypeError(f"no finding called {wrong[0]}. They are {', '.join(RULES)}")
    return out


def main(argv=None):
    p = argparse.ArgumentParser(prog="agent-trace", description="See where an AI agent's run spent its time and tokens, and where it got stuck.")
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("report", help="report on one run")
    r.add_argument("log")
    r.add_argument("--prices", help="a JSON file of prices per million tokens, to add up the cost")
    d = sub.add_parser("diff", help="compare two runs of the same task")
    d.add_argument("a")
    d.add_argument("b")
    for s in (r, d):
        s.add_argument("--format", choices=("text", "json"), default="text")
        s.add_argument("--context-limit", type=int, default=CONTEXT_LIMIT, metavar="TOKENS", help=f"input past this is worth a warning if it keeps growing (default {CONTEXT_LIMIT})")
        s.add_argument("--fail-on", type=rules, default=[], metavar="IDS", help="exit 1 if any of these findings turn up, like loop,repeat-failure" + (" (for diff, in b but not in a)" if s is d else ""))
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")  # a console that lacks a letter should not stop the report

    try:
        if args.command == "report":
            run = load(args.log)
            out = report(run, load_prices(args.prices) if args.prices else None, args.context_limit)
            found = out["findings"]
            shown = text(run, out, Path(args.log).name)
        else:
            out = diff(*(report(load(path), None, args.context_limit) for path in (args.a, args.b)))
            found = out["gained"]
            shown = diff_text(out, Path(args.a).name, Path(args.b).name)
    except Trouble as e:
        print(f"agent-trace: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, ensure_ascii=False) if args.format == "json" else shown)
    return 1 if any(f["id"] in args.fail_on for f in found) else 0


if __name__ == "__main__":
    sys.exit(main())
