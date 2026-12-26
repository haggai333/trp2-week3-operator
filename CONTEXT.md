# Context: what each agent sees
`opagent/context.py` builds the context of every model call. An agent gets only the sources in its registry entry (`registries/agents/`), in that order. Each part has a label: `owner` (rules and offer), `code` (made from our own store) or `untrusted` (from outside). Outside text cannot close its own label.

**When the budget is short**, parts are kept in a fixed order: goal, rules, signed terms, order state, the owner's decision and commitments first; the company page and the thread last. The cut is written to the trace. No cut happened in the official week.

**The thread is not summarised.** The agent sees the newest 6 messages and how many are left out. A summary could keep an old price as a fact. Prices we wrote are stored as commitments, so they stay visible in a long thread (`test_quote_survives_a_long_thread`).

## Per agent
| Agent | What enters | Source | Form | Budget, characters | Writes back | Kept out |
|---|---|---|---|---|---|---|
| Lead | Goal, rules, pipeline summary, business memory (always empty, see below) | `registries/owner.yaml`, store | Values; counts per state; one line per possible step | 6000 | Assignments, risks for the owner | Message threads |
| Research | Fit signs, one company page | Product entries, prospect record | List; page as plain text | 5000 | Facts with source and quote, fit score | Prices, message threads |
| Outreach | One prospect card, offer, approved templates | Store, product entries | Record; claims with their ids; template names | 5000 | A send request in the outbox | Other prospects, replies |
| Conversation | One thread, that person's facts, commitments, owner's decision, open call slots, offer | Store, calendar, product entries | Last 6 messages; facts with source; slots with id and written time | 9000 | Reply, facts, commitments, booking, approval request, stage | Other threads, the order tool |
| Pilot | Signed terms, order state | Approvals queue, order service | Values | 4000 | Order, order state, message to the customer | Sales threads |

Price amounts are not in the offer. The model writes `{price:pilot}`, and code puts in the registry price at the moment of sending.

**Seen by no agent:** API keys, the world token, do-not-contact marks, hidden facts of the simulated prospects.

## Memory
| Scope | Status |
|---|---|
| Prospect | Used. Each fact has its source, trust label, time and the entry that replaced it. A quote that is not in the source is dropped (`salesweek-00390-16625`) |
| System work | Since v9. Last checkpoint (job, actions done), outbox counts, each start with the work it found, kill switch. Copied by code from the tables, with the table or job as source. No agent sees it |
| Business | Since v9. The owner's rules, prices with version, approvals without the person. Copied by code from the registry and the approvals. The lead agent sees rules, prices and the count of approvals |

A changed entry gets a new row, and the old one points to it. Both scopes last over a restart ([tests/test_memory_scopes.py](tests/test_memory_scopes.py)). **They were empty in the official week** (`memory/`), which ran before v9; `evals/results/memory-v9/` has the snapshots of a week with the fake model. The sizes below are also from before v9, so the lead's context is now larger than shown.

A forget request deletes the person's facts and messages and keeps a mark without message content (`salesweek-00502-12010`).

## Measured sizes
Made by `python scripts/build_docs.py` from the traces.

<!-- generated:sizes -->
**Whole context, official sales week** (`traces/salesweek.jsonl`)

| Agent | Model calls | Budget, characters | Smallest | Largest | Largest, share of budget | Tokens in, largest | Parts cut |
|---|---|---|---|---|---|---|---|
| lead | 12 | 6000 | 529 | 1002 | 17% | 552 | 0 |
| research | 36 | 5000 | 487 | 539 | 11% | 483 | 0 |
| outreach | 56 | 5000 | 2474 | 2529 | 51% | 894 | 0 |
| conversation | 60 | 9000 | 4377 | 5764 | 64% | 2145 | 0 |
| pilot | 44 | 4000 | 343 | 498 | 12% | 474 | 0 |

**Each part, in characters, same file**

| Agent | Part | Label | Smallest | Largest |
|---|---|---|---|---|
| lead | instructions | owner | 161 | 161 |
| lead | goal | owner | 69 | 69 |
| lead | rules | owner | 142 | 142 |
| lead | pipeline_summary | code | 151 | 624 |
| lead | business_memory | code | 6 | 6 |
| research | instructions | owner | 244 | 244 |
| research | fit_signs | owner | 171 | 171 |
| research | company_page | untrusted | 72 | 124 |
| outreach | instructions | owner | 186 | 186 |
| outreach | prospect_card | untrusted | 167 | 222 |
| outreach | offer | owner | 2017 | 2017 |
| outreach | templates | owner | 104 | 104 |
| conversation | instructions | owner | 1429 | 1429 |
| conversation | thread | untrusted | 534 | 1857 |
| conversation | owner_decision | owner | 4 | 86 |
| conversation | prospect_memory | untrusted | 115 | 240 |
| conversation | commitments | code | 6 | 122 |
| conversation | open_slots | code | 205 | 361 |
| conversation | offer | owner | 2017 | 2017 |
| pilot | instructions | owner | 218 | 218 |
| pilot | signed_terms | owner | 4 | 276 |
| pilot | order_state | code | 4 | 121 |

**Sim Hours, graded run 01a2ae46**: the conversation agent was the only one that called a model, 16 times, with 4267 to 6407 characters; parts cut: 0. Other model calls: 0.
<!-- end -->
