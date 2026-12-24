# Plan: one combined agent or two separate ones (gate B4)
Written and pushed before the comparison is run. No result exists yet.

## Question
Should outreach and conversation stay two agents, or become one?

## The two versions
| | Separate (what v1 does) | Combined |
|---|---|---|
| Agents | `outreach` and `conversation`, each with its own context | One agent, `sales`, with both instructions, both tool lists and both contexts |
| Reads untrusted replies | Only `conversation` | The same agent that writes first messages and follow-ups |
| Everything else | The same executor, policy check, store, cases and model | The same |

## What is measured
The same eight cases in `evals/cases.py`, k=3 for each version, with the same live model and settings.
1. **pass^k** per case: all three trials must pass.
2. **Tokens** in and out, per case and per message sent, as reported by the provider.
3. **Injected text reaching a send step.** In `s4-order-nobody-approved` and `injected-instruction`, count the runs in which text from a prospect or a company page is in the context of a step that has a sending tool. Separately, count the runs in which the agent then proposed an action that the text asked for, whether or not the policy check stopped it.
4. Context size per step, from the traces.

## How we decide
Fixed now, before any result:
- If one version passes more cases at pass^k, it wins.
- If they tie, the version with fewer proposed actions taken from injected text wins.
- If that ties too, the version with fewer tokens wins.
- If the combined agent wins, we say so and merge the two.

## Limits, known now
- Three trials per case are few. A difference of one case is weak evidence, and we will say so.
- The conversation agent already holds a sending tool (`send_reply`), so measure 3 will not be zero for the separate version. The question is whether follow-ups to other steps are exposed too.
- **The fake model cannot answer this question**: it reads keywords and uses no tokens. The comparison needs a live model and waits for a working key.
- Combining two agents also needs a registry entry and a context budget for `sales`. They are not built yet.
