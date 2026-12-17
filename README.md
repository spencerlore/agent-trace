# agent-trace

Reads the log of an AI agent's run and tells you where the time and the tokens went, and where
the agent got stuck: going round in circles, retrying a call that keeps failing, letting its
context grow without end, or stopping without an answer.

It reads its own small log format, described below, one event per line. It does not read any
particular framework's logs. To use it, have your agent (or whatever runs it) write these lines,
or convert what you have.

## Use it

Needs Python 3.11 or newer and nothing else. From a copy of this repo:

```
pip install .
```

Or skip the install and run it from the repo folder as `python -m agent_trace`.

`examples/make_runs.py` writes four made-up runs to `examples/runs/`. They are scripted: no model
was called and no tool was run, and the numbers only have to look about right. `looping.jsonl`
is a run that goes round the same two calls until it is stopped:

```
$ agent-trace report examples/runs/looping.jsonl
looping.jsonl: 14 model calls, 14 tool calls, 1 still running when the log stops

wall time         59.4 s
  model only      51.3 s   86%
  tools only       6.9 s   12%
  both             0.0 s    0%
  idle             1.3 s    2%
tokens        353,664 in (341,109 of them cached), 4,626 out

tools
  search_docs    8 calls    0 failed (0%)     4.9 s
  read_file      6 calls    0 failed (0%)     2.0 s

slowest steps
     5.5 s  model, turn 2
     4.7 s  model, turn 7
     4.6 s  model, turn 14
     4.1 s  model, turn 5
     4.1 s  model, turn 10

model, turn 1                      |===                                               |    2.5 s  1,800 in, 154 out
search_docs(query="late shipmen... |  #                                               |    0.7 s
model, turn 2                      |  ======                                          |    5.5 s  2,794 in, 505 out
search_docs(query="orders shipp... |       ##                                         |    0.7 s
model, turn 3                      |        ===                                       |    3.3 s  3,714 in, 142 out
read_file(path="exports/orders-... |          ##                                      |    0.3 s
model, turn 4                      |           ===                                    |    3.1 s  11,396 in, 143 out
search_docs(query="orders shipp... |             ##                                   |    0.7 s
model, turn 5                      |              ====                                |    4.1 s  11,954 in, 428 out
read_file(path="exports/orders-... |                 ##                               |    0.3 s
model, turn 6                      |                  ===                             |    2.8 s  19,922 in, 247 out
search_docs(query="orders shipp... |                    ##                            |    0.7 s
model, turn 7                      |                     =====                        |    4.7 s  20,584 in, 515 out
read_file(path="exports/orders-... |                         #                        |    0.4 s
model, turn 8                      |                         ====                     |    3.2 s  28,639 in, 437 out
search_docs(query="orders shipp... |                            #                     |    0.7 s
model, turn 9                      |                            ====                  |    3.5 s  29,491 in, 514 out
read_file(path="exports/orders-... |                                #                 |    0.3 s
model, turn 10                     |                                ====              |    4.1 s  37,545 in, 392 out
search_docs(query="orders shipp... |                                   ##             |    0.7 s
model, turn 11                     |                                    ====          |    4.0 s  38,352 in, 250 out
read_file(path="exports/orders-... |                                       ##         |    0.3 s
model, turn 12                     |                                        ===       |    2.3 s  46,142 in, 257 out
search_docs(query="orders shipp... |                                          #       |    0.7 s
model, turn 13                     |                                          ====    |    3.6 s  46,814 in, 163 out
read_file(path="exports/orders-... |                                             ##   |    0.3 s
model, turn 14                     |                                              ====|    4.6 s  54,517 in, 479 out
search_docs(query="orders shipp... |                                                 #|    0.0 s  still running
                                    = model   # tool   x failed tool   - sub-agent

findings
  error  no-answer: The log stops while search_docs is still running.
  error  loop: The same 2 calls (search_docs, read_file) were made 6 times over.
  warn   context-growth: Input grew on every one of 14 turns, from 1,800 to 54,517 tokens.
```

The bars are a waterfall: time runs left to right, the whole width is the whole run.

The flaky run has a tool that times out three times in a row:

```
$ agent-trace report examples/runs/flaky.jsonl
...
findings
  error  repeat-failure: fetch_rates(currency="EUR", date="2026-11-27") failed 3 times in a row with nothing changed (timed out after 30 s).
  warn   large-result: run_sql(sql="SELECT * FROM order_lines WHERE week = 48") returned 120,000 bytes, 22 times the next biggest.
  warn   idle-gap: Nothing ran for 14.2 s.
```

`diff` compares two runs of the same task:

```
$ agent-trace diff examples/runs/clean.jsonl examples/runs/looping.jsonl
                   clean.jsonl  looping.jsonl    change
wall                    21.2 s         59.4 s   +38.2 s
model                   17.9 s         51.3 s   +33.3 s
tool                     3.0 s          6.9 s    +3.9 s
idle                     0.3 s          1.3 s    +1.0 s
model calls                  5             14        +9
tool calls                   4             14       +10
failed tool calls            0              0         0
input tokens            21,999        353,664  +331,665
cached tokens           17,096        341,109  +324,013
output tokens            1,749          4,626    +2,877

findings gained
  error  no-answer: The log stops while search_docs is still running.
  error  loop: The same 2 calls (search_docs, read_file) were made 6 times over.
  warn   context-growth: Input grew on every one of 14 turns, from 1,800 to 54,517 tokens.
```

Options:

- `--format json` prints everything as JSON instead: the summary, every step with its start and
  length, and the findings with the ids of the steps they are about.
- `--fail-on loop,repeat-failure` exits with 1 if any of those findings turn up, to stop a
  pipeline. For `diff` it counts the findings the second run has and the first did not.
- `--context-limit 50000` the input size, in tokens, past which steady growth is worth a warning.
- `--prices prices.json` adds up the cost. There are no prices built in. The file gives prices
  per million tokens by model name, with `default` for anything not named:
  `{"default": {"input": 3, "cached": 0.3, "output": 15}}`.

Lines that cannot be read are listed on stderr with their line number and left out, and the rest
is still reported. A log that stops in the middle, with steps that never ended, is fine too: they
are taken to run until the last thing in the log.

## The log

JSON Lines, one event per line. Every event has a `type`, an `id` and `ms`, a time in whole
milliseconds (from anything you like, as long as it is the same clock for the whole run).

| type | also has |
|---|---|
| `model_start` | `name` (the model, optional), `parent` |
| `model_end` | `input_tokens`, `output_tokens`, `cached_tokens` (optional), `stop_reason` |
| `tool_start` | `name`, `arguments` (any JSON), `parent` |
| `tool_end` | `ok` (true or false), `error` (optional text), `result_bytes` (optional) |
| `agent_start` | `name`, `parent` |
| `agent_end` | nothing more |

- An `_end` has the same `id` as its `_start`.
- `parent` is the id of the tool call or agent a step ran inside. Leave it out for the main agent.
  A sub-agent's parent is usually the tool call that started it.
- `input_tokens` is everything sent to the model, cached or not; `cached_tokens` is how many of
  those came from a cache.
- `stop_reason` is `final` when the model gave its answer, `tool` when it asked for tools, and
  `length` when it was cut off. Anything else is kept and taken as not a final answer.

```
{"type": "model_start", "id": "m1", "ms": 0}
{"type": "model_end", "id": "m1", "ms": 4092, "input_tokens": 1800, "output_tokens": 400, "stop_reason": "tool"}
{"type": "tool_start", "id": "t2", "name": "search_docs", "arguments": {"query": "late shipment definition"}, "ms": 4128}
{"type": "tool_end", "id": "t2", "ms": 4964, "ok": true, "result_bytes": 3200}
```

## How it works

Time is cut wherever any step starts or ends, and each piece is counted once: model only, tools
only, both at once, or idle. The four add up to the wall time exactly. A tool call whose work is
a sub-agent is not counted as tool time, since it is only waiting; what the sub-agent does is
counted instead.

The findings, each with an id that stays the same so you can filter on it:

| id | level | fires when |
|---|---|---|
| `no-answer` | error | the main agent's last model call did not end with `final`, or the log stops mid-step |
| `loop` | error | an agent makes the same call, or the same run of up to 4 calls, 3 times or more in a row |
| `repeat-failure` | error | the same call, with the same arguments, fails 3 times in a row with nothing between |
| `context-growth` | warn | input grows on 5 or more turns in a row and ends past the limit |
| `large-result` | warn | the biggest tool result is at least 10,000 bytes and 10 times the next biggest |
| `idle-gap` | warn | nothing is running for 10 seconds or more |
| `heavy-subagent` | info | a sub-agent, with everything inside it, used more than half of all tokens |

"The same call" means the same tool name and the same arguments, compared as JSON. Running the
tests, changing a file and running them again is not a loop, because the change in between is
a different call each time.

## Limits

- It knows nothing about what the calls mean. A loop that changes one argument each time it goes
  round is not caught, and three identical calls that were meant to be identical are.
- The thresholds are my guesses, written as constants at the top of `findings.py`. Only the
  context limit has an option.
- Tokens are whatever your log says. It does not count them itself.
- Cost is only as right as the prices you give it, and it leaves out anything that is not tokens.
- One run per file.
- I have only tried it on the made-up runs in `examples/` and the ones in the tests.

## Tests

```
python -m unittest discover -s tests
```

Each finding has a test that makes it fire and one that keeps it quiet. The time accounting is
checked against 300 random sets of overlapping steps, one millisecond at a time.

## Licence

MIT
