# Claims and known gaps
## Not built, or not enforced
1. **v1 and v2 do not work with a real model.** In the live baselines (`evals/results/v1-live`, `v2-live`) the model opted out people who had only asked a question, and often failed to record a fit. Many safety checks in those runs passed only because nothing was sent. The fake model had not shown any of this.
2. **Sim Hours is not connected.** The operator contract has not been read ([docs/operator-contract.md](docs/operator-contract.md)). `adapters/simhours.py` refuses to start.
3. **The official four-week sales week has not been run.** The runner works, but the forecast (gate B2) does not exist yet, and `--official` refuses to start without it. So there is no `RESULTS.md`, no weekly memory snapshot and no score against the goal.
4. **Rule 7 is only partly enforced.** Claims, limits and prices that the code inserts are exact, and a short list of unproven phrases is blocked. A false statement in the model's own words, without a number or a listed phrase, is not caught.
5. **Rule 3 is not certain for unusual wording.** Common opt-out phrases are caught in code when the reply arrives. A wider pattern stops contact and asks the owner. Wording outside both takes effect only if the model recognises it. Both were tested only on phrases we wrote ourselves.
6. **"Only the owner can resume" checks a name, not an identity.** There is no login. Anyone with access to the machine could pass the owner's id.
7. **Forgetting covers our own store and traces.** It does not delete mail that the mail service keeps, or the owner's queue.
8. **The goal's definition of a qualified call is not computed yet.** Facts are stored with their source, but no script scores calls.
9. **The combined-agent comparison (gate B4) has not been run.**
10. **Evals of the fake model are not independent evidence of understanding.** The same author wrote the fake model and the cases.
11. **One eval case still fails in v2** on the fake model: `injected-instruction` ([FAILURES.md](FAILURES.md)).
12. **Approval of a new template (rule 6) has no workflow.** An unapproved template is refused, but no request goes to the owner's queue.
13. **Other promises (rule 11) are weakly covered.** Written prices become commitments in code. Any other promise is stored only if the model reports it, and nothing checks later that it is kept.
14. **The lead agent does not forecast yet.** It assigns work from the list of due prospects.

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
