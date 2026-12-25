# Claims and known gaps
## Not built, or not enforced
1. **Only one real model has been tested**: `gpt-oss-120b`, served by Groq and OpenRouter. v8 passed every trial of every case in one full run, three trials per case. But the cases had been used to find and fix problems. On seven new cases that no fix had used, v6 passed 5 of 7 (first run, commit d31170d); v7 and v8 were changed because of them, so **v8 has no held-out result**. Numbers per version: [evals/results/SUMMARY.md](evals/results/SUMMARY.md).
2. **The agent has not yet acted in the real Sim Hours world.** In practice run 01a2ac18 (25 Dec) it sent nothing, because the world's tools were not mapped; the run scored 31. All tools but `world_channel_metrics` are mapped now, and a replay of that run's events passes ([evals/results/practice_selftest.json](evals/results/practice_selftest.json)). The replay uses the real tool names and input schemas, but **the answers of the tools, people and pages in it are made up by us**. The contract itself passes its own self-test ([evals/results/contract_selftest.json](evals/results/contract_selftest.json), fake relay, fake world, fake model). What is open:
   - **The real answers of most tools have not been seen.** Several forms are tried, and the first real answers are kept in `runs/`, their shape in `traces/simhours/<run>/answer_shapes.json`.
   - **Some values are found by trying.** The owner's id for the calendar, the person's id for mail and the name of a team channel come from the briefing, the pages and the people. If nobody names a channel, `approvals` is tried, which is our guess.
   - **Code reads facts out of answers by fixed patterns.** A price, a limit, a company size or a channel in unusual words is missed. Then the owner is asked, or the prospect hears that the question went to the owner. A price that only a page states is used, and the owner is asked whether it still holds.
   - **A yes and a picked time are recognised by fixed word lists.** A pilot is ordered only with the owner's approval and the prospect's own yes: a clear answer to our written price, or a plain written request to order a product by its name while its standard price holds. Then our reply confirms product, price and week, and the prospect has not seen the price before that. The standard price is the one in the brief, or the one that the owner's people or the briefing state at the start; the practice brief itself states none. A discount, a changed price, a price that only a page states and an unclear product still wait for a yes. An unusual yes is not recognised, and the prospect is asked again. A call is booked only at a time they name, or if they say "any time".
   - **No first message goes out unless the brief gives an approved text.** A lead that never writes is then never contacted.
   - **An owner's change is applied by code only when it comes as fields, or as one clear price in `new_rule`.** It counts from its `virtual_now`; `effective_day` is not used. Other text in it is kept as a fact, not enforced. A change that is not understood holds prices and orders until a person enters it under `manual_changes`. `crm_apply_owner_policy` is called only when both of its numbers are known.
   - **The live run uses the relay, where nothing is signed.** We trust the relay key. The Standard Webhooks check for HTTPS is built and tested (`adapters/webhooks.py`), but no live path uses it.
   - **The world token is in memory only.** After a restart the agent waits until Sim Hours repeats `start_session`, and it may never do so.
   - **A write with an unknown result can stay undone.** It is sent again at most once, and only if the world can show whether it happened or takes our key. After that a person has to look.
   - **`stop` has no matching resume.** A stopped run stays stopped. A write already on its way is waited for, for at most 10 seconds.
3. **The official sales week was run once, in a market we wrote ourselves.** The result is in [RESULTS.md](RESULTS.md) and the forecast check in [forecasts/sales-week-scored.md](forecasts/sales-week-scored.md). Two trial weeks in the same market came first, and the agent was improved in between, so it says little about other markets. The goal for qualified calls was met with none to spare.
4. **Rule 7 is only partly enforced.** Claims, limits and prices that the code inserts are exact, and a short list of unproven phrases is blocked. A false statement in the model's own words, without a number or a listed phrase, is not caught. Seen in a trial run of v4 with the real model: it told a prospect that it would send a calendar invite, and nothing sends one. That phrase is now blocked, but other untrue promises can pass. In the B4 comparison the combined agent sent "Thank you for confirming the free pilot", and the text check let it through. The separate version did not write this, but no code would stop it.
5. **Rule 3 is not certain for every wording.** Clear opt-outs are marked in code. A reply that shows no clear sign of interest stops contact, and the owner decides. The risk that remains is an opt-out that also looks like interest, such as an angry question. v3 missed one such wording in the holdout set (`evals/holdout_optouts.yaml`). v4 was changed because of it, so that set no longer counts as unseen for v4. The cost of the rule is some false alarms for the owner. A message with no common English word is also paused, so an interested reply in another language waits for the owner.
6. **"Only the owner can resume" checks a name, not an identity.** There is no login. Anyone with access to the machine could pass the owner's id.
7. **Forgetting covers our own store and traces.** It does not delete mail that the mail service keeps, or the owner's queue. In a Sim Hours run, the raw log and the event inbox in `runs/simhours/` also keep the message text; they are not committed.
8. **The combined-agent comparison is weak evidence.** The separate version won by one case ([evals/results/one-vs-several.md](evals/results/one-vs-several.md)), with three trials per case, and everything had been tuned on the separate version.
9. **A booked call cannot be moved by the system.** The calendar interface has no such action. The owner is asked, and the prospect is told that the old time stands.
10. **The eval cases are mostly our own, also the held-out ones.** Only the opt-out wording comes from outside. The same author wrote the cases, the fake model and the code.
11. **A reply can be held back wrongly.** If the text check still refuses a reply after two corrections, the owner is told, and the prospect waits. On the fake model, which cannot correct itself, `injected-instruction` still fails for this reason and because the fake model answers only one of two questions.
12. **Approval of a new template (rule 6) has no workflow.** An unapproved template is refused, but no request goes to the owner's queue.
13. **Other promises (rule 11) are weakly covered.** Written prices become commitments in code. Any other promise is stored only if the model reports it, and nothing checks later that it is kept.
14. **The lead agent does not forecast.** The forecast for the sales week was written by hand from two trial weeks.
15. **Stated facts can be missed.** The agent is asked again, at most twice, when a message seems to hold one. In the official week one caller said that they decide, it was not stored, and the call did not count.
16. **A Policy Check order is never marked as delivered.** It goes to the owner's queue, and nothing reports back that it is done.
17. **An order that was already placed cannot be withdrawn by the system.** Before it is placed, a clear "hold off" stops it. Afterwards only the owner is told.

## Rules and where they hold
| Rule | Status |
|---|---|
| 1, 2, 4, 9, 10 | Enforced in code (`opagent/policy.py`) |
| 3 | Enforced in code at the moment of sending, for every opt-out that was recognised; see gap 5 |
| 5 | Enforced in code for discounts written with a number; other wording is not caught |
| 6 | Enforced by refusal; see gap 12 |
| 7 | Partly enforced; see gap 4 |
| 8 | Outside text is labelled untrusted, and it cannot approve, order or change a rule or price. Whether a model is influenced by it in its wording is not enforced |
| 11 | Enforced for prices; see gap 13 |
| 12 | Enforced for our own store and traces; see gap 7 |

## Scoring the goal
`salesweek/score.py` scores qualified calls and paid pilots by the definition in [GOAL.md](GOAL.md), from the facts the agent stored. An unknown fact counts as no. It checks rules 2, 3 and 9 for each prospect, not all twelve.
