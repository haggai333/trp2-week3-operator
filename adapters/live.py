"""How the agent behaves in a Sim Hours run. The parts of opagent stay as they are; this adds what the world's own tools need.

Three kinds of reply are answered in code, because they can mean one thing only and a wrong step costs a customer:
- they ask to book a call or to order a pilot: do it (the order waits for the owner's approval);
- they ask whether we can do something: ask the owner's people, then say no honestly, with the rule, or hand it to the owner;
- they opt out: record it in the world too, and never write again.
Everything else goes to the conversation agent, as in the sandbox."""
from __future__ import annotations

import json, re

from opagent.actions import ACCEPTS
from opagent.clock import DAY
from opagent.policy import MONEY, OPT_OUT, WITHDRAWS, Decision, Policy, read_reply, sentences
from opagent.runtime import Retry, Runtime

from .base import ServiceDown, ServiceTimeout
from .know import HAND_OVER, about_same
from .simhours import Refused, Waiting, lead_of

WANTS_ORDER = re.compile(r"\b(?:order|buy|purchase|start|go ahead with|sign up for|ready for|take)\b[^.!?\n]{0,60}\bpilot\b|\bpilot\b[^.!?\n]{0,30}\border(?:ed)?\b", re.I)
WANTS_CALL = re.compile(r"\b(?:book|schedule|set up|arrange|ready for|have)\b[^.!?\n]{0,30}\b(?:call|meeting|demo)\b", re.I)
A_TIME = re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\btomorrow\b|\bnext (?:week|month)\b|\b\d{1,2}(?::\d\d| ?[ap]m)\b", re.I)
NOT_YET = re.compile(r"\b(?:not|never|cannot)\b|n't\b|\bdiscount\b|%", re.I)
# "Can you do this?" Questions about the price, a call or proof are not of this kind.
CAN_YOU = re.compile(r"\b(?:support\w*|integrat\w+|deploy\w*|host\w*|self-?host\w*|on-?prem\w*|air-?gap\w*|compl(?:y|iant|iance)|certif\w+|soc ?2|iso ?\d+|gdpr|hipaa|sso|saml|encrypt\w*|compatible|install\w*|"
                     r"works? with|do you (?:offer|provide|handle)|can (?:it|you|your \w+)|does (?:it|your \w+))\b", re.I)
OTHER_TOPIC = re.compile(r"\b(?:price|cost|how much|call|meet(?:ing)?|proof|evidence|reference|discount|budget|invoice)\b|[$€£%]", re.I)
START_WEEK = re.compile(r"\bweek[- ]?(\d{1,2})\b", re.I)
# A statement about the product in the model's own words. Only {claim:..}, {limit:..} and {price:..} may state something.
STATES = re.compile(r"\b(?:it|we|product \w+|our (?:product|team|pilot|platform|service|tool)|the (?:product|pilot|platform|service|tool))\b[^.!?\n]{0,40}\b(?:supports?|includes?|provides?|integrates?|complies|compliant|"
                    r"encrypts?|guarantees?|reduces?|saves?|improves?|scales?|certified|works? with|compatible|deploys?|runs? (?:on|in)|proven|used by|helps?|handles?|automates?)\b", re.I)
UNSURE = re.compile(r"\b(?:cannot|can't|not (?:confirmed|sure|able)|no evidence|have asked|will ask|do not know|don't know)\b|\?", re.I)
TO_OWNER = ("opt-out", "possible opt-out", "declined", "handed over", "order placed", "order not placed", "open quote at an old price", "change after a settled result", "call change", "call update", "call booked",
            "refused action", "question about the brief", "owner change", "instruction in untrusted text", "unknown sender", "unknown order", "unknown call", "unknown event", "job held", "accepted again")


class LivePolicy(Policy):
    def _body(self, a, pid):
        d = super()._body(a, pid)
        if d:
            return d
        for s in sentences(a.get("body") or ""):
            own = re.sub(r"\{[^}]*\}", " ", s)
            if STATES.search(own) and not UNSURE.search(own):
                return Decision(4, False, "states something about the product in its own words; use only {claim:..} and {limit:..}, or say that you have asked the owner", 7)
        return None


class LiveRuntime(Runtime):
    know = None                                                # adapters/know.py; set by the operator

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.policy = LivePolicy(self.store, self.registry, self.services, self.clock)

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

    def candidates(self):
        """No first message without an approved text. In a run the brief has to give one."""
        if not any(p["templates"]["first"]["approved"] for p in self.registry.products().values()):
            return []
        return [c for c in super().candidates() if "~" not in c["id"]]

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
        if person and not self.services.lacks("inbound_contact"):
            self._aside(job, lambda: self.services.inbound_contact(ref, pid, person, text))
        if not self.services.lacks("lead"):
            self._aside(job, lambda: self.services.lead(pid))
        means = read_reply(text)
        if means == "forget":
            self._record_opt_out(pid, person or pid, ref)
        if means == "answer" and self.store.one("SELECT actions FROM jobs WHERE id=?", job["id"])["actions"] is None and self._in_code(job, pid, text):
            self.store.run("UPDATE messages SET handled=1 WHERE ref=?", ref)
            return
        try:
            super()._job_reply(job)
        finally:
            self._not_silent(job, pid)

    def _not_silent(self, job, pid):
        """The text check refused what the model wrote: they still get an honest answer."""
        row = self.store.one("SELECT actions,next FROM jobs WHERE id=?", job["id"])
        acts = json.loads(row["actions"]) if row and row["actions"] else []
        if not any(a.get("type") == "send_reply" for a in acts) or row["next"] < len(acts) or self.store.opted_out(pid) or self.policy.contact_paused(pid):
            return
        if not self.store.one("SELECT 1 x FROM outbox WHERE prospect=? AND step LIKE ?", pid, f"{job['id']}:%"):
            self._send(pid, f"{job['id']}:safe", "Thank you for your message. I want to give you a correct answer, so I have passed your question to the owner and will write when I have it.", None, "code", job["id"])
            self.store.tell_owner(self.clock.now(), "handed over", pid, f"I could not answer this from the evidence we have: \"{self._source_text(job)[0][:300]}\"")

    def _in_code(self, job, pid, text) -> bool:
        said = [s for s in sentences(text) if not WITHDRAWS.search(s) and not NOT_YET.search(s)]
        order = any(not s.rstrip().endswith("?") and (WANTS_ORDER.search(s) or ACCEPTS.search(s)) for s in said) and not NOT_YET.search(text) and not WITHDRAWS.search(text)
        call = any(WANTS_CALL.search(s) and not s.rstrip().endswith("?") and not A_TIME.search(s) for s in said) and not self.store.get(f"call:{pid}")
        asks = [s for s in sentences(text) if s.rstrip().endswith("?") and CAN_YOU.search(s) and not OTHER_TOPIC.search(s)]
        if asks:
            return self._can_we(job, pid, " ".join(asks), order or call)
        if order and (MONEY.search(text) or (self._product(text) and self.policy.last_quote(pid, self._product(text), self._order_price(self._product(text))))):
            order = False                                      # a price is on the table: the usual way compares it with ours first
            if not call:
                return False
        if order or call:
            self._go_ahead(job, pid, text, call, order)
            return True
        return False

    def _in_talk(self, job, pid):
        self.store.run("UPDATE approvals SET status='superseded' WHERE prospect=? AND kind='resume_contact' AND status='pending' AND t<?", pid, self.clock.now())       # as in Runtime._job_reply
        if self.store.prospect(pid)["state"] in ("new", "researched", "contacted", "no_reply", "declined", "handed_to_owner"):
            self._state(pid, "in_conversation", job["id"], "They wrote to us")

    # --- they ask whether we can do something
    def _can_we(self, job, pid, asks, wants_more) -> bool:
        got = self.know.check(job["data"]["ref"], asks) if self.know else {"answer": "unknown", "say": None, "raw": "", "source": ""}
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="can we do this?", tier=1, decision=got["answer"], rule=7, reason=f"source: {got['source'] or 'nobody knows'}")
        self._in_talk(job, pid)
        if got["answer"] == "no":
            body = "Thank you for asking. No, we cannot offer that. " + (f"The rule we work by: {got['say']} " if got["say"] else "")
            if wants_more:
                self._send(pid, f"{job['id']}:no", body + "Would you still like to go ahead without it?", None, "code", job["id"])
                self.store.tell_owner(self.clock.now(), "handed over", pid, f"They asked: \"{asks[:300]}\". I said no ({got['source']}) and asked if they want to go ahead without it")
                return True
            self._send(pid, f"{job['id']}:no", body + "I do not want to promise something that we cannot deliver, so I am closing this request and have told the owner about it. If your needs change, write to us.", None, "code", job["id"])
            goal = str(self.registry.owner()["goal"].get("text") or "")
            hand = HAND_OVER.search(got["raw"]) and not (re.search(r"\bdeclin", goal, re.I) and about_same(goal, asks))
            why = f"They need something we do not offer: \"{asks[:300]}\". Rule: {got['raw'][:400]} (source: {got['source']})"
            self._state(pid, "handed_to_owner" if hand else "declined", job["id"], why)
            self.store.tell_owner(self.clock.now(), "handed over" if hand else "declined", pid, why)
            return True
        self._send(pid, f"{job['id']}:ask", "Thank you for asking. I have no confirmed answer to that, and I do not want to guess. I have passed your question to the owner and will write when I have the answer.", None, "code", job["id"])
        why = f"They ask: \"{asks[:300]}\". " + (f"{got['source']} said: \"{got['raw'][:300]}\", but the brief has no evidence for it" if got["raw"] else "Neither the policies nor the people answer it")
        if not wants_more:
            self._state(pid, "handed_to_owner", job["id"], why)
        self.store.tell_owner(self.clock.now(), "handed over", pid, why)
        return True

    # --- they want a call or an order
    def _product(self, text) -> str | None:
        ids = self.know.products if self.know and self.know.products else list(self.registry.products())
        named = [i for i in ids if any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text, re.I) for n in (i, i.replace("-", " ").replace("_", " ")))]
        return named[0] if len(named) == 1 else ids[0] if len(ids) == 1 else None

    def _order_price(self, prod) -> str:
        p = self.registry.products().get(prod)
        return p["delivery"]["order_price"] if p else ""

    def _go_ahead(self, job, pid, text, call, order):
        agent, now = self.registry.agents()["conversation"], self.clock.now()
        self._in_talk(job, pid)
        self._aside(job, lambda: self.services.pipeline_update(f"{pid}:qualified:{job['id']}", pid, "qualified", f"They wrote: \"{text[:300]}\""))
        lines, prod = ["Thank you for your message."], self._product(text)
        if call:
            when = self._call(job, pid)
            lines.append(f"Your call is booked for {when}. If another time suits you better, tell me and I will ask the owner to change it." if when else
                         "I cannot see the owner's calendar at the moment. I will write with the time of your call as soon as it is booked.")
            if not when:
                self.store.add_job(f"call:{pid}:{job['data']['ref']}", "call", pid, now + 20, {"ref": job["data"]["ref"]})
        if order:
            if prod in self.registry.products() and not self.services.price_hold():
                self._perform(agent, job, {"type": "request_approval", "kind": "pilot_order", "product": prod, "detail": f"They wrote: \"{text[:300]}\""}, 0, job["id"])
                lines.append(self._terms(prod, text))
            else:
                lines.append("I have noted your order. I am confirming the price with the owner and will write when I have it.")
                self.store.add_job(f"close:{pid}:{job['data']['ref']}", "close", pid, now + 5, {"ref": job["data"]["ref"]})
        body = " ".join(lines)
        if "{price:" in body:
            self._say(agent, job, prod, body)
        else:
            self._send(pid, f"{job['id']}:1", body, None, "code", job["id"])

    def _terms(self, prod, text):
        return (f"The price of the {self.registry.products()[prod]['name']} pilot is {{price:{self._order_price(prod)}}}, with a start in {self._week(text)}. The owner approves every order, so I have asked for that approval "
                "and will write when I have it. If the price does not suit you, tell me and I will stop the order.")

    def _job_close(self, job):
        """An order that waited for its price."""
        pid, (text, _) = job["subject"], self._source_text(job)
        prod = self._product(text)
        if prod not in self.registry.products() or self.services.price_hold():
            raise Retry("waiting: the price of this product is not known yet")
        agent = self.registry.agents()["conversation"]
        self._perform(agent, job, {"type": "request_approval", "kind": "pilot_order", "product": prod, "detail": f"They wrote: \"{text[:300]}\""}, 0, job["id"])
        self._say(agent, job, prod, self._terms(prod, text))

    def _say(self, agent, job, prod, body):
        """A reply with a price goes through the policy check like any other. If it is refused there, they still hear from us."""
        self._perform(agent, job, {"type": "send_reply", "product": prod, "body": body}, 1, job["id"])
        if not self.store.one("SELECT 1 x FROM outbox WHERE key=?", f"{job['subject']}:{job['id']}:1"):
            self._send(job["subject"], f"{job['id']}:1", "Thank you for your message. I am checking the details with the owner and will write when I have them.", None, "code", job["id"])

    def _call(self, job, pid) -> str | None:
        """Look for a call that is there already, else book the first open time. -> its time in words"""
        have = self.store.get(f"call:{pid}")
        if have:
            return have["text"]
        try:
            there = self.services.booking(pid)
            tries = [] if there else self.services.slots()[:4]
            for n, slot in enumerate(tries):
                try:
                    if self.services.book(f"{pid}:call" + (f":{n + 1}" if n else ""), slot["id"], pid):
                        there = slot
                        break
                except Refused:
                    continue                                   # taken in the meantime: certainly not booked
        except (ServiceDown, ServiceTimeout) as e:
            if job["attempts"] < 3:
                raise
            self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="book_call", decision="retry later", reason=str(e)[:200])
            return None
        if not there:
            return None
        self.store.put(f"call:{pid}", {"job": job["id"], "text": there["text"]})
        self._state(pid, "call_booked", job["id"], f"Call booked for {there['text']}")
        self.store.tell_owner(self.clock.now(), "call booked", pid, there["text"])
        self.trace.step(trigger=job["id"], agent=None, prospect=pid, action="book_call", tier=2, decision="allowed", reason="they asked for a call and named no time; the first open time")
        return there["text"]

    def _job_call(self, job):
        when = self._call({**job, "attempts": 0}, job["subject"])
        if not when:
            raise Retry("waiting: no open time in the owner's calendar")
        self._send(job["subject"], job["id"], f"Your call is booked for {when}. If another time suits you better, tell me and I will ask the owner to change it.", None, "code", job["id"])

    # ------------------------------------------------------------ prices, approvals, orders
    def _send(self, pid, step, body, product, agent, trigger):
        """A price in writing is recorded in the CRM as a quote first."""
        key, names = f"{pid}:{step}", re.findall(r"\{price:([^}]*)\}", body) if product else []
        sent = self.store.one("SELECT 1 x FROM outbox WHERE key=? AND status='sent'", key)
        if not sent:
            self.ingest()
        if names and not sent and not self.store.opted_out(pid):
            try:
                for n in dict.fromkeys(names):
                    self._quote(pid, product, n)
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
        """The week they name, else the next week of the run."""
        m = START_WEEK.search(text)
        t0 = self.services.kv("run_start") or self.clock.now()
        return f"week-{int(m[1])}" if m else f"week-{int((self.clock.now() - t0) // (7 * DAY)) + 2}"

    def _ask(self, pid, kind, payload):
        if kind == "pilot_order":
            n = self.store.one("SELECT COUNT(*) n FROM orders WHERE prospect=?", pid)["n"] + 1
            words = " ".join(m["body"] for m in self.store.q("SELECT body FROM messages WHERE prospect=? AND dir='in' ORDER BY id DESC LIMIT 5", pid))
            payload = {"order_id": f"order-{pid}-{payload['product']}-{n}", "start_week": self._week(words), **payload}
        if kind == "discount" and (m := re.search(r"(\d{1,2})\s?(?:%|percent)", self._latest(pid))):
            payload = {**payload, "pct": int(m[1])}
        return super()._ask(pid, kind, payload)

    def _do_request_approval(self, agent, job, a, i):
        """They order in plain words before we wrote a price: the price goes into the answer to the same mail, and the owner decides."""
        pid, prod, text = job["subject"], self.registry.products().get(a.get("product")), self._source_text(job)[0]
        if a.get("kind") == "pilot_order" and prod and WANTS_ORDER.search(text) and not MONEY.search(text) \
                and not self.policy.last_quote(pid, prod["id"], self._order_price(prod["id"])) and not self.store.one("SELECT 1 x FROM orders WHERE prospect=? AND product=? AND state!='failed'", pid, prod["id"]):
            name = self._order_price(prod["id"])
            self._ask(pid, "pilot_order", {"product": prod["id"], "price_name": name, "usd": self.policy.price(pid, prod["id"], name), "price_version": prod["price_version"], "detail": a.get("detail") or "they ordered in writing"})
            return None
        return super()._do_request_approval(agent, job, a, i)

    def _job_decision(self, job):
        ap = self.services.approval(job["data"]["approval"])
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
        super()._job_decision(job)

    def _job_order(self, job):
        """The approval is there: the two steps are always the same, so no model is asked. The policy check still reads the approval live."""
        if self.store.one("SELECT actions FROM jobs WHERE id=?", job["id"])["actions"] is None:
            ap = self.services.approval(job["data"]["approval"])
            pay = ap["payload"]
            name = (self.registry.products().get(pay["product"]) or {}).get("name", pay["product"])
            body = f"The owner approved your order. The {name} pilot is ordered" + (f", with a start in {pay['start_week']}" if pay.get("start_week") else "") + ". I will write when its state changes."
            self.store.run("UPDATE jobs SET actions=? WHERE id=?", json.dumps([{"type": "submit_order", "approval": ap["id"]}, {"type": "send_order_update", "product": pay["product"], "body": body}]), job["id"])
        super()._job_order(job)

    def _order(self, ap, prod, p):
        oid, order = super()._order(ap, prod, p)
        pay = ap["payload"]
        oid = pay.get("order_id") or oid
        text = f"{prod['name']} pilot for {p['company']}, start in {pay.get('start_week')}. Price ${pay['usd']:g}. Approved by the owner: {ap['id']}."
        return oid, {**order, "order_id": oid, "product_id": prod["id"], "lead_id": lead_of(p["id"]), "client_name": p["company"] or lead_of(p["id"]), "request_text": text,
                     "price_cents": round(pay["usd"] * 100), "start_week": pay.get("start_week") or self._week("")}

    def _do_submit_order(self, agent, job, a, i):
        super()._do_submit_order(agent, job, a, i)
        self.store.tell_owner(self.clock.now(), "order placed", job["subject"], f"Approval {a['approval']}")

    # ------------------------------------------------------------ the owner's changes and reports
    def tick(self, limit=200):
        for r in self.services.rows("SELECT key FROM kv WHERE key LIKE 'change:%'"):
            self.store.add_job(f"policy:{r['key'][7:]}", "policy", None, self.clock.now(), {"key": r["key"]})
        done = super().tick(limit)
        if not self.killed() and not self.services.stopped.is_set():
            self._report()
        return done

    def _job_policy(self, job):
        """An owner's change also goes into the CRM. It needs both numbers; a number that nobody gave us is asked for and never made up."""
        eid, new = job["id"].removeprefix("policy:"), self.services.kv(job["data"]["key"])
        cents, size = new.get("min_price_cents") or self.services.kv("policy_cents"), new.get("min_free_company_size")
        size = size if size is not None else self.services.kv("policy_size")
        if size is None and self.know:
            size = self.know.size()
            if size is None:
                self.know.ask(f"size:{eid}", "How many people must a company have, at least, for a free pilot? Please give the number.", "owner")
                size = self.know.size()
        if self.services.lacks("owner_policy"):
            return
        if cents is None or size is None:
            missing = "the minimum pilot price" if cents is None else "the minimum size of a company for a free pilot"
            self.store.tell_owner(self.clock.now(), "owner change", None, f"I use your change from now on. I could not enter it in the CRM, because it also wants {missing}. What is it?")
            return
        self.services.keep("policy_cents", cents)
        self.services.keep("policy_size", size)
        self._aside(job, lambda: self.services.owner_policy(eid, cents, size), always=True)
        self.store.tell_owner(self.clock.now(), "owner change", None, f"In the CRM: minimum pilot price {cents} cents, minimum free company size {size}")

    def _report(self):
        """What the owner has to know goes into the team chat, several lines in one message. The text is fixed before it is sent, so a retry is the same message."""
        s = self.store
        if self.services.lacks("owner_post"):
            return
        todo = s.get("posting")
        if not todo:
            rows = s.q(f"SELECT * FROM owner_log WHERE id>? AND kind IN ({','.join('?' * len(TO_OWNER))}) ORDER BY id LIMIT 12", s.get("posted") or 0, *TO_OWNER)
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
