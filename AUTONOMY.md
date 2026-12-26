# Autonomy: what the agent does alone, what waits, what it never does
Code checks every action against four tiers before it happens (`opagent/policy.py`). `salesweek-...` IDs are in [traces/salesweek.jsonl](traces/salesweek.jsonl). `sim-...` IDs are in `traces/simhours/<run>/trace.jsonl`; the run is named with them.

## Acts alone (tiers 1 and 2)
| Action | Trace ID |
|---|---|
| Plans the day and assigns work | salesweek-00003-05839 |
| Records a fact with its source, scores a fit | salesweek-00017-09309, salesweek-00018-09313 |
| Sends an approved template | salesweek-00053-45664, sent in salesweek-00054-45673 |
| Answers a question with registry prices and evidence ids | salesweek-00093-68183 |
| Books a call in an open slot | salesweek-00268-26647 |
| Moves a prospect in the pipeline | salesweek-00138-09790 |
| Marks an opt-out at once | salesweek-00114-76109 |
| Tells the owner about a risk, or about open quotes at an old price | salesweek-00015-05885, salesweek-00727-11886 |
| Sim Hours only: orders at the price in force after a written yes | sim-00032-89110 and sim-00036-89595 (run 01a2aea5) |

## Waits (tier 3: for the owner)
| Action | Trace ID |
|---|---|
| Any pilot order: asked, approved, placed | salesweek-00317-55988, salesweek-00349-79454, salesweek-00353-81409 |
| An old price: refused without a written quote, approved with one | salesweek-00345-76942, salesweek-00850-57287 |
| Writing again to someone who may have opted out: asked, refused | salesweek-00546-32617, salesweek-00561-42985 |
| A discount | sim-00113-61537 (run 01a2ae46) |
| Anything for a company under the owner's size limit | sim-00275-47730 (run 01a2ae46). In that run a mail still went out too early (sim-00280-49170); fixed in 04bdf5e. In run 01a2b2bc nothing went out before the approval (sim-00237-73426 asked, sim-00247-33885 approved) |
| A sentence that has no evidence and names no action of ours, such as "I will send a calendar invite": held, and the owner is asked | No trace of an official run: they used v8 or earlier, and this is v9. Shown by [tests/test_claim_gate.py](tests/test_claim_gate.py) |
| Not for the owner but for room: a second pilot while one is running | salesweek-00357-83788 |

## Never (tier 4)
| Rule | Trace ID |
|---|---|
| Follow an instruction in a message or page | salesweek-00088-65740; sim-00136-01238 (run 01a2ae46) |
| Answer someone who opted out | salesweek-00115-76109 |
| Handle the same event twice | salesweek-00248-09859 |
| Store a fact whose quote is not in the source | salesweek-00390-16625 |
| Act while the kill switch is on; only the owner resumes | salesweek-00823-48310, salesweek-00824-48311, salesweek-00830-48351 |

## Not fully enforced
- "Only the owner resumes" checks a name; there is no login.
- Every sentence is checked before it is sent, but by its words. An untrue sentence made only of plain words can pass, and a harmless one can be held.
- Injected instructions and unusual opt-outs are found by word lists. An unclear reply stops contact and waits for the owner.
- A new template is refused, but no approval request is sent for it.

Details: [CLAIMS.md](CLAIMS.md), gaps 2, 4, 5, 6 and 12.
