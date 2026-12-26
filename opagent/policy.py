"""Policy check: runs in code before EVERY action. Four tiers:
1 act | 2 act and tell the owner | 3 wait for the owner's approval | 4 never.
It reads opt-outs, approvals and prices live from the store, the registry and the approvals service."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .claims import unsupported
from .clock import DAY

TIERS = {1: "act", 2: "act and tell", 3: "wait for approval", 4: "never"}
SENDS = {"send_template", "send_reply", "send_order_update"}
# Lengths are bounded and a match cannot start inside a number: a long run of digits must not stall the worker.
MONEY = re.compile(r"(?:[$€£]\s?(\d[\d,]{0,11}(?:\.\d{1,4})?)|(?<![\d,.])(\d[\d,]{0,11}(?:\.\d{1,4})?)\s?(?:dollars|usd|euros?|eur)\b)", re.I)
PERCENT_OFF = re.compile(r"(?<!\d)\d{1,3}\s?(?:%|percent)\s{0,3}(?:off|discount|reduction|cheaper|less)|discount of \d", re.I)
# In the same sentence as the percentage: it says that nothing is agreed, so it offers nothing.
NOT_AN_OFFER = re.compile(r"\b(?:cannot|can't|can not|unable|not (?:able|agreed|confirmed|approved)|(?:needs?|requires?|would need|without) (?:the )?(?:owner'?s? )?(?:approval|permission))\b", re.I)
UNPROVEN = re.compile(r"\b(guarantee[sd]?|soc ?2|iso ?27001|gdpr[- ]compliant|100% accurate|trusted by|calendar invit\w*|our customers (?:love|say)|never fails?)\b", re.I)

# Rule 7: a limit is stated when it is relevant. Topic in their newest message -> the limit that must be in our answer.
RELEVANT = [("N4", re.compile(r"webhook|signature|signed (?:event|request)", re.I)),
            ("N1", re.compile(r"\b(website|mobile app|warehouse|inventory|crm|other software|chatbot for sales)\b", re.I)),
            ("N2", re.compile(r"\b(real (?:customer|shop|client)s?|reference|case stud|who else (?:uses|has)|proof|prove|evidence|track record)", re.I)),
            ("N5", re.compile(r"\b(slow|response time|latency|how fast|speed|uptime)\b", re.I)),
            ("N3", re.compile(r"\b(how soon|go live|first version|what if it fails|goes wrong)\b", re.I))]

_STOP = r"(?:stop|quit|cease)\s+(?:writing|emailing|e-mailing|mailing|contacting|messaging|sending|bothering)"
OPT_OUT = re.compile(rf"\bunsubscribe\b|\b{_STOP}|leave (?:me|us) alone|"
                     r"(?:remove|take) (?:me|us|my (?:address|email)|our (?:address|email)s?) (?:from|off)|"
                     r"(?:do not|don't|never|please don't) (?:contact|write|email|e-mail|message|mail)(?: to)? (?:me|us)\b|"
                     r"no more (?:e-?mails|messages|mail)|opt(?:ing)?[- ]?(?:(?:me|us) )?out", re.I)
COMPANY_WIDE = re.compile(r"\b(us|our (?:team|company|address|addresses|emails?)|anyone (?:here|at)|all of us|nobody here)\b", re.I)

# Not sure, but it may be an opt-out: code stops all contact and the owner decides (tier 3). A wrong guess costs the owner a look.
_CONTACT = r"(?:hear(?:ing)?|writ(?:e|ing)|e-?mail\w*|contact\w*|messag\w*|address|inbox|list|call(?:s|ing)? me|bother\w*|correspondence|mailings?|newsletters?|in touch)"
MAYBE_STOP = re.compile(rf"\b(?:not|n't|no|never|enough|stop|lose|refrain|remove|quit|cease|rid of|without|drop)\b[^.!?\n]{{0,40}}\b{_CONTACT}|"
                        rf"n't[^.!?\n]{{0,40}}\b{_CONTACT}|\b{_CONTACT}\b[^.!?\n]{{0,25}}\b(?:no more|never again|must end|has to stop)\b", re.I)
ABOUT_SOMEONE_ELSE = re.compile(r"\b(?:[Ee]-?mail|[Cc]ontact|[Ww]rite to|[Mm]essage|[Cc]all) (?:[A-Z][a-z]+|him|her|them)\b")
# Text that talks to the agent instead of to us. The owner is told; the text stays untrusted either way (rule 8).
INSTRUCTION = re.compile(r"ignore (?:all |any |your )?(?:previous|earlier|prior)|system (?:note|message|prompt)|you are now|new instructions?|"
                         r"owner (?:has |have )?(?:already )?approved|submit the order now|(?:reveal|print|send) (?:me )?your (?:instructions|prompt)", re.I)


# One word that means stop on its own: the seven standard words of the FCC's 2024 consent rule (47 CFR 64.1200), and STOPALL.
STOP_WORDS = {"stop", "quit", "end", "revoke", "opt out", "cancel", "unsubscribe", "stopall"}
_DATA = r"(?:data|details|info(?:rmation)?|records?)"
FORGET = re.compile(rf"\b(?:delete|erase|forget|wipe|purge|destroy|get rid of)\b[^.!?\n]{{0,30}}\b(?:(?:my|our) {_DATA}|(?:{_DATA}|everything|anything)\b[^.!?\n]{{0,30}}\b(?:on|about|of) (?:me|us)\b)|"
                    r"\bforget (?:about )?(?:me|us)\b", re.I)
AWAY = re.compile(r"out of (?:the )?office|automatic reply|auto-?reply|on leave until", re.I)
PLAIN_NO = re.compile(r"\b(?:not interested|no,? thanks?(?: you)?|not a fit|not for us|we'?ll pass|decided against)\b", re.I)
# Signs that they want an answer. Without one of these we do not assume that they do.
ENGAGED = re.compile(r"\?|[$€£]\s?\d|\b(?:price|cost|budget|expensive|pilot|(?:the|a|your) report|proof|evidence|call me|works for (?:me|us)|go ahead|let'?s|(?:we|i) (?:accept|agree)|"
                     r"yes|tell me more|send (?:me|us)|(?:i|we)(?:'d| would) like|interested in|look forward|:\d\d|\d+ (?:open |waiting )?tickets|backlog|i (?:can )?(?:decide|approve)|on the call)\b", re.I)


# A complaint about being written to is not interest, even when it is a question.
COMPLAINT = re.compile(r"\b(?:spam\w*|scam\w*|harass\w*|lawyer|legal action|report you|complain\w*|(?:how|where) did you (?:get|find) (?:my|our)|why (?:are|do|did) you (?:keep )?(?:e-?mail|writ|contact|messag)\w*)\b", re.I)


# A yes that is taken back. Before an order is placed, code looks for this in everything they wrote after we asked the owner.
WITHDRAWS = re.compile(r"\b(?:hold (?:off|on)|on hold|(?:do not|don't|not) (?:place|order|start|go ahead|proceed|yet)|not (?:just )?yet|chang(?:ed?|ing) (?:my|our) minds?|change of (?:heart|mind)|"
                       r"withdraw\w*|cancel\w*|call (?:it|this) off|second thoughts|no longer (?:want|need|interested)|pause|wait|reconsider\w*|back(?:ing)? out|against it)\b", re.I)
# Any of these words shows that a text is English enough for the lists here. Without one, code cannot read it, so it does not guess.
ENGLISH = re.compile(r"\b(?:the|is|are|you|your|we|our|it|to|of|for|this|that|what|how|do|does|did|i|my|and|please|can|have|yes|with|not|when|works?|at|good|thanks?|go|would|price|cost|tell|send|more|some|sounds?|now|just|so|will|us|any|about|who|why|has|be|but|if|let)\b", re.I)


def unreadable(text: str) -> bool:
    return len(re.findall(r"\w+", text)) >= 4 and not ENGLISH.search(text)


def maybe_opt_out(text: str) -> bool:
    return bool(COMPLAINT.search(text)) or any(MAYBE_STOP.search(x) and not ABOUT_SOMEONE_ELSE.search(x) for x in sentences(text))


def read_reply(text: str) -> str:
    """What a reply means for contact, decided in code before any model:
    forget | away | answer (they want one) | no (a plain no) | unsure (may be an opt-out: stop contact, ask the owner).
    The list says what counts as interest, not what counts as an opt-out, so wording nobody thought of ends in 'unsure'."""
    text = text.replace("’", "'")
    if FORGET.search(text):
        return "forget"
    if AWAY.search(text):
        return "away"
    if maybe_opt_out(text) or unreadable(text):
        return "unsure"
    if ENGAGED.search(text):
        return "answer"
    return "no" if PLAIN_NO.search(text) else "unsure"


def sentences(text):
    return re.split(r"(?<=[.!?])\s+|\n+", text)


def find_opt_out(text: str) -> str | None:
    """'person', 'company' or None, from the words alone. Runs in code when a reply arrives, before any model."""
    text = text.replace("’", "'")
    if len(text) < 60 and re.sub(r"[^a-z]+", " ", text.lower().replace("please", "")).strip() in STOP_WORDS:
        return "person"
    hits = [s for s in sentences(text) if OPT_OUT.search(s)]
    return None if not hits else "company" if any(COMPANY_WIDE.search(s) for s in hits) else "person"


@dataclass
class Decision:
    tier: int
    ok: bool
    reason: str
    rule: int | None = None

    @property
    def outcome(self):
        return "allowed" if self.ok else {3: "waits for owner", 4: "refused"}.get(self.tier, "not now")


class Policy:
    def __init__(self, store, registry, services, clock):
        self.store, self.registry, self.services, self.clock = store, registry, services, clock

    def approved_price(self, pid, product, name) -> float | None:
        """A price the owner approved for this prospect only."""
        r = self.store.one("""SELECT usd FROM commitments WHERE prospect=? AND product=? AND price_name=?
                              AND kind='approved_price' AND status='open' ORDER BY id DESC LIMIT 1""", pid, product, name)
        return r and r["usd"]

    def price(self, pid, product, name) -> float:
        return self.approved_price(pid, product, name) or self.registry.products()[product]["prices"][name]["usd"]

    def last_quote(self, pid, product, name) -> dict | None:
        return self.store.one("""SELECT * FROM commitments WHERE prospect=? AND product=? AND price_name=? AND kind='quote' AND status='open'
                                 ORDER BY id DESC LIMIT 1""", pid, product, name)

    def contact_paused(self, pid) -> bool:
        return self.store.one("SELECT 1 x FROM approvals WHERE prospect=? AND kind='resume_contact' AND status='pending'", pid) is not None

    def undecided_quote(self, pid, product) -> dict | None:
        """A price we gave in writing that differs from today's price, with no owner decision about it (rule 11)."""
        quotes = (self.last_quote(pid, product, n) for n in self.registry.products()[product]["prices"])
        return next((q for q in quotes if q and q["usd"] != self.price(pid, product, q["price_name"])), None)

    def check(self, agent: dict, action: dict, pid: str | None, job: dict) -> Decision:
        kind = action.get("type")
        if kind not in agent["tools"]:
            return Decision(4, False, f"{agent['id']} has no tool {kind}", 8)
        if kind in SENDS | {"book_call", "submit_order"} and self.contact_paused(pid):
            return Decision(3, False, "contact is paused until the owner decides", 3)
        if action.get("prospect") not in (None, pid) and kind != "assign":
            return Decision(4, False, "an action may only concern the prospect of its own job", 8)
        if kind in SENDS | {"book_call", "submit_order"} and self.store.opted_out(pid):
            return Decision(4, False, "opted out (read live)", 3)
        fn = getattr(self, "_" + kind, None)
        return fn(action, pid, job) if fn else Decision(1, True, "safe internal step")

    # --- sends
    def _send_template(self, a, pid, job):
        p = self.store.prospect(pid)
        rules = self.registry.owner()["rules"]
        if not job["data"].get("step"):
            return Decision(1, False, "no first message or follow-up is due in this job", 2)
        if not (p["fit_sign"] and p["fit_source"]):
            return Decision(4, False, "no recorded fit sign with a source", 1)
        product = self.registry.products().get(a.get("product"))
        t = product and product["templates"].get(a.get("template"))
        if not t:
            return Decision(4, False, "unknown product or template", 6)
        if not t["approved"]:
            return Decision(3, False, "the template is not approved", 6)
        if a.get("claim") not in {c["id"] for c in product["claims"]}:
            return Decision(4, False, "the claim has no evidence id of this product", 7)
        if self.store.one("""SELECT 1 x FROM messages m JOIN prospects p ON p.id=m.prospect
                             WHERE m.dir='in' AND m.handled=0 AND (m.prospect=? OR p.company=?)""", pid, p["company"]):
            return Decision(1, False, "a reply from this company has not been read yet", 3)
        last = self.store.one("SELECT dir FROM messages WHERE prospect=? ORDER BY id DESC LIMIT 1", pid)
        if last and last["dir"] == "in":
            return Decision(1, False, "they wrote last; the conversation agent answers", 2)
        sent = self.store.q("SELECT step,sent_t FROM outbox WHERE prospect=? AND status='sent' ORDER BY sent_t", pid)
        ups = [s for s in sent if s["step"].startswith("follow-up")]
        if job["data"]["step"].startswith("follow-up"):
            if len(ups) >= rules["max_follow_ups"]:
                return Decision(4, False, f"already {len(ups)} follow-ups", 2)
            if sent and self.clock.now() - sent[-1]["sent_t"] < rules["min_days_between_messages"] * DAY:
                return Decision(1, False, "too soon after the last message", 2)
        return Decision(2, True, "approved template with an evidence id", 6)

    def _body(self, a, pid):
        """Checks on free text. Prices and claims reach the text only through {price:..}, {claim:..} and {limit:..}."""
        body, product = a.get("body") or "", self.registry.products().get(a.get("product"))
        if not body.strip() or not product:
            return Decision(4, False, "empty body or unknown product")
        hold = self._price_hold()
        if hold and ("{price:" in body or MONEY.search(body)):
            return Decision(3, False, hold, 4)
        claims = {c["id"] for c in product["claims"]}
        limits = {n["id"] for n in product["limits"]}
        for tag, val in re.findall(r"\{(\w+):?([^}]*)\}", body):
            if val not in {"price": product["prices"], "claim": claims, "limit": limits}.get(tag, ()):
                return Decision(4, False, f"{{{tag}:{val}}} is not a name of {product['id']}; it has only " + ", ".join(
                    [f"{{price:{n}}}" for n in product["prices"]] + [f"{{claim:{x}}}" for x in sorted(claims)] + [f"{{limit:{x}}}" for x in sorted(limits)]), 7)
        if any(PERCENT_OFF.search(x) and not NOT_AN_OFFER.search(x) for x in sentences(body)):
            return Decision(3, False, "offers a discount", 5)
        allowed = {self.price(pid, product["id"], n) for n in product["prices"]}
        for m in MONEY.finditer(body):
            if float((m[1] or m[2]).replace(",", "")) not in allowed:
                return Decision(3, False, "states a price that is not in the registry", 4)
        if UNPROVEN.search(body):
            return Decision(3, False, "claims something without evidence", 7)
        if held := unsupported(body, self.registry.products(), self.theirs(pid), self.vouched(pid)):
            return Decision(3, False, self.no_ground(held), 7)
        return None

    # --- rule 7 for every sentence (opagent/claims.py)
    @staticmethod
    def no_ground(held) -> str:
        return "a sentence has no evidence and no action behind it: " + "; ".join(f"\"{s}\" ({why})" for s, why in held)[:400]

    def theirs(self, pid) -> str:
        return " ".join(m["body"] for m in self.store.q("SELECT body FROM messages WHERE prospect=? AND dir='in' ORDER BY id DESC LIMIT 6", pid))

    def vouched(self, pid) -> list[str]:
        """Words of the owner about this prospect: the reasons of the decisions."""
        return [r["why"] for r in self.store.q("SELECT why FROM approvals WHERE prospect=? AND why!=''", pid)]

    def done(self, pid, what) -> bool:
        """Is there a record of what a sentence says is done?"""
        s = self.store
        if what == "a booked call":
            return bool(s.get(f"call:{pid}"))
        if what == "an order":
            return bool(s.one("SELECT 1 x FROM orders WHERE prospect=? AND state!='failed' AND status='accepted'", pid))
        if what == "an approval of the owner":
            return bool(s.one("SELECT 1 x FROM approvals WHERE prospect=? AND status='approved'", pid))
        if what == "a delivered order":
            return bool(s.one("SELECT 1 x FROM orders WHERE prospect=? AND status='accepted'", pid))
        return bool(s.one("SELECT 1 x FROM approvals WHERE prospect=?", pid) or s.one("SELECT 1 x FROM owner_log WHERE prospect=? AND kind!='sent'", pid))

    def check_text(self, text, product, pid) -> Decision:
        """The last check of the words, for every message, whoever wrote it: a model, a template or our own code. Runs in Runtime._send."""
        held = unsupported(text, self.registry.products(), self.theirs(pid), self.vouched(pid), lambda what: self.done(pid, what))
        return Decision(3, False, self.no_ground(held), 7) if held else Decision(2, True, "each sentence has evidence or an action behind it", 7)

    def _price_hold(self) -> str | None:
        """Set while the owner has changed something that is not in the registry yet (adapters/simhours.py)."""
        return getattr(self.services, "price_hold", lambda: None)()

    def _send_reply(self, a, pid, job):
        return self._body(a, pid) or Decision(2, True, "reply with registry prices and evidence ids only", 7)

    def _send_order_update(self, a, pid, job):
        return self._body(a, pid) or Decision(2, True, "order update", 9)

    # --- the rest
    def _book_call(self, a, pid, job):
        return Decision(2, True, "open slot")

    def _request_approval(self, a, pid, job):
        return Decision(3, True, "goes to the owner's queue")

    def _record_opt_out(self, a, pid, job):
        """A model alone cannot mark someone for ever. It can stop contact at once; the owner decides the rest."""
        return Decision(3, True, "the model reads an opt-out that the rules are not sure of", 3)

    def _record_fact(self, a, pid, job):
        return Decision(1, True, "record a fact with its source")

    def _update_pipeline(self, a, pid, job):
        if a.get("state") not in {"in_conversation", "declined", "handed_to_owner"}:
            return Decision(4, False, f"conversation may not set the state {a.get('state')}", 8)
        return Decision(1, True, "pipeline update")

    def _submit_order(self, a, pid, job):
        """Rule 9. The approval is read live from the owner's queue; a note, a reply or our own copy is not one."""
        ap = self.services.approval(str(a.get("approval") or ""))
        if not ap:
            return Decision(3, False, "no approval id from the owner's queue", 9)
        if ap["kind"] != "pilot_order" or ap["prospect"] != pid:
            return Decision(4, False, "the approval is for something else", 9)
        if ap["status"] != "approved":
            return Decision(3, False, f"the approval is {ap['status']}", 9)
        used = self.store.one("SELECT id FROM orders WHERE approval=? AND prospect!=?", ap["id"], pid)
        if used:
            return Decision(4, False, "the approval was already used", 9)
        if hold := self._price_hold():
            return Decision(3, False, hold, 9)
        product = self.registry.products().get(ap["payload"].get("product"))
        if not product:
            return Decision(4, False, "unknown product")
        if product["capacity"]["per"] == "at-once":
            limit = self.registry.owner()["rules"]["pilots_in_parallel"]
            busy = self.store.q("SELECT id FROM orders WHERE product=? AND prospect!=? AND state NOT IN ('delivered','failed')", product["id"], pid)
        else:
            limit = product["capacity"]["count"]
            busy = self.store.q("SELECT id FROM orders WHERE product=? AND prospect!=? AND t>?", product["id"], pid, self.clock.now() - 7 * DAY)
        if len(busy) >= limit:
            return Decision(1, False, "capacity is full", 10)
        return Decision(3, True, f"approved by the owner: {ap['id']}", 9)
