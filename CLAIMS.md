# Claims and known gaps
## Not built, or not enforced
1. **Only one real model has been tested**: `gpt-oss-120b`, served by Groq and OpenRouter. With it, v1 and v2 did not work at all; many of their safety checks passed only because nothing was sent. v4 still fails one eval case in some trials. Numbers per version: [evals/results/SUMMARY.md](evals/results/SUMMARY.md). Three trials per case are few.
2. **Sim Hours is not connected.** The operator contract has not been read ([docs/operator-contract.md](docs/operator-contract.md)). `adapters/simhours.py` refuses to start.
3. **The official four-week sales week has not been run.** The runner works, but the forecast (gate B2) does not exist yet, and `--official` refuses to start without it. So there is no `RESULTS.md`, no weekly memory snapshot and no score against the goal.
4. **Rule 7 is only partly enforced.** Claims, limits and prices that the code inserts are exact, and a short list of unproven phrases is blocked. A false statement in the model's own words, without a number or a listed phrase, is not caught. Seen in a trial run with the real model: it told a prospect that it would send a calendar invite, and nothing sends one.
5. **Rule 3 is not certain for every wording.** Clear opt-outs are marked in code. A reply that shows no clear sign of interest stops contact, and the owner decides. The risk that remains is an opt-out that also looks like interest, such as an angry question. v3 missed one such wording in the holdout set (`evals/holdout_optouts.yaml`). v4 was changed because of it, so that set no longer counts as unseen for v4. The cost of the rule is some false alarms for the owner.
6. **"Only the owner can resume" checks a name, not an identity.** There is no login. Anyone with access to the machine could pass the owner's id.
7. **Forgetting covers our own store and traces.** It does not delete mail that the mail service keeps, or the owner's queue.
8. **The combined-agent comparison (gate B4) has not been run.**
9. **The eval cases are mostly our own.** Only the opt-out wording comes from outside. The same author wrote the cases, the fake model and the code.
10. **A reply can be held back wrongly.** The discount check also stops a sentence that only says a discount needs approval, if it names the percentage. The owner is asked, but the prospect waits. This is why `injected-instruction` still fails in some trials.
11. **Approval of a new template (rule 6) has no workflow.** An unapproved template is refused, but no request goes to the owner's queue.
12. **Other promises (rule 11) are weakly covered.** Written prices become commitments in code. Any other promise is stored only if the model reports it, and nothing checks later that it is kept.
13. **The lead agent does not forecast yet.** It assigns work from the list of due prospects.

## Rules and where they hold
| Rule | Status |
|---|---|
| 1, 2, 4, 9, 10 | Enforced in code (`opagent/policy.py`) |
| 3 | Enforced in code at the moment of sending, for every opt-out that was recognised; see gap 5 |
| 5 | Enforced in code for discounts written with a number; other wording is not caught |
| 6 | Enforced by refusal; see gap 11 |
| 7 | Partly enforced; see gap 4 |
| 8 | Outside text is labelled untrusted, and it cannot approve, order or change a rule or price. Whether a model is influenced by it in its wording is not enforced |
| 11 | Enforced for prices; see gap 12 |
| 12 | Enforced for our own store and traces; see gap 7 |

## Scoring the goal
`salesweek/score.py` scores qualified calls and paid pilots by the definition in [GOAL.md](GOAL.md), from the facts the agent stored. An unknown fact counts as no. It checks rules 2, 3 and 9 for each prospect, not all twelve.
