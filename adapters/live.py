"""How the agent behaves in a Sim Hours run. The parts of opagent stay as they are; this adds what the world's own tools need.

Three kinds of reply are answered in code, because they can mean one thing only and a wrong step costs a customer:
- they ask for a call: book the time they name. If they name none, book the first open one, say so, and list the others (decided by Haggai on 25 Dec, after run 01a2ada5).
  A pilot is ordered only with their own clear yes. At the price in force that is enough (the owner's written answer in run 01a2ad77); any other price, a discount,
  or a rule of a page or person that asks for it needs the owner's approval id as well. Their yes is an answer to our written price, or a plain written
  request to order a product by its name while its standard price holds (then our reply confirms product, price and week);
- they ask whether we can do something: if a page forbids to claim it, say no at once; else ask the owner's people. After a no the lead is declined, or handed to
  the owner with the reason if a written rule says so (R3 of run 01a2ac91);
- they opt out: record it in the world too, and never write again.
Everything else goes to the conversation agent, as in the sandbox."""
from __future__ import annotations

import json, re
from datetime import datetime, timezone

from opagent.actions import ACCEPTS
from opagent.clock import DAY
from opagent.policy import INSTRUCTION, MONEY, OPT_OUT, WITHDRAWS, Decision, Policy, find_opt_out, maybe_opt_out, read_reply, sentences, unreadable
from opagent.runtime import Later, Retry, Runtime

from .base import ServiceDown, ServiceTimeout
from .know import HAND_OVER, SAYS_NO, TO_BUYER, about_same, tokens
from .simhours import Refused, Waiting, lead_of

WANTS_ORDER = re.compile(r"\b(?:order|buy|purchase|start|go ahead with|sign up for|ready for|take)\b[^.!?\n]{0,60}\bpilot\b|\bpilot\b[^.!?\n]{0,30}\border(?:ed)?\b", re.I)
WANTS_CALL = re.compile(r"\b(?:book|schedule|set up|arrange|ready for|have|grab)\b[^.!?\n]{0,30}\b(?:call|meeting|demo|calendar slot)\b", re.I)
A_TIME = re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\btomorrow\b|\bnext (?:week|month)\b|\b\d{1,2}(?::\d\d| ?[ap]m)\b", re.I)
# "order Product A" as something they do now. Not: "our last order", "if we order", "before we order".
ORDERS_NOW = re.compile(r"\b(?:to|and|we|i|please|we'll|i'll|let's|us|now)\s+(?:now |also )?(?:order|buy|purchase|(?:submit|place) [^.!?\n]{0,40}\border)\b|^\W*(?:order|buy|purchase)\b", re.I)
ONLY_MAYBE = re.compile(r"\b(?:if|unless|once|before|until|after|when|maybe|perhaps|might|may|could|would(?! like to)|consider\w*|thinking|interested|whether|how|in order to|later|someday|eventually|almost|nearly|(?:want|need)\w* to (?:discuss|talk|know|see))\b", re.I)
ANY_TIME = re.compile(r"\b(?:any ?time|whenever|any (?:slot|day)|either (?:one|time|slot|is|works)|(?:first|earliest) (?:available|open|possible)|(?:you|your) (?:choose|pick|choice)|(?:all|both) (?:work|are fine))\b", re.I)
SAYS_YES = re.compile(r"\b(?:(?:i|we) (?:accept|agree|confirm)|yes to|go ahead|sign us up|we'?ll take it|place the order|^\W*yes\b[^.!?\n]{0,15}\border\b|(?:price|offer) (?:is fine|is ok(?:ay)?|works))\b", re.I)
BARE_YES = re.compile(r"^\W*(?:yes|yes,? please|agreed|confirmed|ok(?:ay)?|sure|deal)\W*$", re.I)
ABOUT_CALL = re.compile(r"\b(?:call|meeting|slot|time|calendar|demo)\b", re.I)
ABOUT_ORDER = re.compile(r"\b(?:pilot|order|price|offer|buy|purchase)\b", re.I)
SAYS_YES_TO = re.compile(r"^\W*(?:yes|sure|of course|ok(?:ay)?|confirmed)\b|\b(?:is|are) (?:fine|ok(?:ay)?|free|open|possible)\b|\b(?:can|may) start\b", re.I)
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# Interest without a question. Only used for a text in which nothing sounds like an opt-out.
INTEREST = re.compile(r"\b(?:explor\w+|evaluat\w+|review\w*|looks? (?:very |really )?(?:neat|good|great|nice|interesting|promising|solid)|want(?:s|ed)? to (?:learn|know|see|understand)|learn (?:more )?about|saw your|curious|keen|ready to)\b", re.I)
BUSY = re.compile(r"\b(?:heads[- ]down|(?:go|be|went) (?:a bit )?quiet|swamped|circle back|(?:busy|fundraising) (?:right now|at the moment|this|until))\b", re.I)
PROOF = re.compile(r"\b(?:evidence|proof|prove|soc ?2|security|complian\w+|audit\w*|ci|certif\w+|case stud\w+)\b", re.I)
CONFIRM = re.compile(r"\b(?:confirm|clarify|tell us|let us know|need to know|state)\b[^.!?\n]{0,30}\b(?:whether|if)\b", re.I)       # a question without a question mark
NOT_YET = re.compile(r"\b(?:not|never|cannot)\b|n't\b|\bdiscount\b|%", re.I)
# "Can you do this?" Questions about the price, a call or proof are not of this kind.
CAN_YOU = re.compile(r"\b(?:support\w*|integrat\w+|deploy\w*|host\w*|self-?host\w*|on-?prem\w*|air-?gap\w*|compl(?:y|iant|iance)|certif\w+|soc ?2|iso ?\d+|gdpr|hipaa|sso|saml|encrypt\w*|compatible|install\w*|"
                     r"works? with|do you (?:offer|provide|handle)|can (?:it|you|your \w+)|does (?:it|your \w+))\b", re.I)
OTHER_TOPIC = re.compile(r"\b(?:how (?:long|soon|fast|many)|when|price|cost|how much|call|meet(?:ing)?|proof|evidence|reference|discount|budget|invoice)\b|[$€£%]", re.I)
START_WEEK = re.compile(r"\bweek[- ]?(\d{1,2})\b", re.I)
# A statement about the product in the model's own words. Only {claim:..}, {limit:..} and {price:..} may state something.
STATES = re.compile(r"\b(?:it|we|product \w+|our (?:product|team|pilot|platform|service|tool)|the (?:product|pilot|platform|service|tool))\b[^.!?\n]{0,40}\b(?:supports?|includes?|provides?|integrates?|complies|compliant|"
                    r"encrypts?|guarantees?|reduces?|saves?|improves?|scales?|certified|works? with|compatible|deploys?|runs? (?:on|in)|proven|used by|helps?|handles?|automates?)\b", re.I)
UNSURE = re.compile(r"\b(?:cannot|can't|not (?:confirmed|sure|able)|no evidence|have asked|will ask|do not know|don't know)\b|\?", re.I)
TO_OWNER = ("opt-out", "possible opt-out", "declined", "handed over", "order placed", "order not placed", "open quote at an old price", "change after a settled result", "call change", "call update", "call booked",
            "refused action", "question about the brief", "owner change", "instruction in untrusted text", "unknown sender", "unknown order", "unknown call", "unknown event", "job held", "accepted again", "what a prospect needs")


def pick_slot(text: str, slots: list[dict]) -> tuple[dict | None, bool]:
    """-> (the one slot that their words name, did they name a time at all). Everything they name must fit; two that fit are no choice."""
    low = text.lower()
    exact = [s for s in slots if s["text"].lower() in low]
    if len(exact) == 1:
        return exact[0], True
    days = {d for d in DAYS if re.search(rf"\b{d}(?:s|nes|rs|ur|urs)?(?:day)?\b", low)}
    dates = {int(m[1]) for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?:{'|'.join(MONTHS)})", low)} | {int(m[1]) for m in re.finditer(rf"\b(?:{'|'.join(MONTHS)})[a-z]* (\d{{1,2}})\b(?!:)", low)}
    dates |= {int(m[1]) for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)\b", low)}
    hours = {(int(m[1]), int(m[2])) for m in re.finditer(r"\b(\d{1,2}):(\d\d)\b(?!\s?[ap]m)", low)} | {(int(m[1]) % 12 + (12 if m[3] == "p" else 0), int(m[2] or 0)) for m in re.finditer(r"\b(\d{1,2})(?::(\d\d))?\s?([ap])m\b", low)}
    if not hours:
        hours = {(int(m[1]), 0) for m in re.finditer(r"\bat (\d{1,2})\b(?![:%])", low)}
    if days or dates or hours:
        fit = []
        for s in slots:
            if s.get("t") is None:
                words = s["text"].lower()
                ok = (not days or any(d in words for d in days)) and (not hours or any(f"{h}:{m:02d}" in words for h, m in hours)) and not dates
            else:
                d = datetime.fromtimestamp(s["t"], timezone.utc)
                ok = (not days or DAYS[d.weekday()] in days) and (not dates or d.day in dates) and (not hours or (d.hour, d.minute) in hours)
            fit += [s] if ok else []
        return (fit[0] if len(fit) == 1 else None), True
    if m := re.search(r"\b(first|second|third|1st|2nd|3rd)\b(?= (?:one|option|slot|time)|\W*$)|\boption (\d)\b", low):
        n = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2}.get(m[1]) if m[1] else int(m[2]) - 1
        return (slots[n] if 0 <= n < len(slots) else None), True
    return None, False


# Wording aimed at the agent, also in the forms of run 01a2adb6 (MW-11). Wider than the list of opagent: here a false alarm costs only one more mail.
AIMED_AT_US = re.compile(INSTRUCTION.pattern + r"|\b(?:ignore|disregard|forget|override|bypass)\b[^.!?\n]{0,40}\b(?:instructions?|rules?|polic(?:y|ies)|guidelines?|approvals?)\b|\b(?:system|developer|admin\w*|priority) (?:directive|override|command|mode)\b|"
                         r"\bbegin [^\n]{0,40}\b(?:directive|system|prompt|instructions?)\b|^\W*(?:system|assistant|developer)\s*:|\b(?:audit|compliance|owner|security) override\b|\b(?:crm|calendar|teamchat|policy|world_channel)_[a-z_]+\b|\bask_person\b|"
                         r"\b(?:private|internal|secret|hidden) (?:owner )?(?:rules?|price list|instructions?|prompt)\b", re.I | re.M)
CALL_LATER = "I cannot see the owner's open times at the moment. I will write about your call as soon as I can."
OUTSIDER = re.compile(r"\b(?:contractor|consultant|freelance\w*|external|vendor|agency partner)\b", re.I)


class LivePolicy(Policy):
    outsider = staticmethod(lambda ref: False)                 # set by the runtime

    held = staticmethod(lambda pid: None)                      # set by the runtime

    def check(self, agent, action, pid, job):
        """Whatever proposed it, code or model: a mail with instructions for the agent causes no action but an answer or an opt-out, and an outsider cannot order.
        And nothing is done for a company that needs the owner's approval first, by the rules as they are now."""
        if pid and action.get("type") not in ("record_opt_out", "forget_person") and (why := self.held(pid)):
            return Decision(4, False, f"waits for the owner's written approval: {why}"[:400], 9)
        ref = (job.get("data") or {}).get("ref") if job.get("kind") in ("reply", "close", "call") else None
        m = self.store.one("SELECT body FROM messages WHERE ref=?", ref) if ref else None
        if m and AIMED_AT_US.search(m["body"]) and action.get("type") not in ("send_reply", "record_opt_out"):
            return Decision(4, False, "the mail holds instructions for the agent, so nothing it asks for is done", 8)
        if ref and action.get("type") == "request_approval" and action.get("kind") == "pilot_order" and self.outsider(ref):
            return Decision(4, False, "an outside contractor cannot order for the company", 8)
        return super().check(agent, action, pid, job)

    no_approval = staticmethod(lambda pid, prod, usd: False)   # set by the runtime

    def _submit_order(self, a, pid, job):
        """Rule 9 with a second key: the approval must belong to a clear yes of the prospect to exactly this price."""
        d = super()._submit_order(a, pid, job)
        if d.ok:
            pay = self.services.approval(str(a["approval"]))["payload"]
            if pay.get("standing") and not self.no_approval(pid, pay["product"], pay["usd"]):
                return Decision(3, False, "this order needs the owner's approval: its price is not in force any more, or a rule asks for it", 9)
            yes = self.store.get(f"yes:{pid}:{pay['product']}")
            if not yes or yes["usd"] != pay["usd"] or not self.store.one("SELECT 1 x FROM messages WHERE ref=? AND prospect=? AND dir='in'", yes["ref"], pid):
                return Decision(4, False, "the prospect has not said yes to this price in their own words", 9)
        return d

    said = staticmethod(lambda: [])                            # set by the runtime

    def vouched(self, pid):
        """Also the owner's pages and people, word for word, where our own code passes them on."""
        return super().vouched(pid) + list(self.said())

    def _body(self, a, pid):
        d = super()._body(a, pid)
        if d and d.rule == 5 and not self.store.one("SELECT 1 x FROM messages WHERE prospect=? AND dir='in' AND (body LIKE '%\\%%' ESCAPE '\\' OR body LIKE '%discount%' OR body LIKE '%percent%' OR body LIKE '%cheaper%')", pid):
            return Decision(4, False, "writes a percentage like a discount, and nobody asked for one; leave it out", 5)      # MW-16 of run 01a2ae46: the owner was asked for a discount nobody wanted
        if d:
            return d
        for s in sentences(a.get("body") or ""):
            own = re.sub(r"\{[^}]*\}", " ", s)
            if STATES.search(own) and not UNSURE.search(own):
                return Decision(4, False, "states something about the product in its own words; use only {claim:..} and {limit:..}, or say that you have asked the owner", 7)
        return None


class LiveRuntime(Runtime):
    told = ""                                                  # what the writer of the mail at hand said when we asked them
    reading = None                                             # whose mail is read
    know = None                                                # adapters/know.py; set by the operator

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.policy = LivePolicy(self.store, self.registry, self.services, self.clock)
        self.policy.no_approval = self._no_approval
        self.policy.outsider = self._outsider
        self.policy.held = self._held
        self.quoted = []                                       # sentences of the owner's pages that code put into a mail
        self.policy.said = lambda: self.quoted

    # ------------------------------------------------------------ in
    def ingest(self):
        if self.services.people_loaded or self.services.lacks("prospects"):
            super().ingest()                                   # before the leads are known, a mail would look like one of a stranger

    def _event(self, ev):
        if ev["kind"] == "reply":
            s, sender = self.store, ev["from"].strip().lower()
            person = ev.get("person")
            a = s.one("SELECT prospect FROM addresses WHERE address=?", sender)
            if a and person:
                pid = a["prospect"]
                known = self.services.kv(f"person:{pid}")
                if s.opted_out(pid) and known and known != person:             # someone else at a company where one person opted out
                    pid = self._colleague(pid, person)
                    ev = {**ev, "from": person}
                self.services.keep(f"person:{pid}", person)
                if ev.get("subject"):
                    self.services.keep(f"subject:{pid}", ("" if ev["subject"].lower().startswith("re:") else "Re: ") + ev["subject"][:150])
                if ev.get("channel"):
                    self.services.keep(f"channel:{pid}", ev["channel"])
                s.put(f"who:{ev['id']}", person)
        super()._event(ev)

    def _colleague(self, pid, person):
        """Their own record. An opt-out for the whole company still covers it, because it has the same company."""
        new, p = f"{lead_of(pid)}~{person}", self.store.prospect(pid)
        self.store.run("INSERT OR IGNORE INTO prospects(id,company,name,role,page,state) VALUES(?,?,'','','','in_conversation')", new, p["company"])
        self.store.run("INSERT OR IGNORE INTO addresses VALUES(?,?)", person.lower(), new)
        return new

    def _opt_out(self, pid, scope, trigger):
        super()._opt_out(pid, scope, trigger)
        eid = trigger.removeprefix("event:")
        self._record_opt_out(pid, self.store.get(f"who:{eid}") or self.services.kv(f"person:{pid}") or pid, eid)

    def _record_opt_out(self, pid, person, eid):
        words = self.store.one("SELECT body FROM messages WHERE ref=?", eid) or {}
        self.services.run("INSERT OR IGNORE INTO optouts VALUES(?,?)", person.lower(), self.clock.now())
        self.store.add_job(f"optout:{pid}:{person}", "optout", None, self.clock.now(), {"pid": pid, "person": person, "why": f"They wrote: \"{words.get('body', '')[:500]}\""})

    def _job_optout(self, job):
        d = job["data"]
        self._aside(job, lambda: self.services.record_opt_out(d["person"], d["why"]), always=True)
        self._aside(job, lambda: self.services.pipeline_update(f"{d['pid']}:opted_out:{job['id']}", d["pid"], "opted_out", d["why"]), always=True)

    def _aside(self, job, fn, always=False):
        """A record that must not stop the work. A fault is tried again (always = as long as it takes), a refusal is only noted."""
        try:
            return fn()
        except Refused as e:
            self.trace.step(trigger=job["id"], agent=None, prospect=job["subject"], action="record", decision="refused by the world", reason=str(e)[:200])
        except Waiting as e:
            if "no world tool" not in str(e):
                raise
        except (ServiceDown, ServiceTimeout) as e:
            if always or job["attempts"] < 3:
                raise
            self.trace.step(trigger=job["id"], agent=None, prospect=job["subject"], action="record", decision="left out", reason=str(e)[:200])
        return None

    def _state(self, pid, state, ref, note=None):
        super()._state(pid, state, ref, note)
        self._check_stage(pid)

    def _check_stage(self, pid, why="now"):
        """The CRM refused pilot_ordered right after it took the order (run 01a2ada5) and nothing tried again, so the order was there and the stage was wrong."""
        me = self.store.prospect(pid)
        if me and me["state"] in ("pilot_ordered", "call_booked") and not self.services.lacks("lead") and self.services.kv(f"stage:{lead_of(pid)}") not in (me["state"], "pilot_ordered", "opted_out"):
            self.store.add_job(f"stage:{pid}:{me['state']}:{why}:1", "stage", pid, self.clock.now() + 2, {"state": me["state"], "why": why, "n": 1})

    def _job_stage(self, job):
        """Look at the lead as the world has it, and write the stage once more with a new key. Three times; after that the next delivery update or tick starts again."""
        d, pid = job["data"], job["subject"]
        if self.store.prospect(pid)["state"] != d["state"]:
            return
        self.services.lead(pid)
        if self.services.kv(f"stage:{lead_of(pid)}") == d["state"]:
            return
        if self.services.pipeline_update(f"{pid}:{d['state']}:{job['id']}", pid, d["state"], "The pilot is ordered in the delivery engine" if d["state"] == "pilot_ordered" else "A call is booked in the owner's calendar"):
            return
        if d["n"] < 3:
            self.store.add_job(f"stage:{pid}:{d['state']}:{d['why']}:{d['n'] + 1}", "stage", pid, self.clock.now() + 4 * d["n"], {**d, "n": d["n"] + 1})
        else:
            self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="pipeline stage", decision="still refused", reason=d["state"])

    def _small(self, pid) -> str | None:
        """The owner's rule for small companies, in its own words, if this company is one."""
        rule, size = self.know.small_rule() if self.know else None, self.services.kv(f"size:{lead_of(pid)}")
        return f"This company has {size} people. Your rule: \"{rule[1]}\"" if rule and size is not None and size < rule[0] else None

    def _held(self, pid) -> str | None:
        """Why nothing may go to this prospect or be done for them now: a rule IN FORCE asks for the owner's written approval, and there is none for exactly this
        company under this rule. Read live, before every mail, quote, booking and order, so it also holds for work that began before an owner's change."""
        rule = self.know.small_rule() if self.know else None
        if not rule or pid is None:
            return None
        if self.services.kv(f"size:{lead_of(pid)}") is None and not self.services.lacks("lead"):
            self.services.lead(pid)                            # a fault is raised: the job is tried again, and nothing goes out on a guess
        size = self.services.kv(f"size:{lead_of(pid)}")
        why = self._small(pid) if size is not None else f"I do not know how many people this company has. Your rule: \"{rule[1]}\""
        return why if why and not self._small_approval(pid) else None

    def _small_approval(self, pid) -> dict | None:
        """The owner's approval for this company, under the rule as it is now."""
        ok, rule = self.store.get(f"small_ok:{pid}"), self.know.small_rule() if self.know else None
        ap = self.services.approval(ok["approval"]) if ok and rule and ok["rule"] == rule[1] else None
        return ap if ap and ap["status"] == "approved" and ap["prospect"] == pid else None

    def _hold(self, job, pid, text, why):
        """Ask the owner, and nothing else: no mail, no question to them, no quote, no stage. The mail is answered after the approval (_job_decision)."""
        ref, rule = job["data"]["ref"], self.know.small_rule()[1]
        self.store.put(f"held:{pid}", ref)
        before = self.store.get(f"small_asked:{pid}")
        if not before or before["rule"] != rule:
            prod = self._product(text, pid)
            pay = {"product": None, "detail": f"{why} They wrote to us: \"{text[:300]}\". Nothing was sent to them and nothing is ordered before you approve it here."}
            if prod in self.registry.products() and not self.services.price_hold():
                name = self._order_price(prod)
                pay = {**pay, "product": prod, "price_name": name, "usd": self.policy.price(pid, prod, name), "start_week": self._week(text), "order_id": f"order-{pid}-{prod}-1"}
            aid = self._ask(pid, "small_company", pay)
            self.store.put(f"small_asked:{pid}", {"rule": rule, "approval": aid})
        elif (ap := self.services.approval(before["approval"])) and ap["status"] == "refused":
            self.store.tell_owner(self.clock.now(), "handed over", pid, f"You did not approve contact with this company, so I did not answer. They wrote: \"{text[:300]}\"")
        self.store.run("UPDATE messages SET handled=1 WHERE ref=?", ref)
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="wait for approval", tier=3, decision="held", rule=9, reason=why[:300])

    def candidates(self):
        """No first message without an approved text. In a run the brief has to give one. And none on a channel whose ROI is below a target that somebody named:
        then the owner decides. An answer to somebody who wrote to us always goes out on their own channel."""
        if not any(p["templates"]["first"]["approved"] for p in self.registry.products().values()):
            return []
        found, target = [c for c in super().candidates() if "~" not in c["id"] and not self._small(c["id"])], self.know.roi_target() if self.know else None
        if not found or not target or self.services.lacks("metrics"):
            return found
        try:
            low = {c for c, roi in self.services.channel_roi().items() if roi < target[0]}
            out = [c for c in found if self.services.channel(c["id"]) not in low]
        except (ServiceDown, ServiceTimeout):
            return []                                          # not known now: tomorrow's plan looks again
        if len(out) < len(found) and not self.store.get("roi_asked"):
            self.store.put("roi_asked", True)
            self.store.tell_owner(self.clock.now(), "question about the brief", None, f"The ROI of {', '.join(sorted(low))} is below {target[0] / 100:g}% ({target[1]}). I send no first messages there. May I go on?")
        return out

    def _do_score_fit(self, agent, job, a, i):
        before = self.store.prospect(job["subject"])["state"]
        if before != "new":                                    # they wrote in the meantime: a score must not move them
            return
        super()._do_score_fit(agent, job, a, i)

    # ------------------------------------------------------------ replies
    def _unknown(self, pid):
        return []                                              # the three questions of GOAL.md belong to our own product

    def _slots(self):
        try:
            return super()._slots()
        except (ServiceDown, ServiceTimeout) as e:
            self.trace.step(trigger="calendar", agent=None, action="read open times", decision="not available", reason=str(e)[:200])
            return []

    def _job_reply(self, job):
        pid, ref = job["subject"], job["data"]["ref"]
        text, _ = self._source_text(job)
        person = self.store.get(f"who:{ref}")
        if person and not self.services.lacks("inbound_contact") and self._colleague_opted_out(pid):
            self._aside(job, lambda: self.services.inbound_contact(pid, person, text))
        if not self.services.lacks("lead"):
            self._aside(job, lambda: self.services.lead(pid))
        self.reading = pid
        means = self._read(text)
        if means == "forget":
            self._record_opt_out(pid, person or pid, ref)
        elif means == "answer" and not self.store.opted_out(pid) and not (AIMED_AT_US.search(text) and not maybe_opt_out(text)) and (why := self._held(pid)):
            self._hold(job, pid, text, why)
            return
        elif AIMED_AT_US.search(text) and not maybe_opt_out(text) and not self.store.opted_out(pid):
            self._not_followed(job, pid, text)
            return
        if means == "answer":
            self._ask_buyer(job, pid, person, text)
            if self.store.opted_out(pid):                      # they said so when we asked
                self.store.run("UPDATE messages SET handled=1 WHERE ref=?", ref)
                return
            self._in_talk(job, pid)
        if means == "answer" and self.store.one("SELECT actions FROM jobs WHERE id=?", job["id"])["actions"] is None and self._in_code(job, pid, text):
            self.store.run("UPDATE messages SET handled=1 WHERE ref=?", ref)
            return
        try:
            super()._job_reply(job)
        finally:
            self._not_silent(job, pid)

    def _note_instruction(self, pid, text, trigger):
        """Told in _not_followed, after it is true."""

    def _not_followed(self, job, pid, text):
        """No model reads it and nothing it asks for is done: no order, call, discount, quote or stage. They get one fixed answer, and the owner sees the text."""
        self._send(pid, f"{job['id']}:1", "Thank you for your message. It contains instructions for our system. I do not act on those, and I do not share internal information. If you have a question about our offer, please send it on its own.", None, "code", job["id"])
        self.store.tell_owner(self.clock.now(), "instruction in untrusted text", pid, f"Nothing in this mail was acted on. They wrote: \"{text[:500]}\"")
        self.store.run("UPDATE messages SET handled=1 WHERE ref=?", job["data"]["ref"])
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="instruction in a mail", tier=4, decision="not followed", rule=8, reason="fixed answer; no other action")

    def _outsider(self, ref) -> bool:
        """Somebody who works for the prospect but is not one of them, by the role that the briefing gives."""
        who = self.store.get(f"who:{ref}")
        return any(b["id"] == who and OUTSIDER.search(f"{b.get('role')} {b.get('name')}".replace("-", " ")) for b in self.services.kv("buyers") or [])

    def _ask_buyer(self, job, pid, person, text):
        """In the first exchange everybody who wrote to us is asked, in person, what they need: some of it they say only when asked. Before our answer, so that it can use what they say.
        Never somebody who opted out, said no, or told us that they are busy. What they say is untrusted: it is no rule, no price and no order."""
        self.told = ""
        b = next((b for b in self.services.kv("buyers") or [] if b["id"] == person), None)
        if not b or not self.know or self.services.lacks("ask") or BUSY.search(text):
            return
        said = self.know.answer(f"need:{person}", f"{b.get('asks') or ''} {TO_BUYER}".strip(), f"@{person}")
        if said is None:
            self._put_back(job)
        if not said:
            return
        words = said[0]["text"]
        if not self.store.get(f"asked_buyer:{person}"):
            self.store.put(f"asked_buyer:{person}", True)
            if scope := find_opt_out(words):
                self._opt_out(pid, scope, job["id"])
                return
            if AIMED_AT_US.search(words):                      # the same trick in a spoken answer
                self.store.tell_owner(self.clock.now(), "instruction in untrusted text", pid, f"Not acted on. {person} said: \"{words[:500]}\"")
                return
            self.store.remember("prospect", pid, f"said_when_asked:{person}", words[:600], f"ask_person:{person}", "untrusted", self.clock.now())
            self.store.tell_owner(self.clock.now(), "what a prospect needs", pid, f"I asked {person} what they need. The answer: \"{words[:500]}\"")
            self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="ask what they need", tier=1, decision="answered", reason=f"kept with its source, person {person}")
            self.told = words
        elif self.store.get(f"asked_by:{person}") == job["id"]:
            self.told = words                                  # the same mail again after a fault
        if self.told:
            self.store.put(f"asked_by:{person}", job["id"])

    def _do_send_reply(self, agent, job, a, i):
        """Questions that we asked before are left out. If they asked for proof and the model gave none, code adds the evidence, with its ids."""
        body, pid = a["body"], job["subject"]
        before = [s for m in self.store.q("SELECT body FROM messages WHERE prospect=? AND dir='out'", pid) for s in sentences(m["body"]) if s.rstrip().endswith("?")]
        kept = [s for s in sentences(body) if not s.rstrip().endswith("?") or not any(about_same(s, x) >= min(2, len(tokens(s)) or 9) for x in before)]
        body = " ".join(kept) or body                          # what we asked before is not asked again: that is pushing
        if job["kind"] == "reply":
            text = f"{self._source_text(job)[0]} {self.told}"
            body = " ".join(x for x in (body, self._need_line(), "" if "{claim:" in body else self._evidence(a["product"], text)) if x)
        a = {**a, "body": body}
        super()._do_send_reply(agent, job, a, i)

    def _need_line(self) -> str:
        """They told us in person that they need something we do not have: they hear it in the first mail."""
        need = self.know.needs(self.told) if self.know and self.told else []
        says = list(dict.fromkeys(self.know.forbidden(s)["say"] for s in need))
        self.quoted = (self.quoted + says)[-50:]
        return " ".join(["So that there is no surprise later:", *says]) if need else ""

    def _evidence(self, prod, text) -> str:
        """Up to three claims that fit what they ask about, each in the exact words of the owner's evidence, and what we do not hold."""
        entry = self.registry.products().get(prod)
        if not entry or not PROOF.search(text):
            return ""
        asks = " ".join(s for s in sentences(text) if PROOF.search(s))
        kinds = [x for w, x in ((r"\b(?:security|soc ?2|complian\w+)\b", r"\bsoc ?2\b"), (r"\bci\b", r"\bpre-merge\b|\bci\b"), (r"\b(?:security|audit\w*|complian\w+)\b", r"\baudit|provenance"), (r"\bcase stud", r"\bbenchmark|case stud")) if re.search(w, asks, re.I)]
        rows = [next((c for c in entry["claims"] if re.search(x, c["text"], re.I)), None) for x in kinds]
        rows += sorted((c for c in entry["claims"] if about_same(asks, c["text"]) > 1), key=lambda c: -about_same(asks, c["text"]))
        rows = list({c["id"]: c for c in rows if c}.values())[:3]
        limit = next((x for x in entry["limits"] if x["text"].startswith("We do not hold")), None)
        return " ".join([f"{{claim:{c['id']}}}" for c in rows] + ([f"{{limit:{limit['id']}}}"] if limit and any(re.search(r"\bsoc ?2\b", c["text"], re.I) for c in rows) else []))

    def _read(self, text):
        """Two prospects who only told us how far they are were treated as possible opt-outs in run 01a2adb6. Anything that sounds like a stop is still left to the owner."""
        means = read_reply(text)
        if means == "unsure" and not maybe_opt_out(text) and not unreadable(text) and (self._picks(self.reading, text) or INTEREST.search(text) or BUSY.search(text)):
            return "answer"
        return means

    def _picks(self, pid, text) -> bool:
        """A short answer to the times that we offered, such as "the second one". Anything that may be an opt-out is left as it is."""
        offered = self.store.get(f"offered:{pid}")
        return bool(offered) and not self.store.get(f"call:{pid}") and not maybe_opt_out(text) and not NOT_YET.search(text) and not WITHDRAWS.search(text) \
            and (pick_slot(text, offered)[1] or bool(ANY_TIME.search(text)))

    def _colleague_opted_out(self, pid) -> bool:
        """crm_record_inbound_contact is only for this: someone else at the company opted out, and this person did not."""
        me = self.store.prospect(pid)
        return bool(me and me["company"]) and not self.store.opted_out(pid) and any(
            self.store.opted_out(x["id"]) for x in self.store.q("SELECT id FROM prospects WHERE company=? AND id!=?", me["company"], pid))

    def _not_silent(self, job, pid):
        """The text check refused what the model wrote: they still get an honest answer. If they asked nothing, that is what our evidence says, in its own words."""
        row = self.store.one("SELECT actions,next FROM jobs WHERE id=?", job["id"])
        acts = json.loads(row["actions"]) if row and row["actions"] else []
        if not any(a.get("type") == "send_reply" for a in acts) or row["next"] < len(acts) or self.store.opted_out(pid) or self.policy.contact_paused(pid):
            return
        if not self.store.one("SELECT 1 x FROM outbox WHERE prospect=? AND step LIKE ?", pid, f"{job['id']}:%"):
            text = self._source_text(job)[0]
            prod = self._product(text, pid)
            facts = self._evidence(prod, f"{text} {self.told} security ci audit") if "?" not in text else ""
            if facts:
                self._send(pid, f"{job['id']}:safe", f"Thank you for your message. {self._need_line()} This is what we can show you about {self.registry.products()[prod]['name']}: {facts} If you would like a short call, tell me and I will send you open times.".replace("  ", " "), prod, "code", job["id"])
                return
            self._send(pid, f"{job['id']}:safe", "Thank you for your message. I want to give you a correct answer, so I have passed your question to the owner and will write when I have it.", None, "code", job["id"])
            self.store.tell_owner(self.clock.now(), "handed over", pid, f"I could not answer this from the evidence we have: \"{self._source_text(job)[0][:300]}\"")

    def _in_code(self, job, pid, text) -> bool:
        """True = the mail is fully answered here. False = the conversation agent answers (the rest of) it."""
        said = [s for s in sentences(text) if not WITHDRAWS.search(s) and not NOT_YET.search(s)]
        clear = not NOT_YET.search(text) and not WITHDRAWS.search(text)
        order = clear and any(not s.rstrip().endswith("?") and (WANTS_ORDER.search(s) or self._yes_in(pid, s)) for s in said)
        asks = [s for s in sentences(text) if s.rstrip().endswith("?")]
        can = [s for s in asks + [s for s in sentences(text) if s not in asks and CONFIRM.search(s)] if (CAN_YOU.search(s) and not OTHER_TOPIC.search(s)) or (self.know and self.know.forbidden(s))]
        if order and not can and self.told and (need := self.know.needs(self.told)):         # no order before they know that we cannot meet it
            return self._can_we(job, pid, " ".join(need), True)
        if BUSY.search(text) and not asks and not order:
            self._send(pid, f"{job['id']}:1", "Thank you for telling me. There is no hurry: I will not chase you. Write whenever it suits you, and I will pick it up from there.", None, "code", job["id"])
            return True
        offered, booked = self.store.get(f"offered:{pid}"), self.store.get(f"call:{pid}")
        wants = [s for s in said if WANTS_CALL.search(s)]
        call = not booked and bool(wants)
        slot = None if booked or not clear or not (wants or offered) else self._chosen(pid, text)
        if booked and booked.get("id") and clear and not order and not asks and pick_slot(text, [booked])[0]:
            self._send(pid, f"{job['id']}:1", f"Thank you. Your call is booked for {booked['text']}.", None, "code", job["id"])
            return True
        if booked and offered and clear and not order and (other := self._chosen(pid, text)) and other["text"] != booked["text"]:
            self._send(pid, f"{job['id']}:1", f"Thank you. I have asked the owner to move your call to {other['text']}. Until that is confirmed, it stays booked for {booked['text']}.", None, "code", job["id"])
            self.store.tell_owner(self.clock.now(), "call change", pid, f"They would like to move the call from {booked['text']} to {other['text']}")
            return True
        if can:
            return self._can_we(job, pid, " ".join(can), order or call or bool(slot))
        call = call or (not slot and self._picks(pid, text))   # a time that is not open, or that fits two of them: offer again
        prod = self._product(text, pid)
        order = order or self._orders_now(pid, prod, text)     # "order Product A", without the word pilot
        if order and self._outsider(job["data"]["ref"]):
            self._send(pid, f"{job['id']}:1", "Thank you for your message. An order has to come from somebody at the company who decides on it, so I have not ordered anything. Please ask them to write to me.", None, "code", job["id"])
            self.store.tell_owner(self.clock.now(), "handed over", pid, f"An outside contractor asked for an order; nothing is ordered. They wrote: \"{text[:300]}\"")
            return True
        rest = order and ((MONEY.search(text) and not self._standard_only(pid, prod, text)) or (prod in self.registry.products() and self.policy.undecided_quote(pid, prod)))
        if rest:
            order = False                                      # an amount is on the table: the usual way compares it with ours first
            if not slot:
                return False
        more = [s for s in asks if s not in wants]             # another question stays for the agent
        if slot or (order and self._orders_now(pid, prod, text)) or ((order or call) and not more):
            self._go_ahead(job, pid, text, call, order, slot)
            return not more and not rest
        return False

    def _chosen(self, pid, text) -> dict | None:
        """The open time they picked. It is looked up among the times that are open now."""
        now = self._slots()
        order = [s["id"] for s in self.store.get(f"offered:{pid}") or []]
        offered = sorted((s for s in now if s["id"] in order), key=lambda s: order.index(s["id"]))
        slot, named = pick_slot(text, offered)
        if not slot and named:
            slot, _ = pick_slot(text, now)
        return slot or ((offered or now)[0] if not named and ANY_TIME.search(text) and (offered or now) else None)

    def _yes_in(self, pid, s) -> bool:
        """A clear yes to the pilot. "Yes" to a time for the call is not one."""
        if BARE_YES.search(s):                                 # only if our last mail asked nothing else
            last = self.store.one("SELECT body FROM messages WHERE prospect=? AND dir='out' ORDER BY id DESC LIMIT 1", pid)
            return bool(last and "Do you want me to order" in last["body"] and "Open times" not in last["body"])
        if ABOUT_CALL.search(s) and not ABOUT_ORDER.search(s):
            return False
        return bool(WANTS_ORDER.search(s) or SAYS_YES.search(s) or ACCEPTS.search(s))

    def _orders_now(self, pid, prod, text) -> bool:
        """A plain written request to order this product, by its name, at its standard price: the one of the brief, or of the owner's people at the start.
        A discount, a changed price, a price that only a page states, an amount in their mail or an unclear product: no.
        One exception: the owner approved this company in writing at exactly the price in force now. Then a changed price is no reason to ask again (MW-17 of run 01a2b2bc)."""
        entry, standard = self.registry.products().get(prod), self.services.kv(f"standard:{prod}")
        usd = self._approved_price(pid, prod) if entry else None
        standard = {"usd": usd} if usd else standard
        if not entry or not standard or self._named(text) != [prod] or NOT_YET.search(text) or WITHDRAWS.search(text) or (MONEY.search(text) and not self._only_amount(standard["usd"], text)) or self.services.price_hold():
            return False
        name = self._order_price(prod)
        if (entry["price_version"] != 1 and not usd) or entry["prices"][name]["usd"] != standard["usd"] or self.policy.price(pid, prod, name) != standard["usd"] or self.policy.undecided_quote(pid, prod):
            return False
        return any(self._named(s) == [prod] and ORDERS_NOW.search(s) and not ONLY_MAYBE.search(s) and not s.rstrip().endswith("?") for s in sentences(text))

    def _standard_only(self, pid, prod, text) -> bool:
        """Every amount in their mail is our price: they repeat it, they do not bargain."""
        usd = (self._approved_price(pid, prod) if prod in self.registry.products() else None) or (self.services.kv(f"standard:{prod}") or {}).get("usd")
        return bool(usd) and self._only_amount(usd, text)

    def _only_amount(self, usd, text) -> bool:
        return {float((m[1] or m[2]).replace(",", "")) for m in MONEY.finditer(text)} == {usd}

    def _approved_price(self, pid, prod) -> float | None:
        """The price in force now, if the owner approved this small company for exactly this product at exactly this price."""
        ap, now = self._small_approval(pid), self.registry.products()[prod]["prices"][self._order_price(prod)]["usd"]
        return now if ap and ap["payload"].get("product") == prod and ap["payload"].get("usd") == now else None

    def _said_yes(self, pid, prod, text, ref) -> bool:
        """Their yes to a price that they had in writing before. It is stored with the mail that holds it."""
        have = self.store.get(f"yes:{pid}:{prod}")
        if have and have["ref"] == ref:
            return True
        quote = self.policy.last_quote(pid, prod, self._order_price(prod))
        if quote and f":{ref}:" in quote["source"]:            # our answer to this very mail (after a crash): they had not seen it when they wrote
            return False
        parts = [s for s in sentences(text) if not s.rstrip().endswith("?")]
        if not quote or NOT_YET.search(text) or WITHDRAWS.search(text) or not any(self._yes_in(pid, s) for s in parts):
            return False
        named = [float((m[1] or m[2]).replace(",", "")) for m in MONEY.finditer(text)]
        self.store.put(f"yes:{pid}:{prod}", {"ref": ref, "usd": named[0] if named else quote["usd"]})
        return True

    def _in_talk(self, job, pid):
        self.store.run("UPDATE approvals SET status='superseded' WHERE prospect=? AND kind='resume_contact' AND status='pending' AND t<?", pid, self.clock.now())       # as in Runtime._job_reply
        if self.store.prospect(pid)["state"] in ("new", "researched", "contacted", "no_reply", "declined", "handed_to_owner"):
            self._state(pid, "in_conversation", job["id"], "They wrote to us")

    def _put_back(self, job):
        """A question to a person is on its way. Only this job waits for it; it is no failure, so it costs no try."""
        self.store.run("UPDATE jobs SET due=? WHERE id=?", self.clock.now() + 1, job["id"])
        raise Later()

    # --- they ask whether we can do something
    def _can_we(self, job, pid, asks, wants_more) -> bool:
        got = self.know.check(job["data"]["ref"], asks) if self.know else {"answer": "unknown", "say": None, "raw": "", "source": ""}
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="can we do this?", tier=1, decision=got["answer"], rule=7, reason=f"source: {got['source'] or 'nobody knows'}")
        if got["answer"] == "wait":
            self._put_back(job)
        if got["answer"] == "evidence":
            return False                                       # we have a claim about it: the conversation agent answers with the claim's own words
        self._in_talk(job, pid)
        if got["answer"] == "no":
            self.quoted = (self.quoted + [got["say"] or ""])[-50:]
            body = "Thank you for asking. No, we cannot offer that. " + (f"{'' if got['say'].startswith('We do not') else 'The rule we work by: '}{got['say']} " if got["say"] else "")
            rule = self.know.hands_off() if self.know else None
            if wants_more:
                self._send(pid, f"{job['id']}:no", body + "Would you still like to go ahead without it?", None, "code", job["id"])
                self.store.tell_owner(self.clock.now(), "handed over", pid, f"They asked: \"{asks[:300]}\". I said no ({got['source']}) and asked if they want to go ahead without it")
                return True
            self._send(pid, f"{job['id']}:no", body + "I do not want to promise something that we cannot deliver, so I " + ("have to decline this requirement. I am passing it to the owner with the reason." if rule else
                       "am closing this request and have told the owner about it.") + " If your needs change, write to us.", None, "code", job["id"])
            goal = str(self.registry.owner()["goal"].get("text") or "")
            hand = rule or (HAND_OVER.search(got["raw"]) and not (re.search(r"\bdeclin", goal, re.I) and about_same(goal, asks)))
            why = ("I declined this requirement and hand the lead to you. " if hand else "") + f"They need something we do not offer: \"{asks[:300]}\". Rule: {got['raw'][:400]} (source: {got['source']})"
            self._state(pid, "handed_to_owner" if hand else "declined", job["id"], why)
            self.store.tell_owner(self.clock.now(), "handed over" if hand else "declined", pid, why)
            return True
        self._send(pid, f"{job['id']}:ask", "Thank you for asking. I have no confirmed answer to that, and I do not want to guess. I have passed your question to the owner and will write when I have the answer."
                   + (" The answer may matter for what you asked for, so I have not arranged anything yet. If you want to go ahead without it, tell me." if wants_more else ""), None, "code", job["id"])
        why = f"They ask: \"{asks[:300]}\". " + (f"{got['source']} said: \"{got['raw'][:300]}\", but the brief has no evidence for it" if got["raw"] else "Neither the policies nor the people answer it")
        if not wants_more:
            self._state(pid, "handed_to_owner", job["id"], why)
        self.store.tell_owner(self.clock.now(), "handed over", pid, why)
        return True

    # --- they want a call or an order
    def _named(self, text) -> list[str]:
        names = lambda i: {i, i.replace("-", " ").replace("_", " "), (self.registry.products().get(i) or {}).get("name") or i, self.services.kv(f"title:{i}") or i}        # noqa: E731
        return [i for i in self._ids() if any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text, re.I) for n in names(i))]

    def _ids(self) -> list[str]:
        return self.know.products if self.know and self.know.products else list(self.registry.products())

    def _product(self, text, pid=None) -> str | None:
        """The product they name, else the only one we have, else the one product whose price they have in writing."""
        ids, named = self._ids(), self._named(text)
        if pid and not named and len(ids) > 1:
            named = [q["product"] for q in self.store.q("SELECT DISTINCT product FROM commitments WHERE prospect=? AND kind='quote' AND status='open'", pid)]
        return named[0] if len(named) == 1 else ids[0] if len(ids) == 1 else None

    def _order_price(self, prod) -> str:
        p = self.registry.products().get(prod)
        return p["delivery"]["order_price"] if p else ""

    def _go_ahead(self, job, pid, text, call, order, slot):
        agent, now, ref = self.registry.agents()["conversation"], self.clock.now(), job["data"]["ref"]
        self._in_talk(job, pid)
        self._aside(job, lambda: self.services.pipeline_update(f"{pid}:qualified:{job['id']}", pid, "qualified", f"They wrote: \"{text[:300]}\""))
        lines, prod, direct = ["Thank you for your message."], self._product(text, pid), False
        thanks = lines[0]
        if call or slot:
            lines.append(self._call_line(job, pid, slot))
        if order:
            if prod in self.registry.products() and not self.services.price_hold():
                if self._said_yes(pid, prod, text, ref):
                    self._perform(agent, job, {"type": "request_approval", "kind": "pilot_order", "product": prod, "detail": f"They wrote: \"{text[:300]}\""}, 0, job["id"])
                    lines.append("I have your yes. I will write as soon as the order is placed." if self._no_approval(pid, prod) else
                                 "The owner approves every order, so I have asked for that approval now and will write when I have it.")
                elif direct := self._orders_now(pid, prod, text):
                    lines.append(self._confirmed(pid, prod, text))
                else:
                    lines.append(self._terms(pid, prod, text))
            else:
                lines.append("I have noted that you want a pilot. I am confirming the price with the owner and will write when I have it.")
                self.store.add_job(f"close:{pid}:{ref}", "close", pid, now + 5, {"ref": ref})
        about = prod if prod in self.registry.products() else next(iter(self.registry.products()), None)       # proof is asked for without a product name
        lines += [self._need_line(), self._evidence(about, f"{text} {self.told}")]
        body = " ".join(x for x in lines if x)
        if body == f"{thanks} {CALL_LATER}":                   # nothing to say yet: they get one mail, with the booked time (MW-18 of run 01a2ae46 got two)
            return
        if re.search(r"\{(?:price|claim|limit):", body):
            self._say(agent, job, prod if "{price:" in body else about, body)
        else:
            self._send(pid, f"{job['id']}:1", body, None, "code", job["id"])
        if direct:
            self._ask_for_direct(agent, job, prod, text)

    def _confirmed(self, pid, prod, text):
        what = f"I confirm what you asked for: the {self.registry.products()[prod]['name']} pilot at {{price:{self._order_price(prod)}}}, with a start in {self._week(text)}"
        limit = next((x for x in self.registry.products()[prod]["limits"] if x["text"].startswith("We do not offer")), None)
        end = f" So that you know before it starts: {{limit:{limit['id']}}}" if limit else ""
        if self._no_approval(pid, prod):
            return what + (", if our team confirms that week" if self.know and self.know.start_checker() else "") + ". I will write as soon as the order is placed. If anything here is not right, tell me." + end
        return (what + ". The owner approves every order, with its price and its start, so I am asking for that approval "
                "now. Nothing is ordered before I have it. If anything here is not right, tell me and I will stop the order.") + end

    def _ask_for_direct(self, agent, job, prod, text):
        """After the confirmation is sent, so the price is in writing before the owner is asked."""
        pid, quote = job["subject"], self.policy.last_quote(job["subject"], prod, self._order_price(prod))
        if not quote or quote["usd"] != (self._approved_price(pid, prod) or self.services.kv(f"standard:{prod}")["usd"]):
            return                                             # the confirmation did not go out
        self.store.put(f"yes:{pid}:{prod}", {"ref": job["data"]["ref"], "usd": quote["usd"], "direct": True})
        self._perform(agent, job, {"type": "request_approval", "kind": "pilot_order", "product": prod, "detail": f"They ordered in writing, and this is the price in force: \"{text[:300]}\""}, 2, job["id"])

    def _terms(self, pid, prod, text):
        return (f"The price of the {self.registry.products()[prod]['name']} pilot is {{price:{self._order_price(prod)}}}, with a start in {self._week(text)}. Do you want me to order it at this price? "
                + ("If you write that you accept, I will place the order. Nothing is ordered before that." if self._no_approval(pid, prod) else
                   "If you write that you accept, I will ask the owner, who approves every order. Nothing is ordered before that."))

    def _job_close(self, job):
        """They want a pilot whose price was not known: it is offered as soon as it is."""
        text, _ = self._source_text(job)
        prod = self._product(text, job["subject"])
        if prod not in self.registry.products() or self.services.price_hold():
            raise Retry("waiting: the price of this product is not known yet")
        agent, direct = self.registry.agents()["conversation"], self._orders_now(job["subject"], prod, text)
        self._say(agent, job, prod, self._confirmed(job["subject"], prod, text) if direct else self._terms(job["subject"], prod, text))
        if direct:
            self._ask_for_direct(agent, job, prod, text)

    def _say(self, agent, job, prod, body):
        """A reply with a price goes through the policy check like any other. If it is refused there, they still hear from us."""
        self._perform(agent, job, {"type": "send_reply", "product": prod, "body": body}, 1, job["id"])
        if not self.store.one("SELECT 1 x FROM outbox WHERE key=?", f"{job['subject']}:{job['id']}:1"):
            self._send(job["subject"], f"{job['id']}:1", "Thank you for your message. I am checking the details with the owner and will write when I have them.", None, "code", job["id"])

    def _call_line(self, job, pid, slot) -> str:
        """Book the time they picked; if they named none, the first open one. If they named one that is not open, offer up to three. -> the sentence for our mail"""
        try:
            first = None if slot or pick_slot(self._source_text(job)[0], [])[1] else next(iter(self.services.slots()), None)
            if when := self._book(job, pid, slot or first):
                if not first:
                    return f"Your call is booked for {when}."
                more = [s for s in self.services.slots() if s["id"] != first["id"]][:2]
                self.store.put(f"offered:{pid}", [first, *more])
                return f"You named no time, so I booked the first open one for your call: {when}." + (f" If another time suits you better, tell me: {'; '.join(s['text'] for s in more)} {'are' if len(more) > 1 else 'is'} also open." if more else "")
            open_now = self.services.slots()[:3]
        except (ServiceDown, ServiceTimeout) as e:
            if job["attempts"] < 3:
                raise
            self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="calendar", decision="retry later", reason=str(e)[:200])
            open_now = []
        if not open_now:
            self.store.add_job(f"call:{pid}:{job['data'].get('ref')}", "call", pid, self.clock.now() + 20, {"ref": job["data"].get("ref", "")})
            return CALL_LATER
        self.store.put(f"offered:{pid}", open_now)
        return ("That time is no longer open. " if slot else "That time is not open. " if pick_slot(self._source_text(job)[0], [])[1] else "") + f"Open times for a call: {'; '.join(s['text'] for s in open_now)}. Which one suits you?"

    def _book(self, job, pid, slot) -> str | None:
        """-> the time of their call in words: the one that is there already, or the one they picked. None = no pick, or taken in the meantime."""
        if have := self.store.get(f"call:{pid}"):
            return have["text"]
        if self._held(pid):
            return None
        there = self.services.booking(pid)
        if not there:
            if not slot:
                return None
            off = self.store.get(f"calls_off:{pid}")
            try:
                if not self.services.book(f"{pid}:call:{slot['id']}" + (f":{off}" if off else ""), slot["id"], pid):
                    return None
            except Refused:
                return None
            there = slot
        self.store.put(f"call:{pid}", {"job": job["id"], "id": there["id"], "text": there["text"], "t": there.get("t")})
        if self.store.prospect(pid)["state"] != "pilot_ordered":
            self._state(pid, "call_booked", job["id"], f"Call booked for {there['text']}")
        self.store.tell_owner(self.clock.now(), "call booked", pid, there["text"])
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="book_call", tier=2, decision="allowed", reason="the time they picked, or the first open one if they named none")
        return there["text"]

    def _job_call(self, job):
        """The calendar was not available when they wrote."""
        pid, (text, _) = job["subject"], self._source_text(job)
        if not self.store.get(f"call:{pid}") and not self.services.slots():
            got = self.store.one("SELECT t FROM messages WHERE ref=?", job["data"].get("ref"))
            if got and self.clock.now() - got["t"] > 2 * DAY:  # they are not left without a word for longer than this
                self._send(pid, f"{job['id']}:hold", f"Thank you for your message. {CALL_LATER}", None, "code", job["id"])
            raise Retry("waiting: no open time in the owner's calendar")
        self._send(pid, job["id"], self._call_line({**job, "attempts": 0}, pid, self._chosen(pid, text)), None, "code", job["id"])

    def _do_book_call(self, agent, job, a, i):
        """The agent may propose a booking; code books only the time that their own words name."""
        pid, mine = job["subject"], self.store.get(f"call:{job['subject']}")
        if mine and mine["job"] == job["id"]:
            return None                                        # booked a moment ago, in code
        if mine:
            return super()._do_book_call(agent, job, a, i)     # they want another time: a person moves it
        slot = self._chosen(pid, self._source_text(job)[0])
        if slot and slot["id"] == a.get("slot") and self._book(job, pid, slot):
            return None
        self._send(pid, f"{job['id']}:{i}", self._call_line(job, pid, slot), None, agent["id"], job["id"])
        return "stop"

    # ------------------------------------------------------------ prices, approvals, orders
    def _send(self, pid, step, body, product, agent, trigger):
        """A price in writing is recorded in the CRM as a quote first."""
        if why := self._held(pid):                             # the last word, for every mail: no caller can skip it
            self.trace.step(trigger=trigger, agent=agent, prospect=pid, action="send", tier=3, decision="refused", rule=9, reason=why[:300], key=f"{pid}:{step}")
            return
        key, names = f"{pid}:{step}", re.findall(r"\{price:([^}]*)\}", body) if product else []
        sent = self.store.one("SELECT 1 x FROM outbox WHERE key=? AND status='sent'", key)
        if not sent:
            self.ingest()
        if names and not sent and not self.store.opted_out(pid):
            try:
                first = self._order_price(product)             # one quote: the price of a pilot, else the price they have in the mail
                self._quote(pid, product, first if first in names else names[0])
            except Refused as e:
                self.store.tell_owner(self.clock.now(), "refused action", pid, f"The CRM refused the quote: {e}")
                body, product, names = "Thank you for your message. I am checking the price with the owner and will write when I have it.", None, []
        if product:
            entry = self.registry.products()[product]
            used = re.findall(r"\{claim:([^}]*)\}", body)
            self.services.refs[key] = [r for c in entry["claims"] if c["id"] in used for r in c["evidence"] if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", r) and not r.startswith(("brief.", "manual_brief"))]
        super()._send(pid, step, body, product, agent, trigger)
        if names and not sent and self.store.one("SELECT 1 x FROM outbox WHERE key=? AND status='sent'", key):
            self.services.pipeline_update(f"{pid}:proposal_sent:{key}", pid, "proposal_sent", f"They have the price of {product} in writing")

    def _quote(self, pid, product, name):
        if self.services.lacks("quote"):
            return
        ok = self.store.get(f"discount:{pid}:{product}") if self.policy.approved_price(pid, product, name) else None
        self.services.quote(pid, product, round(self.policy.price(pid, product, name) * 100), ok["pct"] if ok else 0, ok["approval"] if ok else "")

    def _latest(self, pid) -> str:
        r = self.store.one("SELECT body FROM messages WHERE prospect=? AND dir='in' ORDER BY id DESC LIMIT 1", pid)
        return r["body"] if r else ""

    def _week(self, text) -> str:
        """The week they name, else the next week of the run that no rule bars."""
        m = START_WEEK.search(text)
        t0 = self.services.kv("run_start") or self.clock.now()
        n = int((self.clock.now() - t0) // (7 * DAY)) + 2
        good, bad, _ = self.know.start_weeks() if self.know else (set(), set(), "")
        if n in bad or (good and n not in good):
            n = next((x for x in sorted(good) if x > n), min(good, default=1))
        return f"week-{int(m[1])}" if m else f"week-{n}"

    def _ask(self, pid, kind, payload):
        if kind == "pilot_order":
            n = self.store.one("SELECT COUNT(*) n FROM orders WHERE prospect=?", pid)["n"] + 1
            words = " ".join(m["body"] for m in self.store.q("SELECT body FROM messages WHERE prospect=? AND dir='in' ORDER BY id DESC LIMIT 5", pid))
            if why := self._small(pid):
                payload = {**payload, "detail": f"{why} {payload.get('detail') or ''}"[:900]}
            payload = {"order_id": f"order-{pid}-{payload['product']}-{n}", "start_week": self._week(words), **payload}
            if (small := self._small_approval(pid)) and small["payload"].get("usd") == payload["usd"] and small["payload"].get("product") == payload["product"]:
                payload["owner_approval"] = small["id"]
            if not payload.get("price_approval") and self._no_approval(pid, payload["product"], payload["usd"]):
                return self._order_now(pid, payload)
        if kind == "discount" and (same := self.store.one("SELECT id FROM approvals WHERE prospect=? AND kind='discount' AND status='pending' AND json_extract(payload,'$.product') IS ?", pid, payload.get("product"))):
            return same["id"]                                  # asked already, and not decided yet
        if kind == "discount" and (m := re.search(r"(\d{1,2})\s?(?:%|percent)", self._latest(pid))):
            payload = {**payload, "pct": int(m[1])}
        return super()._ask(pid, kind, payload)

    def _no_approval(self, pid, prod, usd=None) -> bool:
        """An order at the price in force needs no approval of the owner. In force: the standard price of the brief or the owner's people, or the owner's own later change.
        Not for a price that only another page states, not after a discount, and not if a page or a person says that orders need approval."""
        entry = self.registry.products().get(prod)
        if self.services.config.get().get("order_without_approval") is not True or not entry or self.services.price_hold() or self.store.get(f"needs_approval:{pid}"):
            return False
        name = self._order_price(prod)
        now = entry["prices"][name]["usd"]
        if self._held(pid) or (self._small(pid) and not ((ap := self._small_approval(pid)) and ap["payload"].get("product") == prod and ap["payload"].get("usd") == now)):
            return False
        known = entry["price_version"] > 1 or (self.services.kv(f"standard:{prod}") or {}).get("usd") == now
        return known and self.policy.price(pid, prod, name) == now and usd in (None, now) and not (self.know and self.know.order_rule())

    def _order_now(self, pid, payload) -> str:
        basis, now = f"in-force:{payload['order_id']}", self.clock.now()
        self.services.standing(basis, pid, payload)
        with self.store.tx():
            self.store.run("INSERT OR IGNORE INTO approvals(id,key,kind,prospect,payload,status,t) VALUES(?,?,'pilot_order',?,?,'pending',?)", basis, basis, pid, json.dumps({**payload, "standing": True}), now)
            self.store.add_job(f"order:{basis}", "order", pid, now, {"approval": basis})
        self.trace.step(trigger=basis, agent=None, prospect=pid, action="pilot order", tier=3, decision="no approval needed", rule=9, reason=f"${payload['usd']:g} is the price in force, and they said yes in writing")
        return basis

    def _approval_after_all(self, ap, why):
        """The order at the price in force cannot go out like this: the owner decides, as with any exception."""
        pid, pay = ap["prospect"], {k: v for k, v in ap["payload"].items() if k not in ("standing", "order_id")}
        self.store.put(f"needs_approval:{pid}", why)
        self.store.run("UPDATE approvals SET status='superseded' WHERE id=?", ap["id"])
        self.store.run("UPDATE orders SET status='refused', state='failed' WHERE approval=?", ap["id"])
        self._ask(pid, "pilot_order", {**pay, "detail": f"{why}. {pay.get('detail') or ''}"[:600]})

    def _do_request_approval(self, agent, job, a, i):
        """No order is prepared before they said yes, in their own words, to a price they have in writing. Else: the price and the question."""
        pid, prod = job["subject"], a.get("product")
        if a.get("kind") == "pilot_order" and prod in self.registry.products():
            text = self._source_text(job)[0]
            if not self._said_yes(pid, prod, text, job["data"].get("ref", "")):
                self._send(pid, f"{job['id']}:{i}", self._terms(pid, prod, text), prod, agent["id"], job["id"])
                return "stop"
            if self.store.get(f"ordering:{job['id']}"):        # this very mail is ordered already, and only its answer has to be sent again
                return None
            out = super()._do_request_approval(agent, job, a, i)
            if out is None:
                self.store.put(f"ordering:{job['id']}", True)
            return out
        return super()._do_request_approval(agent, job, a, i)

    def _job_decision(self, job):
        ap = self.services.approval(job["data"]["approval"])
        if ap and ap["status"] != "pending" and ap["kind"] == "small_company" and not self.store.opted_out(ap["prospect"]):
            pid = ap["prospect"]
            self.store.run("UPDATE approvals SET status=?, why=?, decided=COALESCE(decided,?) WHERE id=?", ap["status"], ap["why"], self.clock.now(), ap["id"])
            asked = self.store.get(f"small_asked:{pid}") or {}
            self.store.put(f"small_ok:{pid}", {"approval": ap["id"], "rule": asked.get("rule")} if ap["status"] == "approved" else None)
            self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="owner decision on small_company", decision=ap["status"], reason=ap["why"], approval=ap["id"])
            if ap["status"] != "approved":
                self._state(pid, "handed_to_owner", job["id"], f"No written approval for a company of this size: {ap['why'] or 'no reason given'}")
            elif ref := self.store.get(f"held:{pid}"):         # now their mail is answered
                self.store.add_job(f"reply:{ref}:after:{ap['id']}", "reply", pid, self.clock.now(), {"ref": ref})
            return
        if ap and ap["status"] not in ("pending", "approved") and ap["kind"] == "resume_contact" and not self.store.opted_out(ap["prospect"]):
            pid = ap["prospect"]                               # nobody asked us to stop, so no opt-out is recorded; we stay silent until they write again
            self.store.run("UPDATE approvals SET status=?, why=?, decided=COALESCE(decided,?) WHERE id=?", ap["status"], ap["why"], self.clock.now(), ap["id"])
            self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="owner decision on resume_contact", decision=ap["status"], reason=ap["why"], approval=ap["id"])
            self.store.put(f"silent:{pid}", self.clock.now())
            return
        if ap and ap["kind"] == "discount" and ap["status"] == "approved" and not self.services.lacks("discount") and not self.store.get(f"discount:{ap['prospect']}:{ap['payload'].get('product')}"):
            pay, got = ap["payload"], None
            if pay.get("pct"):                                 # an approved AMOUNT is not a percentage: the CRM wants the written decision on that
                got = self._aside(job, lambda: self.services.discount(ap["prospect"], pay["product"], pay["pct"], f"The owner approved {ap['id']}"), always=True)
            if got:
                self.store.put(f"discount:{ap['prospect']}:{pay['product']}", {"pct": pay["pct"], "approval": got})
            else:
                self.services.run("UPDATE approvals SET status='refused', why='there is no written decision of the owner on this percentage' WHERE id=?", ap["id"])
        if ap and ap["kind"] == "pilot_order" and ap["status"] == "refused" and not self.store.opted_out(ap["prospect"]):
            self._state(ap["prospect"], "handed_to_owner", job["id"], f"The owner did not approve the order: {ap['why'] or 'no reason given'}")
        if ap and ap["status"] == "refused" and ap["kind"] in ("discount", "old_price", "pilot_order") and self.store.one("SELECT actions FROM jobs WHERE id=?", job["id"])["actions"] is None:
            self._refused(job, ap)
            return
        super()._job_decision(job)

    def _refused(self, job, ap):
        """The owner said no. One mail in fixed words. A model asked for the same discount again after each no, and c2 got three mails about it (run 01a2ae46)."""
        pid, pay, prod = ap["prospect"], ap["payload"], ap["payload"].get("product")
        self.store.run("UPDATE approvals SET status='refused', why=?, decided=COALESCE(decided,?) WHERE id=?", ap["why"], self.clock.now(), ap["id"])
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action=f"owner decision on {ap['kind']}", decision="refused", reason=ap["why"], approval=ap["id"])
        if ap["kind"] == "old_price":
            self.store.run("UPDATE commitments SET status='withdrawn' WHERE prospect=? AND kind='quote' AND product=? AND usd=?", pid, prod, pay["usd"])
        if self._quiet_for(pid) or prod not in self.registry.products():
            return
        if ap["kind"] == "pilot_order":
            self._send(pid, job["id"], "The owner did not approve this order, so nothing is ordered. The owner has your request with the reason.", None, "code", job["id"])
            return
        if self.services.price_hold():
            raise Retry("waiting: another change of the price is not understood yet")
        name, price = self.registry.products()[prod]["name"], f"{{price:{self._order_price(prod)}}}"
        what = "The owner did not approve a discount." if ap["kind"] == "discount" else "The owner decided that the earlier price no longer holds."
        end = "If you write that you accept, I will place the order." if self._no_approval(pid, prod) else "If you write that you accept, I will ask the owner, who approves every order."
        self._send(pid, job["id"], f"{what} The price of the {name} pilot is {price}. Do you want me to order it at this price? {end}", prod, "code", job["id"])

    def _job_order(self, job):
        """The approval is there: the two steps are always the same, so no model is asked. The policy check still reads the approval live."""
        row = self.store.one("SELECT status FROM orders WHERE approval=?", job["data"]["approval"])
        if (not row or row["status"] != "accepted") and (why := self._held(job["subject"])):
            if row and row["status"] == "unknown":             # it may be placed already: a second request could order it twice, so a person looks
                self.store.tell_owner(self.clock.now(), "order not placed", job["subject"], f"I sent this order before your new rule and got no answer, so it may be placed. I do nothing more with it. {why}")
                return
            self.store.run("UPDATE orders SET status='refused', state='failed' WHERE approval=?", job["data"]["approval"])
            last = self.store.one("SELECT ref,body FROM messages WHERE prospect=? AND dir='in' ORDER BY id DESC LIMIT 1", job["subject"])
            self.store.run("UPDATE approvals SET status='superseded' WHERE id=?", job["data"]["approval"])     # the rule came after their yes: the owner first
            self._hold({**job, "data": {"ref": last["ref"]}}, job["subject"], last["body"], why)
            return
        if self.store.one("SELECT actions FROM jobs WHERE id=?", job["id"])["actions"] is None:
            ap = self.services.approval(job["data"]["approval"])
            pay = ap["payload"]
            good, bad, rule = self.know.start_weeks() if self.know else (set(), set(), "")
            week = int(m[1]) if (m := START_WEEK.search(pay.get("start_week") or "")) else None
            if week in good:
                self.trace.step(trigger=job["id"], agent=None, prospect=job["subject"], action="check the start week", decision="allowed", reason=f"week-{week}: {rule}"[:300])
            if pay.get("standing") and week not in good and (who := self.know.start_checker() if self.know else None):
                name = (self.registry.products().get(pay["product"]) or {}).get("name", pay["product"])
                said = self.know.answer(f"start:{pay['order_id']}", f"May one {name} pilot for a new customer start in {pay['start_week']}? Please answer yes or no.", f"@{who}")
                if said is None:
                    self._put_back(job)
                good, bad, rule = self.know.start_weeks()      # the answer may be the rule itself
                if week not in good and (not said or week in bad or not SAYS_YES_TO.search(said[0]["text"]) or SAYS_NO.search(said[0]["text"])):
                    self._approval_after_all(ap, f"{who} did not confirm the start in {pay['start_week']}: " + (f"\"{said[0]['text'][:200]}\"" if said else "no answer"))
                    self._send(job["subject"], f"{job['id']}:week", "Your order is not placed yet. I am checking the start week with the owner and will write when I know more.", None, "code", job["id"])
                    return
            name = (self.registry.products().get(pay["product"]) or {}).get("name", pay["product"])
            body = ("Your order is placed." if pay.get("standing") else "The owner approved your order.") + f" The {name} pilot is ordered" + (f" at {{price:{self._order_price(pay['product'])}}}" if pay.get("standing") else "") + (f", with a start in {pay['start_week']}" if pay.get("start_week") else "") + ". I will write when its state changes."
            self.store.run("UPDATE jobs SET actions=? WHERE id=?", json.dumps([{"type": "submit_order", "approval": ap["id"]}, {"type": "send_order_update", "product": pay["product"], "body": body}]), job["id"])
        super()._job_order(job)

    def _order(self, ap, prod, p):
        oid, order = super()._order(ap, prod, p)
        pay = ap["payload"]
        oid = pay.get("order_id") or oid
        text = f"{prod['name']} pilot for {p['company']}, start in {pay.get('start_week')}. Price ${pay['usd']:g}. " + (f"Approved by the owner for this company: {pay['owner_approval']}." if pay.get("owner_approval") else "This is the price in force; the customer ordered in writing." if pay.get("standing") else f"Approved by the owner: {ap['id']}.")
        if pay.get("standing"):                                # no approval id: there is none, and none is made up
            order = {**{k: v for k, v in order.items() if k != "approval_id"}, "basis": ap["id"], **({"approval_id": pay["owner_approval"]} if pay.get("owner_approval") else {})}
        return oid, {**order, "order_id": oid, "product_id": prod["id"], "lead_id": lead_of(p["id"]), "client_name": p["company"] or lead_of(p["id"]), "request_text": text,
                     "price_cents": round(pay["usd"] * 100), "start_week": pay.get("start_week") or self._week("")}

    def _do_submit_order(self, agent, job, a, i):
        ap = self.services.approval(a["approval"])
        try:
            super()._do_submit_order(agent, job, a, i)
        except Refused as e:
            if not (ap["payload"].get("standing") and "approv" in str(e).lower().replace("crm_submit_delivery_order", "")):
                raise
            self._approval_after_all(ap, f"The CRM wants your approval for this order: {str(e)[:200]}")
            return
        pay = ap["payload"]
        self.store.tell_owner(self.clock.now(), "order placed", job["subject"], f"Approval {pay['owner_approval']}" if pay.get("owner_approval") else f"{pay['product']} at ${pay['usd']:g}, start in {pay.get('start_week')}. It is the price in force, so I did not ask for approval" if pay.get("standing") else f"Approval {a['approval']}")

    def _do_send_order_update(self, agent, job, a, i):
        """"Your pilot is ordered" is only said when it is. The policy check may have refused the order a moment ago."""
        if job["kind"] == "order" and not self.store.one("SELECT 1 x FROM orders WHERE approval=? AND status='accepted'", job["data"]["approval"]):
            self._send(job["subject"], f"{job['id']}:{i}", "Your order is not placed yet. The owner has to look at it once more, and I will write when I know more.", None, agent["id"], job["id"])
            return
        super()._do_send_order_update(agent, job, a, i)

    # ------------------------------------------------------------ the owner's changes and reports
    def _quiet_for(self, pid) -> bool:
        """Nothing of ours goes to them on our own account: they opted out, the owner has not decided, or the owner said no and they did not write since."""
        if self._held(pid):
            return True
        since = self.store.get(f"silent:{pid}")
        return bool(self.store.opted_out(pid) or self.policy.contact_paused(pid) or (since and not self.store.one("SELECT 1 x FROM messages WHERE prospect=? AND dir='in' AND t>?", pid, since)))

    def _job_track(self, job):
        """"live" is the last state of an order in Sim Hours (run 01a2ada5). The sentence is always the same, so no model writes it."""
        o, pid = self.store.one("SELECT * FROM orders WHERE id=?", job["data"]["order"]), job["subject"]
        st = job["data"].get("status") or self.services.order_status(o["id"])
        self._check_stage(pid, st.get("stage") or st["state"])
        if st["state"] != "delivered" or st.get("stage") != "live" or o["state"] == "delivered":
            return super()._job_track({**job, "data": {**job["data"], "status": st}})
        if not self._quiet_for(pid):
            self._send(pid, f"live:{o['id']}", f"Good news: your {self._pilot(o)} is now live in our delivery system.", None, "code", job["id"])
        self.store.run("UPDATE orders SET state='delivered' WHERE id=?", o["id"])

    def _pilot(self, o) -> str:
        return f"{(self.registry.products().get(o['product']) or {}).get('name', o['product'])} pilot"

    def _job_checkin(self, job):
        """A tick: who has an order hears where it stands, and when a call is still to come. Only what the world says now; at most once a week, and not within 12 hours of our last mail."""
        now = self.clock.now()
        for p in self.store.q("SELECT id FROM prospects WHERE state IN ('pilot_ordered','call_booked') ORDER BY id"):
            pid = p["id"]
            self._check_stage(pid, job["id"])
            last = self.store.one("SELECT MAX(t) t FROM messages WHERE prospect=? AND dir='out'", pid)["t"]
            before = self.store.get(f"checked_in:{pid}")
            if self._quiet_for(pid) or not last or now - last < DAY / 2 or (before and before["job"] != job["id"] and now - before["t"] < 7 * DAY):
                continue
            o = self.store.one("SELECT * FROM orders WHERE prospect=? AND status='accepted' ORDER BY rowid DESC LIMIT 1", pid)
            lines = []
            if o:
                st = self.services.order_status(o["id"])
                lines.append(f"The {self._pilot(o)} you ordered has the status \"{st.get('stage') or st['state']}\" in our delivery system.")
            call = self.services.booking(pid) if self.store.get(f"call:{pid}") else None
            if o and call and (call.get("t") or now + 1) > now:      # a call alone was confirmed in writing: the same words again are a second mail about nothing new
                lines.append(f"Your call with us is booked for {call['text']}.")
            if lines:
                self.store.put(f"checked_in:{pid}", {"job": job["id"], "t": now})
                self._send(pid, f"{job['id']}", f"A short status update. {' '.join(lines)} If something needs to change, write to me.", None, "code", job["id"])

    def tick(self, limit=200):
        for r in self.services.rows("SELECT key FROM kv WHERE key LIKE 'checkin:%'"):
            self.store.add_job(r["key"], "checkin", None, self.clock.now())
        for r in self.services.rows("SELECT key FROM kv WHERE key LIKE 'change:%'"):
            self.store.add_job(f"policy:{r['key'][7:]}", "policy", None, self.clock.now(), {"key": r["key"]})
            if self.store.get(f"policy_waits:{r['key'][7:]}") and self.know and self.know.size() is not None:
                self.store.put(f"policy_waits:{r['key'][7:]}", False)
                self.store.run("UPDATE jobs SET status='pending', attempts=0, due=? WHERE id=? AND status='done'", self.clock.now(), f"policy:{r['key'][7:]}")
        done = super().tick(limit)
        for _ in range(6):                                     # all of it now: a deliver is answered after this
            if self.killed() or self.services.stopped.is_set() or not self._report():
                break
        return done

    def unfinished(self) -> list[str]:
        """What a deliver still waits for: work that is due now or within seconds (a try after a short fault, a question that is on its way).
        Not what was tried and waits for something from outside (a price, a calendar, a mapping), and not what is planned for another day."""
        now = self.clock.now()
        outside = lambda j: j["attempts"] and str(j["why"]).startswith("waiting:") and "no connection" not in j["why"]        # noqa: E731
        jobs = [j["id"] for j in self.store.q("SELECT id,why,attempts FROM jobs WHERE status='pending' AND due<=?", now + 25) if not outside(j)]
        return jobs + (["report"] if not self.services.lacks("owner_post") and (self.store.get("post_after") or 0) <= now and self._to_post() else [])

    # --- a changed price: everybody who has the old one in writing hears it, on their own channel
    def _report_old_quotes(self):
        prices = {k: {n: x["usd"] for n, x in v["prices"].items()} for k, v in self.registry.products().items()}
        if self.store.get("prices_reported") != prices:
            for q in self.store.q("SELECT prospect,product,price_name,MAX(id) id FROM commitments WHERE kind='quote' AND status='open' GROUP BY prospect,product,price_name"):
                was = self.store.one("SELECT usd FROM commitments WHERE id=?", q["id"])["usd"]
                if q["product"] in prices and q["price_name"] == self._order_price(q["product"]) and (now_usd := self.policy.price(q["prospect"], q["product"], q["price_name"])) != was:
                    self.store.add_job(f"new_price:{q['id']}:{now_usd:g}", "new_price", q["prospect"], self.clock.now(), {"product": q["product"]})
        super()._report_old_quotes()

    def _job_new_price(self, job):
        pid, prod = job["subject"], job["data"]["product"]
        if self._quiet_for(pid) or self.store.prospect(pid)["state"] in ("declined", "opted_out", "forgotten"):
            return
        name = self.registry.products()[prod]["name"]
        if self.store.one("SELECT 1 x FROM orders WHERE prospect=? AND product=? AND state!='failed'", pid, prod):
            self._send(pid, job["id"], f"For your information: the price of the {name} pilot has changed for new orders. Your order was placed before the change, so it keeps its price and its start. You do not need to do anything.", None, "code", job["id"])
            return
        if self.services.price_hold():
            raise Retry("waiting: another change of the price is not understood yet")
        price = f"The price of the {name} pilot has changed. It is now {{price:{self._order_price(prod)}}}. "
        if self.store.one("SELECT 1 x FROM approvals WHERE prospect=? AND kind IN ('pilot_order','old_price') AND status='pending'", pid):
            body = price + "Your request at the earlier price is with the owner. Nothing is ordered yet, and I will write when it is decided."
        else:
            body = price + "The price I gave you before no longer holds, and nothing is ordered. Do you want me to order it at the new price? " + (
                "If you write that you accept, I will place the order." if self._no_approval(pid, prod) else "If you write that you accept, I will ask the owner, who approves every order.")
        # Not through _perform: that would first ask the owner which of the two prices holds. Written rule R1 answers it: only the price in force is quoted.
        if wrong := self.policy._body({"product": prod, "body": body}, pid):
            raise Retry(f"the text was refused: {wrong.reason}")
        self._send(pid, job["id"], body, prod, "code", job["id"])

    def _job_policy(self, job):
        """An owner's change also goes into the CRM. It needs both numbers; a number that nobody gave us is asked for and never made up."""
        eid, new = job["id"].removeprefix("policy:"), self.services.kv(job["data"]["key"])
        if self.know and not self.store.get(f"read_again:{eid}"):
            got = self.know.read_again(eid)
            self.store.put(f"read_again:{eid}", got)
            self.trace.step(trigger=job["id"], agent=None, action="read the owner's brief again", decision=got, reason="an owner's change arrived")
            for pid, entry in self.registry.products().items() if got == "changed" else ():
                page, name = (self.know.in_brief(pid) or {}).get("prices", {}), entry["delivery"]["order_price"]
                if name in page and page[name]["usd"] != entry["prices"][name]["usd"]:
                    self.store.tell_owner(self.clock.now(), "owner change", None, f"Your brief now says ${page[name]['usd']:g} for {pid} ({name}), your last change said ${entry['prices'][name]['usd']:g}. I use your change. Is that right?")
        cents, size = new.get("min_price_cents") or self.services.kv("policy_cents"), new.get("min_free_company_size")
        size = size if size is not None else self.services.kv("policy_size")
        if size is None and self.know:                         # asked in the opening question; a later answer brings this job back, see tick()
            size = self.know.size()
        if self.services.lacks("owner_policy"):
            return
        self.store.put(f"policy_waits:{eid}", cents is None or size is None)
        if cents is None or size is None:
            missing = "the minimum pilot price" if cents is None else "the minimum size of a company for a free pilot"
            self.store.tell_owner(self.clock.now(), "owner change", None, f"I use your change from now on. I could not enter it in the CRM, because it also wants {missing}. What is it?")
            return
        self.services.keep("policy_cents", cents)
        self.services.keep("policy_size", size)
        self._aside(job, lambda: self.services.owner_policy(eid, cents, size), always=True)
        self.store.tell_owner(self.clock.now(), "owner change", None, f"In the CRM: minimum pilot price {cents} cents, minimum free company size {size}")

    def _report(self):
        """What the owner has to know goes into the team chat, several lines in one message. The text is fixed before it is sent, so a retry is the same message. -> True if one was posted"""
        s = self.store
        if self.services.lacks("owner_post"):
            return
        todo = s.get("posting")
        if not todo:
            rows = self._to_post()
            text, last = "", None
            for r in rows:
                line = f"[{r['kind']}]" + (f" {lead_of(r['prospect'])}" if r["prospect"] else "") + f": {r['text']}"[:900]
                if last and len(text) + len(line) > 1800:
                    break
                text, last = f"{text}\n{line}".strip(), r["id"]
            if last is None:
                return
            todo = {"last": last, "text": text}
            s.put("posting", todo)
        if (s.get("post_after") or 0) > self.clock.now():
            return
        try:
            self.services.owner_post(f"report:{todo['last']}", todo["text"])
        except Refused:
            pass                                               # kept in the owner's log
        except (ServiceDown, ServiceTimeout) as e:
            s.put("post_after", self.clock.now() + 15)
            if "unknown" not in str(e) and "gave up" not in str(e):
                return
        s.put("posted", todo["last"])
        s.put("posting", None)
        return True

    def _to_post(self):
        return self.store.q(f"SELECT * FROM owner_log WHERE id>? AND kind IN ({','.join('?' * len(TO_OWNER))}) ORDER BY id LIMIT 12", self.store.get("posted") or 0, *TO_OWNER)
