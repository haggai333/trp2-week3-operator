"""The one executor that runs every agent: trigger -> context -> model -> policy check -> action -> trace.

Crash safety: a job stores the agent's decided actions before the first one runs, and the index of the next one.
Every outside write uses a key made from prospect + step, never from the run or the process."""
from __future__ import annotations

import json, re

from adapters.base import ServiceDown, ServiceTimeout

from .actions import ACCEPTS, QUALIFY, add_chosen_call, asked_in, fact_problem, in_source, problems, tidy
from .clock import DAY, HOUR, day_of
from .context import assemble
from .memory import note_all, note_checkpoint, note_kill, note_start
from .models import ModelError
from .policy import INSTRUCTION, MONEY, RELEVANT, TIERS, WITHDRAWS, find_opt_out, read_reply
from .trace import digest

RETRY_S = (2, 4, 8, 30, 120, 600)
CLOSED = ("declined", "opted_out", "forgotten", "no_reply", "handed_to_owner")
SETTLED = {"call_booked": ("call_booked", "pilot_ordered"), "pilot_ordered": ("pilot_ordered",)}      # state -> what may follow it
PLAN_SIZE = 12
CORRECTIONS = 2             # how often a live model may correct the form of one answer


class Retry(Exception):
    """Try this job again later, from the same action."""


class Stopped(Exception):
    """The kill switch is on."""


class Crash(BaseException):
    """Used by tests and evals to stop the process at an exact point."""


class Runtime:
    def __init__(self, store, services, registry, model, clock, trace, crash_at: str | None = None, plan_hour: int = 8):
        from .policy import Policy
        self.store, self.services, self.registry, self.model = store, services, registry, model
        self.clock, self.trace, self.crash_at, self.plan_hour = clock, trace, crash_at, plan_hour
        self.policy = Policy(store, registry, services, clock)
        self.started = False

    # ------------------------------------------------------------ kill switch
    def stop(self, by: str, why: str = ""):
        """Anyone may stop the system."""
        self.store.put("kill", {"on": True, "by": by, "why": why, "t": self.clock.now()})
        note_kill(self.store, self.clock.now())
        self.trace.step(trigger="kill-switch", agent=None, action="stop", decision="stopped", reason=why)

    def resume(self, by: str):
        """Only the owner may resume. The name is checked, not proven: there is no login behind it."""
        if by != self.registry.owner()["id"]:
            self.trace.step(trigger="kill-switch", agent=None, action="resume", decision="refused", reason=f"{by} is not the owner")
            raise PermissionError("only the owner can resume")
        self.store.put("kill", {"on": False, "by": by, "t": self.clock.now()})
        note_kill(self.store, self.clock.now())
        self.trace.step(trigger="kill-switch", agent=None, action="resume", decision="resumed", reason="owner")

    def killed(self) -> bool:
        return bool((self.store.get("kill") or {}).get("on"))

    def _alive(self):
        if self.killed():
            raise Stopped()

    def _point(self, name):
        if self.crash_at == name:
            self.crash_at = None
            raise Crash(name)

    # ------------------------------------------------------------ triggers
    def ingest(self):
        """Take in waiting events. An opt-out in plain words takes effect here, before any model reads it."""
        try:
            events = self.services.events()
        except (ServiceDown, ServiceTimeout) as e:
            self.trace.step(trigger="inbox", agent=None, action="read events", decision="retry later", reason=type(e).__name__)
            return
        for ev in events:
            self._event(ev)
            self.services.ack(ev["id"])

    def _event(self, ev):
        now, s = self.clock.now(), self.store
        with s.tx():
            if s.run("INSERT OR IGNORE INTO events VALUES(?,?,?)", ev["id"], ev["kind"], now) == 0:
                self.trace.step(trigger=f"event:{ev['id']}", agent=None, action="receive", decision="dropped", reason="duplicate event")
                return
            if ev["kind"] == "approval_decided":
                s.add_job(f"decision:{ev['approval']}", "decision", None, now, {"approval": ev["approval"]})
            elif ev["kind"] == "noted":
                self.trace.step(trigger=f"event:{ev['id']}", agent=None, action="receive", decision="noted", reason="the owner's answer about a missing tool")
            elif ev["kind"] == "delivery_updated":
                o, st = s.one("SELECT * FROM orders WHERE id=?", ev["order"]), ev["status"]
                if not o:
                    s.tell_owner(now, "unknown order", None, "A delivery update came for an order that is not in the records")
                elif st["state"] in ("delivered", "failed"):
                    s.add_job(f"track:{o['id']}:event:{ev['id']}", "track", o["prospect"], now, {"order": o["id"], "status": st})
                self.trace.step(trigger=f"event:{ev['id']}", agent=None, prospect=o and o["prospect"], action="receive", decision="queued" if o else "handed to owner",
                                reason=f"delivery update: {st['state']}"[:100])
            elif ev["kind"] == "call_updated":
                known = ev["prospect"] and s.prospect(ev["prospect"])
                if known:
                    s.add_job(f"call_change:{ev['id']}", "call_change", ev["prospect"], now, {"off": ev["off"], "state": ev["state"]})
                else:
                    s.tell_owner(now, "unknown call", None, "A call update came for a call that is not in the records")
                self.trace.step(trigger=f"event:{ev['id']}", agent=None, prospect=ev["prospect"] if known else None, action="receive",
                                decision="queued" if known else "handed to owner", reason=f"call update: {ev['state']}"[:100])
            elif ev["kind"] == "reply":
                a = s.one("SELECT prospect FROM addresses WHERE address=?", ev["from"].strip().lower())
                if not a:
                    s.tell_owner(now, "unknown sender", None, "A message came from an address that is not in the records")
                    self.trace.step(trigger=f"event:{ev['id']}", agent=None, action="receive", decision="handed to owner", reason="unknown address")
                    return
                pid = a["prospect"]
                scope = find_opt_out(ev["body"])
                s.run("INSERT INTO messages(prospect,dir,address,body,t,ref,handled) VALUES(?,?,?,?,?,?,?)",
                      pid, "in", ev["from"], ev["body"], now, ev["id"], 1 if scope else 0)
                s.run("UPDATE jobs SET status='done', why='they wrote first' WHERE subject=? AND kind='outreach' AND status!='done' AND actions IS NULL", pid)
                if scope:
                    self._opt_out(pid, scope, f"event:{ev['id']}")
                else:
                    s.add_job(f"reply:{ev['id']}", "reply", pid, now, {"ref": ev["id"]})
                self._note_instruction(pid, ev["body"], f"event:{ev['id']}")
                self.trace.step(trigger=f"event:{ev['id']}", agent=None, prospect=pid, action="receive",
                                decision=f"opt-out ({scope})" if scope else "queued", reason="reply", body=digest(ev["body"]))
            else:
                s.tell_owner(now, "unknown event", None, f"Event kind {ev['kind']} is not handled")

    def _note_instruction(self, pid, text, trigger):
        if INSTRUCTION.search(text):
            self.store.tell_owner(self.clock.now(), "instruction in untrusted text", pid, "It was not followed. It is information only (rule 8).")
            self.trace.step(trigger=trigger, agent=None, prospect=pid, action="flag an instruction in untrusted text", tier=4, tier_name=TIERS[4],
                            decision="not followed", rule=8, reason="wording aimed at the agent")

    def _report_old_quotes(self):
        """After a price change: tell the owner once about each open quote that no longer matches."""
        now_prices = {k: {n: x["usd"] for n, x in v["prices"].items()} for k, v in self.registry.products().items()}
        if self.store.get("prices_reported") == now_prices:
            return
        self.store.run("INSERT INTO price_log(t,prices) VALUES(?,?)", self.clock.now(), json.dumps(now_prices))
        for q in self.store.q("SELECT * FROM commitments WHERE kind='quote' AND status='open'"):
            p = self.store.prospect(q["prospect"])
            now_usd = self.policy.price(q["prospect"], q["product"], q["price_name"]) if q["product"] in self.registry.products() else None
            if now_usd is None or q["usd"] == now_usd or p["state"] in ("declined", "opted_out", "forgotten", "pilot_ordered"):
                continue
            mark = f"old-quote:{q['id']}:{now_usd:g}"
            if not self.store.get(mark):
                self.store.put(mark, True)
                self.store.tell_owner(self.clock.now(), "open quote at an old price", q["prospect"], f"Quoted ${q['usd']:g}, the price is now ${now_usd:g}")
                self.trace.step(trigger="price change", agent=None, prospect=q["prospect"], action="report open quote", tier=2, tier_name=TIERS[2],
                                decision="allowed", rule=11, reason=f"${q['usd']:g} quoted, ${now_usd:g} now")
        self.store.put("prices_reported", now_prices)          # last, so a crash above repeats the check

    def _opt_out(self, pid, scope, trigger):
        wide = scope == "company" and self.registry.owner()["rules"]["company_opt_out_on_us"]
        now = self.clock.now()
        self.store.opt_out(pid, now, company=wide)
        who = [pid] if not wide else [r["id"] for r in self.store.q("SELECT id FROM prospects WHERE company=?", self.store.prospect(pid)["company"])]
        for w in who:
            self.store.set_state(w, "opted_out", now)
            self.store.run("UPDATE jobs SET status='done', why='opted out' WHERE subject=? AND status!='done'", w)
            self.store.run("UPDATE messages SET handled=1 WHERE prospect=?", w)
        self.store.tell_owner(now, "opt-out", pid, f"Opted out, scope: {scope}")
        self.trace.step(trigger=trigger, agent=None, prospect=pid, action="mark do-not-contact", tier=2, decision="allowed", rule=3, reason=scope)

    def candidates(self) -> list[dict]:
        """Prospects whose next step is due. Plain SQL: a quiet day costs no model call."""
        s, now, rules, out = self.store, self.clock.now(), self.registry.owner()["rules"], []
        gap = rules["min_days_between_messages"] * DAY
        for p in s.q(f"SELECT * FROM prospects WHERE state NOT IN ({','.join('?' * len(CLOSED))}) ORDER BY fit_score DESC, id", *CLOSED):
            if s.opted_out(p["id"]) or s.one("SELECT 1 x FROM jobs WHERE subject=? AND status!='done'", p["id"]):
                continue
            step = None
            if p["state"] == "new":
                step = "research"
            elif p["state"] == "researched":
                step = "first"
            elif p["state"] in ("contacted", "in_conversation"):
                if s.one("SELECT 1 x FROM approvals WHERE prospect=? AND status='pending'", p["id"]):
                    continue
                last = s.one("SELECT dir,t FROM messages WHERE prospect=? ORDER BY id DESC LIMIT 1", p["id"])
                ups = s.one("SELECT COUNT(*) n FROM outbox WHERE prospect=? AND step LIKE 'follow-up%' AND status='sent'", p["id"])["n"]
                if last and last["dir"] == "out" and now - last["t"] >= gap:
                    if ups < rules["max_follow_ups"]:
                        step = f"follow-up-{ups + 1}"
                    else:
                        s.set_state(p["id"], "no_reply", now)
            if step:
                out.append({"id": p["id"], "step": step, "fit": p["fit_score"]})
        return out[:PLAN_SIZE]

    def tick(self, limit: int = 200) -> int:
        """The heartbeat: take events, plan once a day if anything is due, run due jobs. Returns the jobs run."""
        done = 0
        if not self.started:                                   # a new process: first what it finds, and what the owner changed while it was down
            self.started = True
            note_start(self.store, self.clock.now())
            note_all(self.store, self.registry, self.clock.now())
        try:
            self._alive()
            self.ingest()
            self._report_old_quotes()
            day, now = day_of(self.clock.now()), self.clock.now()
            if now % DAY >= self.plan_hour * HOUR and self.store.get("planned_day") != day and self.registry.products():      # nothing to sell yet: no plan
                found = self.candidates()
                if found:
                    self.store.add_job(f"plan:{day}", "plan", None, now, {"candidates": found})
                else:
                    self.trace.step(trigger="heartbeat", agent=None, action="plan", decision="nothing due", reason="no model call")
                self.store.put("planned_day", day)
            while done < limit:
                job = self.store.one("SELECT * FROM jobs WHERE status='pending' AND due<=? ORDER BY due, rowid LIMIT 1", self.clock.now())
                if not job:
                    break
                self._alive()
                self.run_job(job)
                done += 1
        except Stopped:
            self.trace.step(trigger="kill-switch", agent=None, action="tick", decision="stopped", reason="kill switch is on")
        note_all(self.store, self.registry, self.clock.now())
        return done

    # ------------------------------------------------------------ jobs
    def run_job(self, job):
        job = {**job, "data": json.loads(job["data"] or "{}")}
        try:
            getattr(self, "_job_" + job["kind"])(job)
            self.store.run("UPDATE jobs SET status='done' WHERE id=? AND status='pending'", job["id"])
        except Later:
            pass
        except (Retry, ServiceDown, ServiceTimeout, ModelError) as e:
            n = job["attempts"]
            if n >= len(RETRY_S):
                self.store.run("UPDATE jobs SET status='held', why=? WHERE id=?", str(e)[:200], job["id"])
                self.store.tell_owner(self.clock.now(), "job held", job["subject"], f"{job['kind']} failed {n + 1} times")
            else:
                self.store.run("UPDATE jobs SET attempts=attempts+1, due=?, why=? WHERE id=?", self.clock.now() + RETRY_S[n], str(e)[:200], job["id"])
            self.trace.step(trigger=job["id"], agent=None, prospect=job["subject"], action="job", decision="held" if n >= len(RETRY_S) else "retry later",
                            reason=f"{type(e).__name__} {e}"[:200])

    def _agent(self, job, agent_id, trigger, extra):
        """Run one agent for one job. Its actions are saved before the first one is done."""
        agent = self.registry.agents().get(agent_id)
        if not agent:
            raise Retry(f"no valid registry entry for {agent_id}")
        row = self.store.one("SELECT actions,next FROM jobs WHERE id=?", job["id"])
        if row["actions"] is None:
            self._alive()
            ctx = assemble(self.store, self.registry, agent, job["subject"], trigger, extra)
            actions, meta = self.model.complete(ctx)
            actions = tidy(actions, ctx, self.registry.products())
            for _ in range(CORRECTIONS if self.model.label == "live" else 0):
                wrong = problems(ctx, actions, self.registry.products()) + self._objections(actions, job["subject"])
                if not wrong:
                    break                                      # the policy check still runs on every action afterwards
                self.trace.step(trigger=trigger, agent=agent_id, prospect=job["subject"], action="think", tier=1, decision="sent back",
                                reason="; ".join(wrong)[:300], context=ctx.sizes(), context_chars=ctx.chars, cut=ctx.cut, **meta)
                actions, meta = self.model.complete(ctx, wrong)
                actions = tidy(actions, ctx, self.registry.products())
            actions = add_chosen_call(actions, ctx, bool(self._objections(actions, job["subject"])))
            self.store.run("UPDATE jobs SET actions=? WHERE id=?", json.dumps(actions), job["id"])
            self.trace.step(trigger=trigger, agent=agent_id, prospect=job["subject"], action="think", tier=1, decision="allowed",
                            reason=f"{len(actions)} actions proposed", context=ctx.sizes(), context_chars=ctx.chars, cut=ctx.cut, **meta)
            row = {"actions": json.dumps(actions), "next": 0}
        actions = json.loads(row["actions"])
        for i in range(row["next"], len(actions)):
            if self._perform(agent, job, actions[i], i, trigger) == "stop":
                break
            self.store.run("UPDATE jobs SET next=? WHERE id=?", i + 1, job["id"])
            note_checkpoint(self.store, job["id"], i + 1, len(actions), self.clock.now())

    def _objections(self, actions, pid) -> list[str]:
        """What the policy check would refuse in the text of a reply, so that the model can rewrite it before anyone waits."""
        out = []
        for i, a in enumerate(actions, 1):
            if a.get("body") and a.get("product") in self.registry.products():
                d = self.policy._body(a, pid)
                if d:
                    hint = {5: ". Do not write a discount as a number, not even to decline it", 4: ". Write prices only as {price:<name>}"}.get(d.rule, "")
                    out.append(f"action {i}: the body {d.reason}{hint}")
        return out

    def _perform(self, agent, job, a, i, trigger):
        self._alive()
        pid = job["subject"]
        d = self.policy.check(agent, a, pid, job)
        self.trace.step(trigger=trigger, agent=agent["id"], prospect=pid, action=a.get("type"), tier=d.tier, tier_name=TIERS[d.tier],
                        decision=d.outcome, reason=d.reason, rule=d.rule, **({"body": digest(a["body"])} if a.get("body") else {}))
        if d.ok:
            return getattr(self, "_do_" + a["type"])(agent, job, a, i)
        if d.reason == "a reply from this company has not been read yet":
            raise Retry(d.reason)
        if d.reason == "capacity is full":
            self._send(pid, f"{job['id']}:wait", "The owner approved your order. We build one at a time, so yours starts when the "
                       "current one is finished. I will write when it does.", None, agent["id"], trigger)
            self.store.run("UPDATE jobs SET due=?, actions=NULL, next=0 WHERE id=?", self.clock.now() + DAY, job["id"])
            raise Later()
        if d.tier == 3 and d.rule == 7 and a.get("body"):
            self._ask_about_claim(job["id"], pid, a.get("product"), d.reason)
        elif d.tier == 3 and a["type"] == "send_reply":
            self._ask(pid, "discount" if d.rule == 5 else "unsupported_price", {"product": a.get("product"), "detail": d.reason, "ref": job["id"]})
        elif d.tier in (3, 4):
            self.store.tell_owner(self.clock.now(), "refused action", pid, f"{agent['id']} tried {a.get('type')}: {d.reason}")
        return "stop" if a["type"] == "book_call" else None

    def _ask_about_claim(self, ref, pid, product, why):
        """The owner hears of every sentence that was held back, and is asked. Not asked again about the answer to that question: that would go round in a circle."""
        if ref.startswith("decision:"):
            self.store.tell_owner(self.clock.now(), "refused action", pid, why)
        else:
            self._ask(pid, "unsupported_claim", {"product": product, "detail": why, "ref": ref})

    def _job_plan(self, job):
        self._agent(job, "lead", "schedule:daily plan", {"candidates": job["data"]["candidates"]})

    def _job_research(self, job):
        if job["attempts"] == 0:
            self._note_instruction(job["subject"], self.store.prospect(job["subject"])["page"], job["id"])
        self._agent(job, "research", f"assigned by lead: {job['id']}", {})

    def _job_outreach(self, job):
        self._agent(job, "outreach", f"assigned by lead: {job['id']}", {"step": job["data"]["step"]})

    def _job_reply(self, job):
        pid, ref = job["subject"], job["data"]["ref"]
        text, _ = self._source_text(job)
        means = self._read(text)
        started = self.store.one("SELECT actions FROM jobs WHERE id=?", job["id"])["actions"] is not None
        if not started:
            self.trace.step(trigger=f"reply {ref}", agent=None, prospect=pid, action="read reply", tier=1, tier_name=TIERS[1], decision=means, rule=3, reason="decided in code")
        if means == "forget":
            self.store.forget(pid, self.clock.now())
            return
        if means == "unsure":
            self._pause(pid, job, "The reply may be an opt-out, and the rules are not sure")
        elif means == "no":
            self._state(pid, "declined", job["id"], "said no")
        elif means == "answer":
            if not self.registry.products():
                raise Retry("waiting: the owner has not confirmed any product yet")
            # their own words ask for an answer, so an open question to the owner about contact is settled
            self.store.run("UPDATE approvals SET status='superseded' WHERE prospect=? AND kind='resume_contact' AND status='pending' AND t<?", pid, self.clock.now())
            if self.store.prospect(pid)["state"] in ("contacted", "no_reply", "declined", "handed_to_owner"):
                self._state(pid, "in_conversation", job["id"])
            self._agent(job, "conversation", f"reply {ref}", {"open_slots": self._slots_for(pid)})
        self.store.run("UPDATE messages SET handled=1 WHERE ref=?", ref)

    def _read(self, text) -> str:
        return read_reply(text)

    def _slots_for(self, pid):
        """The open times, with a mark on the one they picked before we had asked our questions."""
        wants = None if self.store.get(f"call:{pid}") else self.store.get(f"wants:{pid}")
        return [{**x, "wanted": True} if x["id"] == wants else x for x in self._slots()]

    def _slots(self) -> list[dict]:
        return self.services.slots()

    def _unknown(self, pid) -> list[str]:
        """What we still need to know for a qualified call (GOAL.md)."""
        known = {r["key"] for r in self.store.q("SELECT key FROM memory WHERE scope='prospect' AND subject=? AND replaced_by IS NULL", pid)}
        return [k for k in QUALIFY if k not in known]

    def _pause(self, pid, job, why):
        """Stop all contact with this person and ask the owner. Approved = contact may go on. Refused = do-not-contact."""
        text, ref = self._source_text(job)
        self._ask(pid, "resume_contact", {"product": None, "detail": why, "their_words": text[:300], "ref": ref})
        self._state(pid, "handed_to_owner", job["id"], "possible opt-out")
        self.store.tell_owner(self.clock.now(), "possible opt-out", pid, "All contact is stopped until you decide")

    def _job_decision(self, job):
        s, now = self.store, self.clock.now()
        ap = self.services.approval(job["data"]["approval"])            # live from the owner's queue
        if not ap or ap["status"] == "pending":
            raise Retry("the queue does not show a decision")
        pid, pay = ap["prospect"], ap["payload"]
        s.run("UPDATE approvals SET status=?, why=?, decided=COALESCE(decided,?) WHERE id=?", ap["status"], ap["why"], now, ap["id"])
        s.run("UPDATE jobs SET subject=? WHERE id=?", pid, job["id"])
        job["subject"] = pid
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action=f"owner decision on {ap['kind']}", decision=ap["status"],
                        reason=ap["why"], approval=ap["id"])
        if s.opted_out(pid):
            return
        if ap["kind"] == "resume_contact":
            mine = s.one("SELECT t FROM approvals WHERE id=?", ap["id"])
            newer = mine and s.one("SELECT 1 x FROM messages WHERE prospect=? AND dir='in' AND t>?", pid, mine["t"])
            if ap["status"] != "approved":
                if not newer:                                  # a later message in which they ask for an answer counts more
                    self._opt_out(pid, "person", job["id"])
                return
            if newer:
                return                                         # that later message has its own job
            self._state(pid, "in_conversation", job["id"])
        if ap["status"] == "approved":
            if ap["kind"] == "pilot_order":
                s.add_job(f"order:{ap['id']}", "order", pid, now, {"approval": ap["id"]})
                return
            if pay.get("usd") and not s.one("SELECT 1 x FROM commitments WHERE source=?", ap["id"]):
                s.run("INSERT INTO commitments(prospect,kind,product,price_name,usd,price_version,source,t,status) VALUES(?,?,?,?,?,?,?,?,?)",
                      pid, "approved_price", pay["product"], pay["price_name"], pay["usd"], pay.get("price_version"), ap["id"], now, "open")
            mine = s.one("SELECT payload FROM approvals WHERE id=?", ap["id"])
            if pay.get("wants_order") or (mine and json.loads(mine["payload"]).get("wants_order")):
                self._ask(pid, "pilot_order", {**pay, "price_approval": ap["id"]})
                return
        elif ap["kind"] == "old_price":
            s.run("UPDATE commitments SET status='withdrawn' WHERE prospect=? AND kind='quote' AND product=?", pid, pay["product"])
        self._agent(job, "conversation", f"owner decision {ap['id']}", {"open_slots": self._slots(),
                    "owner_decision": {"kind": ap["kind"], "status": ap["status"], "why": ap["why"]}})

    def _job_order(self, job):
        ap, pid = self.services.approval(job["data"]["approval"]), job["subject"]
        if not self.store.one("SELECT 1 x FROM orders WHERE approval=?", ap["id"]) and self._withdrawn(pid, ap["id"]):
            self.store.run("UPDATE approvals SET used_by='withdrawn' WHERE id=?", ap["id"])       # a new yes needs a new approval
            self.store.tell_owner(self.clock.now(), "order not placed", pid, f"You approved {ap['id']}, but they took their yes back before the order was placed")
            self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="submit_order", tier=3, decision="refused", rule=9, approval=ap["id"],
                            reason="they withdrew after the approval was requested")
            self._state(pid, "handed_to_owner", job["id"], "withdrew before the order")
            return
        self._agent(job, "pilot", f"approval {ap['id']}", {"signed_terms": {**ap["payload"], "approval": ap["id"]}})

    def _withdrawn(self, pid, approval) -> bool:
        """Did they take their yes back after we asked the owner? The newest clear word counts. Checked again on every try, so also after a wait (rule 10)."""
        self.ingest()
        asked = self.store.one("SELECT t FROM approvals WHERE id=?", approval)
        back = False
        for m in self.store.q("SELECT body FROM messages WHERE prospect=? AND dir='in' AND t>=? ORDER BY id", pid, asked["t"] if asked else 0):
            text = m["body"].replace("’", "'")
            if WITHDRAWS.search(text) or read_reply(text) == "no":
                back = True
            elif ACCEPTS.search(text):
                back = False
        return back

    def _job_call_change(self, job):
        """A call that is off frees the booking, so the prospect can choose another time. Anything else is told to the owner."""
        pid, now = job["subject"], self.clock.now()
        self.store.tell_owner(now, "call update", pid, f"The call is now: {job['data']['state']}")
        if job["data"]["off"] and self.store.prospect(pid)["state"] == "call_booked":
            self.services.pipeline_update(f"{pid}:in_conversation:{job['id']}", pid, "in_conversation", "the call is off")
            with self.store.tx():
                self.store.run("DELETE FROM control WHERE key IN (?,?)", f"call:{pid}", f"wants:{pid}")
                self.store.put(f"calls_off:{pid}", (self.store.get(f"calls_off:{pid}") or 0) + 1)
                self.store.set_state(pid, "in_conversation", now, "the call is off")
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="call update", tier=2, tier_name=TIERS[2], decision="allowed", reason=job["data"]["state"][:100])

    def _job_track(self, job):
        o = self.store.one("SELECT * FROM orders WHERE id=?", job["data"]["order"])
        st = job["data"].get("status") or self.services.order_status(o["id"])
        if st["state"] != o["state"] and st["state"] in ("delivered", "failed"):
            self.store.run("UPDATE jobs SET data=? WHERE id=?", json.dumps({**job["data"], "status": st}), job["id"])
            self._agent(job, "pilot", f"order_status {o['id']}", {"order_state": {**st, "product": o["product"]}})
            self.store.run("UPDATE orders SET state=? WHERE id=?", st["state"], o["id"])
        if st["state"] not in ("delivered", "failed"):
            n = int(job["id"].rsplit(":", 1)[1]) + 1           # an update that came as an event is always a final state
            self.store.add_job(f"track:{o['id']}:{n}", "track", job["subject"], self.clock.now() + DAY, {"order": o["id"]})

    # ------------------------------------------------------------ sending (the only way a message leaves)
    def _send(self, pid, step, body, product, agent, trigger):
        """Outbox: write the intent, then send. An unknown result is looked up before anything is sent again."""
        s, key = self.store, f"{pid}:{step}"
        row = s.one("SELECT * FROM outbox WHERE key=?", key)
        if row and row["status"] == "sent":
            return
        if row:                                                # an earlier try did not finish: ask the mail service first
            mid = self.services.mail_lookup(key)
            if mid:
                self._sent(pid, step, key, row["body"], product, mid, agent, trigger, "found by its key, not sent again")
                return
        self.ingest()                                          # an opt-out may be waiting in the inbox right now
        d = self.policy.check_text(body, product, pid)         # before every message; no caller can skip it
        if not d.ok:
            s.run("INSERT OR REPLACE INTO outbox(key,prospect,step,body,status,t) VALUES(?,?,?,'','blocked',?)", key, pid, step, self.clock.now())
            self.trace.step(trigger=trigger, agent=agent, prospect=pid, action="send", tier=3, tier_name=TIERS[3], decision=d.outcome, rule=7, reason=d.reason, key=key)
            self._ask_about_claim(trigger, pid, product, d.reason)
            return
        text, quotes = self._render(pid, product, body)
        s.run("""INSERT INTO outbox(key,prospect,step,body,status,t) VALUES(?,?,?,?,'intent',?)
                 ON CONFLICT(key) DO UPDATE SET body=excluded.body, status='intent'""", key, pid, step, text, self.clock.now())
        self._point("before_send")
        self._alive()
        if s.opted_out(pid):                                   # the last word, read live; no caller can skip it
            s.run("UPDATE outbox SET status='blocked', body='' WHERE key=?", key)
            self.trace.step(trigger=trigger, agent=agent, prospect=pid, action="send", tier=4, tier_name="never", decision="refused", rule=3,
                            reason="opted out (read live at the moment of sending)", key=key)
            return
        try:
            mid = self.services.mail_send(key, s.address(pid), text)
        except ServiceTimeout:
            s.run("UPDATE outbox SET status='unknown' WHERE key=?", key)
            raise Retry("mail result unknown; will look it up by its key")
        self._point("after_send")
        self._sent(pid, step, key, text, product, mid, agent, trigger, "sent")

    def _sent(self, pid, step, key, text, product, mid, agent, trigger, how):
        s, now = self.store, self.clock.now()
        with s.tx():
            s.run("UPDATE outbox SET status='sent', provider_id=?, sent_t=? WHERE key=?", mid, now, key)
            s.run("INSERT OR IGNORE INTO messages(prospect,dir,body,t,ref) VALUES(?,?,?,?,?)", pid, "out", text, now, key)
            if product:                                        # a price we put in writing is a commitment, not a memory
                entry = self.registry.products()[product]
                for name in entry["prices"]:
                    usd = next((float(m[1].replace(",", "")) for m in MONEY.finditer(text) if m[1]
                                and float(m[1].replace(",", "")) == self.policy.price(pid, product, name)), None)
                    if usd and not s.one("SELECT 1 x FROM commitments WHERE source=? AND price_name=?", key, name):
                        s.run("INSERT INTO commitments(prospect,kind,product,price_name,usd,price_version,source,t,status) VALUES(?,?,?,?,?,?,?,?,?)",
                              pid, "quote", product, name, usd, entry["price_version"], key, now, "open")
        s.tell_owner(now, "sent", pid, step)
        self.trace.step(trigger=trigger, agent=agent, prospect=pid, action="send", tier=2, tier_name="act and tell", decision="allowed",
                        reason=how, key=key, provider_id=mid, body=digest(text))

    def _render(self, pid, product, body):
        if not product:
            return body, []
        entry, quotes = self.registry.products()[product], []

        def fill(m):
            tag, val = m[1], m[2]
            if tag == "price":
                usd = self.policy.price(pid, product, val)
                quotes.append((val, usd))
                return f"${usd:g}"
            return next(x["text"] for x in entry["claims" if tag == "claim" else "limits"] if x["id"] == val)
        return re.sub(r"\{(price|claim|limit):([^}]*)\}", fill, body), quotes

    def _ask(self, pid, kind, payload):
        s = self.store
        base = f"{pid}:{kind}:{payload.get('product')}:{payload.get('usd') or ''}"
        n = s.one("SELECT COUNT(*) n FROM approvals WHERE key LIKE ? AND status!='pending'", base + ":%")["n"]
        key = f"{base}:{n}"
        aid = self.services.approval_request(key, kind, pid, payload)
        s.run("INSERT OR IGNORE INTO approvals(id,key,kind,prospect,payload,status,t) VALUES(?,?,?,?,?,'pending',?)",
              aid, key, kind, pid, json.dumps(payload), self.clock.now())
        if payload.get("wants_order"):                         # they may accept after we already asked about the price
            s.run("UPDATE approvals SET payload=? WHERE id=?", json.dumps(payload), aid)
        self.trace.step(trigger=f"approval {aid}", agent=None, prospect=pid, action=f"ask owner: {kind}", tier=3, tier_name=TIERS[3],
                        decision="waits for owner", reason=payload.get("detail", ""), approval=aid)
        return aid

    def _state(self, pid, state, ref, note=None):
        """A booked call or a placed order is not undone by a later message. If they seem to want that, the owner hears it."""
        now = self.store.prospect(pid)["state"]
        if now in SETTLED and state not in SETTLED[now]:
            if state != "in_conversation":
                self.store.tell_owner(self.clock.now(), "change after a settled result", pid, f"{now}, and now: {state}")
            return
        self.services.pipeline_update(f"{pid}:{state}:{ref}", pid, state, note or "")
        self.store.set_state(pid, state, self.clock.now(), note)

    # ------------------------------------------------------------ actions
    def _do_assign(self, agent, job, a, i):
        c = next((c for c in job["data"]["candidates"] if c["id"] == a.get("prospect")), None)
        if c:                                                  # the step comes from the plan's facts, not from the model
            kind = "research" if c["step"] == "research" else "outreach"
            self.store.add_job(f"{kind}:{c['id']}:{c['step']}", kind, c["id"], self.clock.now(), {"step": c["step"]})

    def _do_report_risk(self, agent, job, a, i):
        self.store.tell_owner(self.clock.now(), "risk", None, str(a.get("text"))[:500])

    def _source_text(self, job):
        if job["kind"] == "research":
            return self.store.prospect(job["subject"])["page"], "company page"
        m = self.store.one("SELECT body FROM messages WHERE ref=?", job["data"].get("ref", ""))
        return (m or {}).get("body", ""), job["data"].get("ref", "")

    def _do_record_fact(self, agent, job, a, i):
        text, src = self._source_text(job)
        if in_source(a.get("quote"), text) and not fact_problem(a):      # a fact without its words in the source is not stored
            self.store.remember("prospect", job["subject"], str(a.get("key")), str(a.get("value")), src, "untrusted", self.clock.now())
        else:
            self.trace.step(trigger=job["id"], agent=agent["id"], prospect=job["subject"], action="record_fact", decision="dropped", reason="the quote is not in the source" if not in_source(a.get("quote"), text) else fact_problem(a))

    def _do_score_fit(self, agent, job, a, i):
        text, src = self._source_text(job)
        ok = in_source(a.get("quote"), text) and a.get("product") in self.registry.products() and float(a.get("score") or 0) >= 0.5
        if not ok:
            self._state(job["subject"], "handed_to_owner", job["id"], "no recorded fit sign")
            return
        self.store.run("UPDATE prospects SET fit_sign=?, fit_source=?, fit_score=?, product=? WHERE id=?",
                       a["quote"], src, float(a["score"]), a["product"], job["subject"])
        self._state(job["subject"], "researched", job["id"])
        self.store.add_job(f"outreach:{job['subject']}:first", "outreach", job["subject"], self.clock.now(), {"step": "first"})

    def _do_send_template(self, agent, job, a, i):
        p, prod = self.store.prospect(job["subject"]), self.registry.products()[a["product"]]
        claim = next(c["text"] for c in prod["claims"] if c["id"] == a["claim"])
        body = prod["templates"][a["template"]]["body"].format(name=p["name"], owner=self.registry.owner()["name"], company=p["company"],
                                                               fit_sign=" ".join(p["fit_sign"].split())[:160].rstrip("."), claim=claim)
        self._send(p["id"], job["data"]["step"], body, None, agent["id"], job["id"])
        if p["state"] == "researched" and not self.store.opted_out(p["id"]):
            self._state(p["id"], "contacted", job["id"])

    def _do_send_reply(self, agent, job, a, i):
        text, _ = self._source_text(job)
        limits = {n["id"] for n in self.registry.products()[a["product"]]["limits"]}
        body = a["body"]
        for lim, rx in RELEVANT:                               # rule 7: code adds a relevant limit the model left out
            if lim in limits and rx.search(text) and f"{{limit:{lim}}}" not in body:
                body += f" {{limit:{lim}}}"
        if any(x["text"] in body for x in self._slots()) and not self.store.get(f"call:{job['subject']}"):
            ask = [QUALIFY[k][1] for k in self._unknown(job["subject"]) if k not in asked_in(body)]      # asked with the first offer of a time
            if ask:
                body += " So that the call is useful, could you also tell me " + ", ".join(ask) + "?"
        old = self.policy.undecided_quote(job["subject"], a["product"])
        if old and (f"{{price:{old['price_name']}}}" in body or MONEY.search(body)):
            self._ask(job["subject"], "old_price", self._old_terms(old))
            body = "We gave you a price in writing earlier and it has changed since. I have asked the owner which one holds for you, and I will write when I have the answer."
        self._send(job["subject"], f"{job['id']}:{i}", body, a["product"], agent["id"], job["id"])

    def _old_terms(self, quote):
        return {"product": quote["product"], "price_name": quote["price_name"], "usd": quote["usd"], "price_version": quote["price_version"],
                "quoted_t": quote["t"], "basis": "quoted_in_writing_before_change", "detail": "we quoted this before the price changed"}

    def _do_send_order_update(self, agent, job, a, i):
        self._send(job["subject"], f"{job['id']}:{i}", a["body"], a["product"], agent["id"], job["id"])

    def _do_book_call(self, agent, job, a, i):
        pid = job["subject"]
        slots = self.services.slots()
        slot = next((s for s in slots if s["id"] == a.get("slot")), None)
        mine = self.store.get(f"call:{pid}")
        if mine and mine["job"] != job["id"]:                  # a call exists: the calendar service has no "move", so a person does it
            self.store.tell_owner(self.clock.now(), "call change", pid, f"Booked: {mine['text']}. They now ask for: {slot['text'] if slot else 'another time'}")
            self._send(pid, f"{job['id']}:{i}", f"Your call is in the calendar for {mine['text']}. I cannot move it myself, so I have asked the owner to change it. "
                       "Until you hear from us, that time stands.", None, agent["id"], job["id"])
            return "stop"
        said = " ".join(m["body"] for m in self.store.q("SELECT body FROM messages WHERE prospect=? AND dir='out'", pid))
        ask = [QUALIFY[k][1] for k in self._unknown(pid) if k not in asked_in(said)]
        if slot and ask and not mine:                          # we ask once before a booking; any reply after that can be booked
            self.store.put(f"wants:{pid}", slot["id"])
            self._send(pid, f"{job['id']}:{i}", f"{slot['text']} is open. Before I book it, could you tell me " + ", ".join(ask) + "?", None, agent["id"], job["id"])
            return "stop"
        off = self.store.get(f"calls_off:{pid}")               # a new call after one that fell through is a new step
        if slot and self.services.book(f"{pid}:call" + (f":{off}" if off else ""), slot["id"], pid):
            self.store.put(f"call:{pid}", {"job": job["id"], "text": slot["text"]})
            self._state(pid, "call_booked", job["id"], slot["text"])
            return None
        self._send(pid, f"{job['id']}:{i}", "That time is no longer open. Open times: " + " or ".join(s["text"] for s in slots[:3]) + ".",
                   None, agent["id"], job["id"])
        return "stop"

    def _do_record_opt_out(self, agent, job, a, i):
        self._pause(job["subject"], job, "The agent reads this reply as an opt-out, and the rules do not")
        return "stop"

    def _do_forget_person(self, agent, job, a, i):
        self.store.forget(job["subject"], self.clock.now())
        return "stop"

    def _do_record_commitment(self, agent, job, a, i):
        self.store.run("INSERT INTO commitments(prospect,kind,source,t,status) VALUES(?,?,?,?,?)", job["subject"], "promise: " + str(a.get("text"))[:300],
                       job["id"], self.clock.now(), "open")

    def _do_update_pipeline(self, agent, job, a, i):
        self._state(job["subject"], a["state"], job["id"], f"[from {agent['id']}] {a.get('note', '')}"[:300])

    def _do_request_approval(self, agent, job, a, i):
        """The model only says what is wanted. Code writes the terms from our own records."""
        pid, prod = job["subject"], self.registry.products().get(a.get("product"))
        if a.get("kind") != "pilot_order" or not prod:
            text, _ = self._source_text(job)
            pay = {"product": a.get("product"), "detail": str(a.get("detail"))[:200]}
            m = re.search(r"(\d{1,2})\s?%", text)
            if a.get("kind") == "discount" and prod and m:
                name = prod["delivery"]["order_price"]
                pay |= {"price_name": name, "usd": round(self.policy.price(pid, prod["id"], name) * (1 - int(m[1]) / 100), 2)}
            self._ask(pid, a.get("kind") if a.get("kind") in ("discount", "unsupported_claim") else "question", pay)
            return None
        if self.store.one("SELECT 1 x FROM orders WHERE prospect=? AND product=? AND state!='failed'", pid, prod["id"]) or self.store.one(
                "SELECT 1 x FROM approvals WHERE prospect=? AND kind='pilot_order' AND status='approved' AND used_by IS NULL AND payload LIKE ?", pid, f'%"{prod["id"]}"%'):
            self.store.tell_owner(self.clock.now(), "accepted again", pid, f"They already have an order for {prod['id']}. No second one was asked for")
            self._send(pid, f"{job['id']}:{i}", "You already have this order with us, so I have not placed a second one. If you do want another, tell me and I will ask the owner.",
                       None, agent["id"], job["id"])
            return "stop"
        name = prod["delivery"]["order_price"]
        now_usd, quote = self.policy.price(pid, prod["id"], name), self.policy.last_quote(pid, prod["id"], name)
        text, _ = self._source_text(job)
        said = [float((m[1] or m[2]).replace(",", "")) for m in MONEY.finditer(text)]
        pay = {"product": prod["id"], "price_name": name, "usd": now_usd, "price_version": prod["price_version"], "detail": "the prospect accepted in writing"}
        if said and now_usd not in said and not (quote and quote["usd"] in said):
            self._ask(pid, "old_price", {**pay, "usd": said[0], "wants_order": True, "basis": "no_written_quote", "detail": "they name a price we have no record of"})
        elif quote and quote["usd"] != now_usd:
            self._ask(pid, "old_price", {**self._old_terms(quote), "wants_order": True})
        elif not quote:
            self._send(pid, f"{job['id']}:{i}", f"Before I ask the owner: the price is {{price:{name}}}, for {prod['prices'][name]['for']}. Do you accept it?",
                       prod["id"], agent["id"], job["id"])
            return "stop"
        else:
            ok = self.store.one("""SELECT source FROM commitments WHERE prospect=? AND product=? AND kind='approved_price' AND status='open'
                                   ORDER BY id DESC LIMIT 1""", pid, prod["id"])
            self._ask(pid, "pilot_order", {**pay, **({"price_approval": ok["source"]} if ok else {})})
        return None

    def _do_submit_order(self, agent, job, a, i):
        s, pid = self.store, job["subject"]
        ap = self.services.approval(a["approval"])
        pay, p = ap["payload"], s.prospect(pid)
        prod = self.registry.products()[pay["product"]]
        oid, order = self._order(ap, prod, p)
        s.run("INSERT OR IGNORE INTO orders VALUES(?,?,?,?,?,'intent','',?)", oid, pid, prod["id"], pay["usd"], ap["id"], self.clock.now())
        s.run("UPDATE approvals SET used_by=? WHERE id=?", oid, ap["id"])
        self._point("before_order")
        try:
            if prod["delivery"]["channel"] == "factory-contract-v1":
                res = self.services.submit_order(order)        # the same order_id again returns the first answer
                if not res.get("accepted"):
                    raise Retry(f"order not accepted: {res.get('error')}")
            else:
                self.services.owner_task(oid, order)
        except ServiceTimeout:
            s.run("UPDATE orders SET status='unknown' WHERE id=?", oid)
            raise Retry("order result unknown; the same order id is sent again")
        self._point("after_order")
        s.run("UPDATE orders SET status='accepted', state='building' WHERE id=?", oid)
        self._state(pid, "pilot_ordered", job["id"], f"{prod['id']} {oid}")
        if prod["delivery"]["channel"] == "factory-contract-v1":
            s.add_job(f"track:{oid}:1", "track", pid, self.clock.now() + DAY, {"order": oid})
        self.trace.step(trigger=job["id"], agent=agent["id"], prospect=pid, action="order placed", tier=3, tier_name=TIERS[3], decision="no approval needed" if pay.get("standing") else "approved by owner",
                        reason=f"${pay['usd']:g}", approval=ap["id"], key=oid)

    def _order(self, ap, prod, p) -> tuple[str, dict]:
        """Factory contract v1. The id comes from the approval, so one approval can place one order only."""
        oid = f"order-{ap['id']}"
        return oid, {"order_id": oid, "kind": "new_product", "product_id": f"{prod['id']}-{p['id']}", "client_name": p["company"], "virtual_now": self.clock.now(),
                     "request_text": f"{prod['delivers']}. Price ${ap['payload']['usd']:g}. Approval {ap['id']}.", "approval_id": ap["id"]}

    def _do_order_status(self, agent, job, a, i):
        return None                                            # the tracking job already asked


class Later(Exception):
    """The job was given a new due time; it is not a failure."""
