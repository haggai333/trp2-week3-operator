# The operator agent (10 Academy TRP2 Week 3)
An agent system that finds small online shops, writes to them, answers with evidence, books calls and orders a pilot when the owner approves it.
**Every company, person, price and message is simulated. No message leaves the local sandbox.**

Status: v9 (every sentence is checked before it is sent; system and business memory). The official runs were made before it, with v8 or earlier. The four-week sales week is in [RESULTS.md](RESULTS.md) (real model). Every result names the model that made it: the **fake model** or a **real model**. Gaps are listed in [CLAIMS.md](CLAIMS.md).
The scores of the Sim Hours runs are in [RESULTS.md](RESULTS.md#results-in-sim-hours).

## Start
```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q                                  # tests; no key or network needed
.venv/bin/python -m evals.run_evals --version v9               # eval cases, 3 trials each, fake model
.venv/bin/python -m salesweek.run --out runs/try1              # a four-week sales week, fake model
.venv/bin/python -m salesweek.score runs/try1                  # score the run against GOAL.md, from stored facts
.venv/bin/python -m salesweek.results runs/try1 --out runs/try1/RESULTS.md
.venv/bin/python -m salesweek.results --official               # RESULTS.md again, from the records in traces/
.venv/bin/python scripts/build_docs.py                         # the measured tables in CONTEXT.md and FAILURES.md
OPAGENT_ENDPOINT_TOKEN=<16+ characters> .venv/bin/python -m adapters.http_endpoint --folder runs/http    # local endpoint, GET /health
.venv/bin/python scripts/contract_selftest.py                  # a fake Sim Hours calls the agent; fake model, no key
.venv/bin/python scripts/measure_kill_switch.py                # stop time of the kill switch
.venv/bin/python scripts/secret_scan.py                        # before every push
```
`--model live` needs `GROQ_API_KEY` and, as the fallback, `OPENROUTER_API_KEY` in `.env`. Both serve the open model `gpt-oss-120b`.

## Run with Sim Hours (relay)
Sim Hours calls five tools of this agent: `describe`, `start_session`, `deliver`, `status` and `stop` ([docs/operator-contract.md](docs/operator-contract.md)).
The agent connects out to Sim Hours' relay, so no public URL is needed.
```bash
# .env needs SIMHOURS_RELAY_KEY (shown when the endpoint is registered with the relay transport), and the model keys above.
# Optional: SIMHOURS_RELAY_URL (default https://simhours.10academy.org/api/mcp/relay), RELAY_POLLERS (default and maximum 3).
.venv/bin/python -m adapters.relay --model live
```
It is ready when it prints `listening on the relay`. After that it prints a line every minute; if the lines stop, it is not running and Sim Hours gets a 504.
One Ctrl+C does not stop it, two within 5 seconds do (to copy text from a terminal, use Ctrl+Shift+C). After a restart, wait about 25 seconds before a check: the relay may still give a call to a poll of the ended process. Run only one at a time, and do not restart it during a run: the world token is kept in memory only.
- State and full logs go to `runs/simhours/` (not committed). The world's tool list and the field names of each event go to `traces/simhours/<run>/`. After a run, its `trace.jsonl` (steps, without the text of mails) is copied there by hand and its score is added to `evals/results/simhours-runs.json`.
- `config/world_tools.json` maps our actions to the world's tools. All tools of the practice runs are mapped. Not all of their answers have been seen yet (CLAIMS.md, gap 2). The file is read again when it changes, so it can be filled in while the agent runs.
- `start_session` and `deliver` are answered when the work is done, after 50 s and 100 s at most (`adapters/operator.py`). So an answer can take a minute; that is no fault.
- `adapters/know.py` reads every policy page and the briefing before `start_session` is answered, and asks everybody on the owner's side what neither states. Buyers are asked once, when they write to us. Every fact keeps its source. `adapters/live.py` holds what the agent does only in a Sim Hours run.
- `python scripts/practice_selftest.py` replays the events of the practice runs against a fake world with the real tool names and input schemas; its second part uses the real answers kept in `evals/run2_world.json`. `tests/test_final_run.py` replays the events of the first graded run (`evals/final_world.json`).
- `adapters/brief.py` builds the registry of a run from the brief alone. What is missing or unclear becomes a question to the owner, kept in `runs/simhours/<run>/brief.json`. A person can answer under `manual_brief` in the same file.

## Where things are
| Path | What |
|---|---|
| `GOAL.md`, `OFFER.md`, `RULES.md`, `owner/script.yaml` | The goal, the offer, the owner's rules and the scripted owner |
| `registries/` | Owner, products and agents, checked against schemas |
| `opagent/` | The executor, context assembly, policy check, check of every sentence (`claims.py`), store, memory (`memory.py`), models |
| `adapters/` | The interface to the outside, the local sandbox, and Sim Hours: `relay.py` (transport), `operator.py` (the five tools), `simhours.py` (the world) |
| `market/` | 30 simulated prospect teams and the rules by which they answer |
| `evals/` | Cases, raw results per version, generated summary |
| `forecasts/`, `RESULTS.md` | The forecast pushed before the official week, the result, and the two compared |
| `traces/`, `memory/` | The official week: every step, and the agent's memory at the end of each week |
| `ARCHITECTURE.md`, `CONTEXT.md`, `AUTONOMY.md` | The agents and why they are split; what each one sees; what it may do alone |
| `CLAIMS.md`, `FAILURES.md` | Claims with their files, known gaps, note to the owner; failures and fixes |
| `sim/` | The interim world and scenarios |

## Own parts and credits
Written by Haggai Alehegn with Claude Code (Anthropic) as a coding assistant; see the commit trailers. No agent framework is used.
Reused from the [Week 2 harness](https://github.com/haggai333/trp2-week2-harness): `adapters/mcpconn.py` (one change, named in its header), `adapters/redact.py` and the relay client in `adapters/relay.py` (new handlers; its header lists the changes).
Libraries: `mcp`, `httpx`, `jsonschema`, `PyYAML`, `python-dotenv`, `pytest`. Model providers for live runs: Groq and OpenRouter. Sim Hours is 10 Academy's platform.
