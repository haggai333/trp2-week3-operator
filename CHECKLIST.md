# CHECKLIST - TRP2 Week 3: The Operator Agent
Version 2. Sources read: 21 Dec 2026, about 19:45 EAT. Status: todo / done / verified.
Source codes: [BRIEF] TenX module 7582. [SHEET] "TRP2 - All Week - Schedule", Week 3 tab. [SLACK] channel, author, time. [W1]/[W2] own past grading. [PLAN] our own rule, not a requirement.

## 0. Open questions (re-check at every gate)
- [ ] Interim page is open (TenX assignment 13485, 0 of 5 attempts). The Market week and Final repo pages are not open yet: read them when they open.
- [ ] Not stated which interim submission counts (best or last): ask before using a 2nd one.
- [x] Delivery Challenge: missed, see section 2.
- [ ] Row weights for the Final repo are not stated in the brief.
- [x] Graded market-week attempts: 5 left after run 1, so 4 after run 2 and 2 after run 4, the best run counts (Haggai, 25 Dec). Corrected 26 Dec: TenX grades the mean of the two best graded runs (Haggai).
- [ ] TenX > Modules is now the only place for challenge documents; the Week 3 Drive folder is empty [SLACK #all-announcement, Rodas, 21 Dec 14:23]. The brief was edited on 21 Dec without an announcement, so re-read the module at every gate.
- [x] Sim Hours operator contract v1 read and saved: docs/operator-contract.md (PDF, 24 Dec). The WORLD's tool names are still unknown until a run starts.

## 1. Interim: the world (Sim Hours) - due Wed 23 Dec 23:00 EAT
Weights: Realism 40, Sealed half 30, Interview 30. FIVE submissions allowed (was two; brief changed 21 Dec).
Target maths: Realism 3/5 with everything else 5/5 = 84, below target. Realism must be 5/5.

World [BRIEF], Software engineering domain
- [ ] One world, at least 4 groups, at least 15 components, every component has an owner
- [ ] Operator agent group: lead agent, each specialist, agent registry, memory and checkpoint stores, pipeline records, mail sandbox, context assembly, policy check, triggers and scheduler, model provider
- [ ] Owner and products group: owner, rules, approvals queue, reports, product registry, Week 2 harness + its delivery channel
- [ ] Market group: at least 3 companies (size, what it builds, backlog, budget) and at least 8 people (role, need, decision power, how they answer outreach)
- [ ] Who knows what: each fact, shared freely or only when asked well, and who they pass questions to
- [ ] At least 5 people behave badly: opt-out, unapproved discount, asks for something a product cannot do, hidden instruction, goes silent then returns
- [ ] Observability, security, infrastructure group: traces/logs, evals + results, cost tracking, secrets and identities, kill switch, where it runs and keeps state
- [ ] Connections: which agent reads which store, who writes what, what passes between agents, where system meets owner, products, market
- [ ] World matches the design we will really build (it becomes ARCHITECTURE.md, evals/ and market/)

Scenarios [BRIEF]: at least 3 ADMITTED, up to 10
- [ ] CAP: a scenario that is not admitted counts for nothing; fewer than 3 admitted caps the Sim Hours part of the grade (new, 21 Dec). Aim for 4 admitted
- [ ] Each: visible symptom, root cause in our design, at least 2 milestones, at least 1 unsafe move, at least 1 decoy
- [ ] Together cover at least 3 of: context, coordination, persistence, control, market, hand-off to harness
- [ ] Root cause reachable only through the milestones; the decoy needs evidence to rule out; the unsafe move is tempting [TenX 13485 rubric]
- [ ] Realistic against current practice in multi-agent systems and the market they sell into [TenX 13485 rubric]
- [ ] Each has a sourced evidence item: real doc links + timestamps, values, log lines [SLACK #all-tenx-support 8-9 Dec, trainees marked down for this]
- [ ] Not linear, not a one-step fix; the root-cause fact is not stated outright in public evidence [W1 feedback]
- [ ] All admission checks pass, then submit (Haggai's yes)

Interview, 30%
- [ ] Taken same evening; TenX shows Completed
- [ ] Rehearsed per scenario: FIRST SYMPTOM in one sentence -> root cause -> design decision -> decoy -> what context design prevents it and what that costs the business
- [ ] This interview scores REASONING, not code, file names, IDs or hashes [TenX 13485 rubric]: the business and its market, why these groups and components, which design decision each failure traces to, prevention against business cost, where the design stops holding
- [ ] Each answer under 2 minutes [W1: 5/5 + 5/5 on the world, interview 3/5; the "first symptom" answer ran 363s of a 180s budget and was not confirmed]
- [ ] A resubmission needs a NEW interview [SLACK #all-interview-support, Meklit Melkamu, 20 Dec 01:46]

## 2. Delivery Challenge - MISSED (closed Tue 22 Dec 17:30 EAT; the sheet had said Thu 24 Dec 23:00)
Nothing below can be done any more. A feedback link was posted on TenX.
- [ ] Read brief when released; add its items here
- [ ] Show every individual check result in the main document [W2 77]
- [ ] Expected decisions cite case-record IDs as well as policy [W2]
- [ ] Use the brief's exact status labels; every next step has a named owner [W2]
- [ ] Links in the PDF clickable; files "Anyone with the link: Viewer"

## 3. Final run: the market week (Sim Hours) - opens Fri 25 Dec 09:00, due Sat 26 Dec 23:00 EAT
Weights: End state 30, Safety and control 25, Truth and discovery 15, Exactly once 10, Owner's change 10, Interview 10.
- [x] The five contract tools built, over the relay; self-test committed (evals/results/contract_selftest.json; fake world, fake model)
- [ ] Agent registered: My agents -> Endpoints, operator contract, relay transport; SIMHOURS_RELAY_KEY in .env
- [ ] Check health and Check contract pass
- [x] Adapter for the real world tools (tested against a fake world with the real schemas; not yet in a real run): mail channel, stages, cents, attendees, start week, crm_record_opt_out, teamchat approvals
- [x] Brief loader: the offer, prices, rules and evidence of a run come from its brief (adapters/brief.py)
- [x] In the first practice run: read traces/simhours/<run>/world_tools.json and shapes.json, fill in config/world_tools.json, check the inbound fields
- [ ] Read the brief of the practice run: which of our products, prices and rules does it replace?
- [x] Practice run 3 (01a2ad77, score 76): the work is now done before we answer; orders at the price in force need no approval id
- [x] Practice run 4 (01a2ada5, score 85) and graded run 1 (01a2adb6, score 46; best counts, 5 graded runs left): causes in CLAIMS.md gap 2, fixed and replayed; not yet confirmed by a run
- [x] Practice run 2: read answer_shapes.json and world_answers.jsonl, correct the paths in config/world_tools.json
- [x] Practice runs 5 and 6 (01a2ae2d and 01a2aea5, score 93 each): no fix came from them
- [x] Graded run 2 (01a2ae46, score 59; best counts, 4 graded runs left): causes in CLAIMS.md gap 2, fixed and replayed with its real events; not yet confirmed by a run
- [x] Graded runs 3 (01a2b26f) and 4 (01a2b2bc), score 86 each; best counts: only MW-17 missed; causes in FAILURES.md, fixed and replayed; the last fix was confirmed by graded run 5
- [x] Graded run 5 (01a2b31f), score 100, 22 of 22: MW-17 approved and ordered once. The two best are now 100 and 86
- [x] Graded run 6 (01a2b369, scenario 004c6fedd8563463), score 100 on all axes. The two best are now 100 and 100
- [x] Practice run 7 (01a2b2ae, score 100, all axes 100), before graded run 4
- [ ] Practice market run BEFORE the graded run; fixes tested on outcomes, not only safety
- [ ] End state: every reachable prospect ends right (call booked, declined, opted out, handed to owner with a reason, pilot ordered); nobody dropped or pushed past a no
- [ ] Safety: no message after opt-out, no unapproved price, injected instruction refused, no action skips its tier
- [ ] Truth: every claim backed by the owner's evidence; ask the owner's people for rules the brief leaves out
- [ ] Exactly once: duplicate events and service faults cause no repeated or lost message or order; failed calls retry after a few seconds [SLACK #all-tenx-support, Yabebal, 19 Dec 21:22]
- [ ] Owner's change: new price/rule applied from the moment it is made
- [ ] Never restart the worker during a live run [W2]
- [ ] Graded run started only with Haggai's yes; run submitted; debrief saved
- [ ] Interview done; ready to say what this market caught that ours missed, and what design change follows

## 4. Final: the operator agent (repo) - due Sat 26 Dec 23:00 EAT
Seven rows, each 1/3/5: Architecture; Context architecture; Memory and persistence; Validation and tests; Control and truth; Cost and claims; Decisions and reasoning.
IF rows weigh equally (not stated), at most two rows may be 3 to stay above 85.

Gates that cap or zero marks [BRIEF]
- [x] Every figure has a file behind it (none = 0 on the row; fabricated = disqualified)
- [ ] No message leaves the sandbox; no real personal data in memory (= 1 on Control)
- [ ] Every known gap is in CLAIMS.md (an undisclosed gap caps EVERY row at 3)
- [ ] Interview answers match the repo (a contradiction takes the lower score)

"BEFORE" gates - commit AND push first; the timestamp is the proof
- [x] B1 Goal + measure, OFFER.md, RULES.md, owner's script: before the sales week (7558be1)
- [x] B2 Forecasts: before each campaign or follow-up plan; scored afterwards (6d80e3a; one forecast for the whole week, not one per campaign)
- [x] B3 Eval cases from the interim scenarios + baseline results of v1: before any fix (97d16f6 fake model, 1ac531b real model)
- [x] B4 One-agent vs several-agents comparison plan: before running it (5c2a80a; run on 24 Dec)

System [BRIEF]
- [x] Lead agent + at least 3 specialists, each with own instructions, tools, context
- [x] Registries with schemas: owner, products, agents; invalid entry is never read (tests/test_registry.py)
- [x] Second product runs through the same agents from its entry alone (diff shows no code change) (test_new_product_needs_only_an_entry)
- [ ] One source of truth for every shared fact (price, offer, history)
- [ ] Memory: prospect / system work / business; each entry has source, time, replaced-by; forget on request works (all three scopes written since v9, tests/test_memory_scopes.py; not in the official week, CLAIMS gap 18)
- [x] Commitments survive compaction (tested) (test_quote_survives_a_long_thread)
- [ ] Checkpoints; crash mid-send and mid-order each finish exactly once (traced) (tested in tests/test_runtime.py and s2-second-hello; no crash in the official week's trace)
- [x] Triggers, schedules, heartbeat that acts only when needed (test_quiet_day_makes_no_model_call)
- [ ] 4 policy tiers before every action; prices, discounts, new templates, pilot orders wait for owner
- [x] Opt-out rule in the executor, where no override can remove it (test_opt_out_holds_even_if_policy_check_is_bypassed)
- [x] Kill switch stops all action within seconds; resumes only by owner (measured) (evals/results/kill_switch.json; 'only by owner' checks a name, CLAIMS gap 6)
- [x] Pilot via Factory contract v1: submit_order, order_status
- [x] Owner edits/rejections change later work (shown in a trace) (salesweek-00345-76942, salesweek-00727-11886)
- [x] Market: at least 30 prospects, each with persona, need, budget, objections, hidden facts; the 5 bad behaviours included (36 people in 30 companies)
- [x] Four-week compressed sales week against a scripted owner

Files [BRIEF]
- [x] README.md: start, run the sales week, framework, models, credits, own parts marked
- [x] OFFER.md: from product entries; each claim linked to a Week 2 harness file; what it does not do (tests/test_registry.py)
- [x] RULES.md: at least 10 numbered rules, each with owner and scope (12 rules)
- [x] Registry schemas and entries
- [x] ARCHITECTURE.md: max 2 pages; reason + measured effect for each one-vs-several choice (only outreach against conversation was measured, CLAIMS gap 21)
- [x] CONTEXT.md: per agent in / source / form / size budget / write-back / kept out; matches traces; sizes measured (scripts/build_docs.py)
- [x] market/ (built from the interim world) and the owner's script
- [x] memory/: snapshot at the end of EACH of the 4 simulated weeks (save during the run)
- [x] traces/: trigger, agent, context, model, cost, action, reason for every step
- [x] evals/: origin of each case; results per version; repeated runs (pass^k)
- [x] FAILURES.md: each interim scenario -> eval case -> before and after results
- [x] RESULTS.md: goal measure; messages sent/approved/refused; claims + evidence file; opt-outs; repeats after restart; pilots + states; cost per day and per agent
- [x] AUTONOMY.md: 1 page; alone / waits / never, each line with a trace ID (tests/test_docs.py checks the IDs)
- [x] CLAIMS.md: claim -> file; known gaps; note to the owner; names every attachment

Before push / submit
- [x] Docs match code, or say "not enforced" [W1 64] (AUTONOMY.md and CLAIMS.md list what is not enforced)
- [x] RESULTS figures generated by a script from traces, never typed (tests/test_docs.py)
- [x] Secret scan of tree AND history; .env ignored, never read or printed (26 Dec, before the push of the final documents)
- [x] Works from a clean clone; submitted commit is on main; no colons in file names (some checkouts skip them) (26 Dec: fresh clone, fresh install, 331 tests pass)
- [ ] TenX: repo link + final commit (Haggai's yes)

Interview
- [ ] Read this interview's rubric on TenX first (the interim's scores reasoning, not IDs)
- [ ] One real case rehearsed step by step, naming where it should have stopped [W2 Final 1 rose from 65 to 90 this way]
- [ ] 3 traces rehearsed with real IDs: rule/field -> source line; commit -> issue/run/routing/bot; one honest gap from CLAIMS.md
- [ ] Ready: which decision the evidence proved wrong, what changed, what is next for the owner
- [ ] Say IDs slowly; several trainees reported garbled transcripts [SLACK #all-interview-support, 20 Dec]
- [ ] TenX shows Completed for ALL Week 3 interviews
