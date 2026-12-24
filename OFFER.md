# Offer
Generated from `registries/products/` by `python -m opagent.offer_doc`. Do not edit by hand.
Prices are simulated. Agents take a price from the registry at the moment of sending, not from this file.

## Support Desk
A customer-support desk built from the shop's own written policy, then accepted policy changes.

- **Fits:** Small online shop with a written policy and a backlog of tickets or policy changes.
- **Price:** $300 for one desk and one accepted policy change.
- **Price:** $150 for each accepted change after the pilot.
- **Capacity:** 1 at a time.
- **Delivered through:** Factory contract v1 (`submit_order`, `order_status`).

### What we may claim
| Id | Claim | Evidence (Week 2 repo) |
|---|---|---|
| E1 | Each rule value points to a logged source and an exact quote, and assumptions are marked DEFAULT with a reason. In the Halden project that was 36 fields, 10 defaults and 4 open questions. | [molds/halden-01a27ed8/mold.yaml](https://github.com/haggai333/trp2-week2-harness/blob/f006f74/molds/halden-01a27ed8/mold.yaml), [CLAIMS.md](https://github.com/haggai333/trp2-week2-harness/blob/f006f74/CLAIMS.md) |
| E2 | Halden v1.0.0 passed 12 of 12 hidden checks and v1.1.0 passed 13 of 13, with every listed rule covered. | [ledger/gate_halden-01a27ed8.jsonl](https://github.com/haggai333/trp2-week2-harness/blob/f006f74/ledger/gate_halden-01a27ed8.jsonl) |
| E3 | The hidden checks caught 6 of 6 bugs we planted in the Halden product. | [ledger/planted_bugs.md](https://github.com/haggai333/trp2-week2-harness/blob/f006f74/ledger/planted_bugs.md) |
| E4 | A version that is not checked well enough is refused. This happened to Larkspur v1.0.0 in runs 1 and 3. | [ledger/gate_larkspur-pantry-01a28ee5.jsonl](https://github.com/haggai333/trp2-week2-harness/blob/f006f74/ledger/gate_larkspur-pantry-01a28ee5.jsonl), [ledger/gate_larkspur-pantry-01a28f5a.jsonl](https://github.com/haggai333/trp2-week2-harness/blob/f006f74/ledger/gate_larkspur-pantry-01a28f5a.jsonl) |
| E5 | Every delivery records the version that answered it. | [deliveries/](https://github.com/haggai333/trp2-week2-harness/tree/f006f74/deliveries) |

### What it does not do, or has not shown
- **N1** It builds support desks. It has not been shown to build other software.
- **N2** All results come from simulated shops. No real customer has used it.
- **N3** The first version for a new shop may be refused by our own checks; tickets then go to a simpler fallback or to a person.
- **N4** Signed webhooks are not verified.
- **N5** Answers can be late when the shop's own systems are slow or time out.
- **N6** Larkspur v1.1.0 passed 9 of 9 checks, but they cover one rule. It is not proof of full coverage.

## Policy Check
A report listing each rule in the shop's policy with its source quote, our assumed defaults and the open questions.

- **Fits:** Small online shop with a written policy that is not ready for a pilot.
- **Price:** $60 for one report at a fixed price.
- **Capacity:** 2 a week.
- **Delivered through:** the owner's queue.

### What we may claim
| Id | Claim | Evidence (Week 2 repo) |
|---|---|---|
| E1 | Each rule value points to a logged source and an exact quote, and assumptions are marked DEFAULT with a reason. In the Halden project that was 36 fields, 10 defaults and 4 open questions. | [molds/halden-01a27ed8/mold.yaml](https://github.com/haggai333/trp2-week2-harness/blob/f006f74/molds/halden-01a27ed8/mold.yaml), [CLAIMS.md](https://github.com/haggai333/trp2-week2-harness/blob/f006f74/CLAIMS.md) |

### What it does not do, or has not shown
- **N1** It reads support policies. It has not been shown to work on other documents.
- **N2** All results come from simulated shops. No real customer has used it.

Any claim that is not listed above is not made. The agent says it has no evidence and offers to ask the owner.
