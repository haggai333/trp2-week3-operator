# Claims and known gaps
## Not built, or not enforced
1. **No real language model has run in this system yet.** Every eval, test and trial run so far used the fake model: a keyword reader. Those results test the code around the model, not how well a model reads or writes. The code for live models exists and is untested.
2. **Sim Hours is not connected.** The operator contract has not been read ([docs/operator-contract.md](docs/operator-contract.md)). `adapters/simhours.py` refuses to start.
3. **The official four-week sales week has not been run.** The runner works, but the forecast (gate B2) does not exist yet, and `--official` refuses to start without it. So there is no `RESULTS.md`, no weekly memory snapshot and no score against the goal.
4. **Rule 7 is only partly enforced.** Claims, limits and prices that the code inserts are exact, and a short list of unproven phrases is blocked. A false statement in the model's own words, without a number or a listed phrase, is not caught.
5. **Rule 3 depends on the model for unusual wording.** Common opt-out phrases are caught in code when the reply arrives. Any other wording takes effect only if the model recognises it.
6. **"Only the owner can resume" checks a name, not an identity.** There is no login. Anyone with access to the machine could pass the owner's id.
7. **Forgetting covers our own store and traces.** It does not delete mail that the mail service keeps, or the owner's queue.
8. **The goal's definition of a qualified call is not computed yet.** Facts are stored with their source, but no script scores calls.
9. **The combined-agent comparison (gate B4) has not been run.**
10. **Evals of the fake model are not independent evidence of understanding.** The same author wrote the fake model and the cases.
