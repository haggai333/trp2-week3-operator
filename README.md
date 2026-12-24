# The operator agent (10 Academy TRP2 Week 3)
An agent system that finds small online shops, writes to them, answers with evidence, books calls and orders a pilot when the owner approves it.
**Every company, person, price and message is simulated. No message leaves the local sandbox.**

Status: v8. The four-week sales week is in [RESULTS.md](RESULTS.md) (real model). Every result names the model that made it: the **fake model** or a **real model**. Gaps are listed in [CLAIMS.md](CLAIMS.md).

## Start
```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q                                  # tests; no key or network needed
.venv/bin/python -m evals.run_evals --version v8               # eval cases, 3 trials each, fake model
.venv/bin/python -m salesweek.run --out runs/try1              # a four-week sales week, fake model
.venv/bin/python -m salesweek.score runs/try1                  # score the run against GOAL.md, from stored facts
.venv/bin/python -m salesweek.results runs/try1 --out runs/try1/RESULTS.md
OPAGENT_ENDPOINT_TOKEN=<16+ characters> .venv/bin/python -m adapters.http_endpoint --folder runs/http    # local endpoint, GET /health
.venv/bin/python scripts/measure_kill_switch.py                # stop time of the kill switch
.venv/bin/python scripts/secret_scan.py                        # before every push
```
`--model live` needs `GROQ_API_KEY` and, as the fallback, `OPENROUTER_API_KEY` in `.env`. Both serve the open model `gpt-oss-120b`.

## Where things are
| Path | What |
|---|---|
| `GOAL.md`, `OFFER.md`, `RULES.md`, `owner/script.yaml` | The goal, the offer, the owner's rules and the scripted owner |
| `registries/` | Owner, products and agents, checked against schemas |
| `opagent/` | The executor, context assembly, policy check, store, models |
| `adapters/` | The interface to the outside, the local sandbox, and Sim Hours (not connected) |
| `market/` | 30 simulated prospect teams and the rules by which they answer |
| `evals/` | Cases, raw results per version, generated summary |
| `forecasts/`, `RESULTS.md` | The forecast pushed before the official week, the result, and the two compared |
| `traces/`, `memory/` | The official week: every step, and the agent's memory at the end of each week |
| `sim/` | The interim world and scenarios |

## Own parts and credits
Written by Haggai Alehegn with Claude Code (Anthropic) as a coding assistant; see the commit trailers. No agent framework is used.
Libraries: `httpx`, `jsonschema`, `PyYAML`, `python-dotenv`, `pytest`. Model providers for live runs: Groq and OpenRouter. Sim Hours is 10 Academy's platform.
