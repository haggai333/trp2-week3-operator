# Architecture
One lead agent and four specialists run on one executor. Code, not a model, decides what an agent may see and do. The first design is in [DESIGN.md](DESIGN.md); this page says what was built.

```
event, schedule or owner's change
  -> job in the store -> context assembly (code) -> one agent, one model call -> proposed actions (JSON)
  -> policy check (code) -> done | waits for the owner | refused -> outbox -> sandbox, calendar, CRM, order service
  -> trace step, memory, checkpoint
```

## Agents, and why each is separate
| Agent | Job | Tools | Why it is separate | Effect measured |
|---|---|---|---|---|
| Lead | Plans the day, assigns steps, reports risk | `assign`, `report_risk` | It needs the whole pipeline, which the others do not need | No |
| Research | Reads one company page, scores the fit | `record_fact`, `score_fit` | It reads outside text; only facts with a quote move on | No |
| Outreach | Sends first messages and follow-ups | `send_template` | It never sees another prospect or a reply | Yes, see below |
| Conversation | Reads replies, answers, books calls | 8 tools, none of them an order | It reads untrusted replies, so it cannot place an order | Yes, see below |
| Pilot | Places and tracks orders | `submit_order`, `order_status`, `send_order_update` | The power to order stays away from untrusted text | No |

Each agent is an entry in `registries/agents/`, checked against a schema. An invalid entry is never read. Context sizes per agent are in [CONTEXT.md](CONTEXT.md).

## One agent or several: what we measured (B4)
We compared the separate outreach and conversation agents with one combined agent, on the same eight cases with the real model, three trials each. The plan was pushed first (5c2a80a). Result file: [evals/results/one-vs-several.md](evals/results/one-vs-several.md).

| | Separate | Combined |
|---|---|---|
| Cases that pass every trial | 8 of 8 | 7 of 8 (lost `injected-instruction`, 2/3) |
| Tokens in / out | 207393 / 67617 | 335071 / 59401 |
| Tokens per message sent | 1503 | 2156 |
| Characters per outreach call | 2502 | 4552 |

We kept them separate. The saving in tokens is clear; the gain in quality is **weak evidence**: one case, three trials, and everything had been tuned on the separate version. The splits of lead, research and pilot were not measured. They rest on the reasons in the table.

## What is code instead of an agent
| Part | File | Why |
|---|---|---|
| Context assembly | `opagent/context.py` | Each agent gets only the sources in its entry, inside a size budget |
| Policy check, four tiers | `opagent/policy.py` | A rule must hold on every message; a model can forget it |
| Check of every sentence | `opagent/claims.py` | A model can promise what nobody does. Each sentence needs evidence or an action of ours, else the owner is asked (v9, after the official runs) |
| Outbox and checkpoints | `opagent/store.py`, `opagent/runtime.py` | A stable key for each send and order, so a crash or a repeated event has one effect |
| Scheduler | `opagent/runtime.py` | A quiet day makes no model call |

SQLite is the single store for state. The registry files are the single source for prices, claims, rules and agents. There is no agent framework: one executor of our own was easier to test and runs on an i3 PC.

## Sim Hours
Sim Hours calls five tools through a relay (`adapters/relay.py`, `adapters/operator.py`). `adapters/live.py` holds what the agent does only there. The same policy check, store and conversation agent are used. In all six graded runs the conversation agent was the only one that called a model; code did the rest.

What those runs changed in the design ([scores and commits](RESULTS.md#results-in-sim-hours), [failures](FAILURES.md#sim-hours)):
1. **Do the work before answering.** Sim Hours ends a phase right after our answer, so work left for later came too late. `start_session` now answers when its work is done, after 50 s at most, and `deliver` after 100 s at most (1919303).
2. **The owner's rules override ours.** Our rule 9 asks for an approval for every order. In run 01a2ad77 such a request was refused with the note that an order at the price in force needs none. (The request also had a wrong subject, see [FAILURES.md](FAILURES.md#sim-hours); orders without an approval were accepted in later runs.) In Sim Hours the run's brief, pages and people now give the prices and rules (eba82db, 1919303).
3. **Approval first for small companies.** In graded run 01a2ae46 an 8-person company got a quote while the approval was still open. Now nothing is done for a company under the owner's size limit until the owner approves that company in writing (04bdf5e). In run 01a2b2bc the owner did approve, and we asked the customer once more, so no order was placed. Such an approval now leads straight to the order, if the customer had plainly asked for it (11e3ac3). Graded runs 01a2b31f and 01a2b369 showed it: approved, then ordered once (sim-00243-18217, sim-00262-42230; sim-00249-67707, sim-00267-71940).
4. **Barriers against injected instructions.** A mail with instructions for the agent gets one fixed answer. No model reads it on arrival, and the policy check refuses every other action (9473e0b). The mail is found by a fixed word list, so unusual wording can pass; prices, approvals and orders stay protected by their own checks.

Limits of all this are in [CLAIMS.md](CLAIMS.md).
