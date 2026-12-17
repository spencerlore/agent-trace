import json

# Rounding is done on whole numbers, so a report never depends on how a float happens to print.


def number(n):
    return f"{n:,}"


def seconds(ms):
    tenths = (ms + 50) // 100
    return f"{tenths // 10:,}.{tenths % 10} s"


def percent(part, whole):
    return f"{(200 * part + whole) // (2 * whole) if whole else 0}%"


def count(n, one):
    return f"{n} {one}" if n == 1 else f"{n} {one}s"


def short(text, most):
    return text if len(text) <= most else text[:most - 3] + "..."


def call_text(span, most=60):
    """A tool call the way you would write it: search(query="orders", limit=5)."""
    def show(v):
        return json.dumps(v, separators=(",", ":"), ensure_ascii=False)
    args = span.arguments
    if args is None:
        inner = ""
    elif isinstance(args, dict):
        inner = ", ".join(f"{k}={show(v)}" for k, v in args.items())
    else:
        inner = show(args)
    return short(f"{span.name}({inner})", most)
