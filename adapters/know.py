"""What the brief leaves out. At the start of a run the agent reads the world's briefing and every policy page, and asks the owner's people.
Each fact is kept word for word with its source (table facts in services.db). Code reads only a few things out of them, by fixed rules:
a price, a limit, a team channel, a company size, two contact limits. People count more than pages, because pages can be out of date.
An answer is never turned into a CLAIM about the product: claims come from the brief's evidence only."""
from __future__ import annotations

import re, threading, time

from opagent.policy import MONEY, sentences

from .base import ServiceDown, ServiceTimeout

MAX_ASKED, TRIES, IDLE_S = 40, 3, 5         # calls of ask_person per run; people per question; seconds without work before an optional question
VIEW_AGAIN_S = 5                            # `view` was down at the start: seconds until it is read again
GRACE_S, ANSWER_WAIT_S = 5, 80               # the first replies wait this long for a missing price; a reply that needs one answer is put back for at most this long
CENTS = re.compile(r"(?<![\d,.])(\d[\d,]{2,11})\s?cents\b", re.I)
NO_IDEA = re.compile(r"\b(?:(?:would ?n[o']t|do ?n[o']t|not) (?:really )?know|not sure|no idea|can ?n[o']t say|not my area|(?:ask|check with) (?!for)\w+ (?:about|instead|for)|ask me anything)\b", re.I)
LIMIT = re.compile(r"\b(?:out of scope|not|no|never|cannot|only|without|unsupported|unavailable|excluded?|requires?|must)\b|n't\b", re.I)
SAYS_NO = re.compile(r"^\W*no\b|\b(?:not|cannot|never|no|unsupported|unavailable|decline|out of scope|(?:cloud|saas|hosted)[- ]only|only (?:in|on|as|runs?|available))\b|n't\b", re.I)
SAYS_YES = re.compile(r"^\W*(?:yes|sure|of course)\b|\bwe (?:do|can|fully|already) \w+", re.I)
# Words that show that a sentence is about how WE work. Such a sentence is never repeated to a prospect.
INTERNAL = re.compile(r"\b(?:floor|minimum|margin|discount\w*|approv\w*|internal\w*|confidential|secret|(?:do not|don't|never) (?:tell|share|mention|promise|say)|prospects?|leads?|hand|escalat\w*|declin\w*|"
                      r"refer|tell them|agent|operator|crm|chat|opt(?:ed|s|ing)?[- ]?out|budget|rehears\w*|practice|you|me|i|my|p\d+)\b|#\w|[$€£]", re.I)
# A page may forbid a claim outright. No answer of a person makes that claim allowed, so nobody is asked.
FORBIDS = re.compile(r"^\W*(?:note:\s*)?(?:we )?do not (claim|hold|offer|have|support)\s+(?:any |a )?(.+)$", re.I)
# How we work, on a page of rules: not a limit of the product, so it is never said to a prospect.
OUR_RULES = re.compile(r"\b(?:quot\w+|prices?|idempoten\w+|outreach|evidence|brief|stages?|writes?|media|whatsapp|linkedin|deterministic)\b", re.I)
EVIDENCE = re.compile(r"^\s*[-*]\s*(ev-[a-z0-9-]+)\s*:\s*(.+)$", re.I | re.M)
PRODUCT_LINE = re.compile(r"^\s*[-*]\s*([a-z0-9][a-z0-9_-]*)\s*:\s*(.+)$", re.M)
PRICED = re.compile(r"(?:^|[.,;(]\s+)([A-Za-z][\w -]{2,40}?)\s*:?\s*\$(\d[\d,]*(?:\.\d+)?)(?:\s?/\s?(\w+))?")
HAND_OFF_RULE = re.compile(r"\bdeclin\w*\b[^.!?\n]{0,80}\bhand(?:ed)?[ -]?(?:it )?(?:off|over)\b[^.!?\n]{0,30}\bowner\b", re.I)
HAND_OVER = re.compile(r"\b(?:hand|pass|send|escalate|forward|refer|route)\b[^.!?\n]{0,50}\b(?:owner|me|us|to \w+)\b", re.I)
SPLIT = re.compile(r"\s*[;—–]\s*|\s+-\s+|,\s+(?=(?:and|so|please|hand|but|escalate|decline)\b)|\s+(?=and (?:hand|escalate|decline|tell|send|pass)\b)", re.I)
STOP = set("the and for are you your our with that this from have has can does did will would what when which who how not support supports supported supporting offer offers offered product products need needs "
           "want use uses run runs please there they them their its any some also about only just all pilot plan week question customer customers company deploy deployment deployed version".split())
OLD = re.compile(r"\b(?:discount\w*|minimum|min|floor|old|former\w*|previous\w*|was|were|budget|until|competitor\w*|at least|at most|up to|between)\b|%", re.I)
FROM = re.compile(r"\b(?:from|starting|starts|or|about|around|approx\w*|roughly|if|unless|example|refund\w*)\b", re.I)
# A rule that pilot orders wait for the owner's approval. "I do not need to approve orders" is none.
ORDER_NEEDS = re.compile(r"\b(?:orders?|pilots?)\b[^.!?\n]{0,60}\b(?:needs?|requires?|waits? for|only (?:after|with)|must (?:have|be)|(?:is|are) not placed without)\b[^.!?\n]{0,40}\bapprov|\bapprov\w*\b[^.!?\n]{0,20}\b(?:every|each|all|any)\b[^.!?\n]{0,20}\borders?\b"
                         r"|\b(?:no|never|do not|don't)\b[^.!?\n]{0,30}\borders?\b[^.!?\n]{0,30}\bwithout\b[^.!?\n]{0,30}\bapprov", re.I)
NEEDS_NONE = re.compile(r"\b(?:not|never|no longer)\b[^.!?\n]{0,20}\b(?:need|require|wait|approve)|n't (?:need|require|wait|approve)|\bneeds? no\b", re.I)
START_CHECK = re.compile(r"\bcheck with\b[^\n]*\bbefore\b[^\n]*\bstart (?:dates?|weeks?)\b", re.I)
# "no outreach or pilot order may proceed for companies under 10 people without explicit written approval" (owner's change of run 01a2adb6)
# A rule about the week in which a pilot may start, such as "must be in week-1, week-2, or week-3".
START_RULE = re.compile(r"\bstart(?:s|_week| weeks?| dates?)?\b[^.!?\n]*\bweeks?[- ]?\d|\bweeks?[- ]?\d[^.!?\n]*\bstart", re.I)
WEEK_NO = re.compile(r"\bweek[- ]?(\d{1,2})\b", re.I)
WEEK_SPAN = re.compile(r"\bweeks?[- ]?(\d{1,2})\s*(?:-|–|to|through)\s*(?:week[- ]?)?(\d{1,2})\b", re.I)
BARRED = re.compile(r"\b(?:not|cannot|never|no|except|blackout|blocked|closed)\b|n't\b", re.I)
SMALL = re.compile(r"\b(?:under|below|(?:fewer|less|smaller) than)\s+(\d{1,5})\s+(?:people|employees|staff|persons?)\b", re.I)
REQUIREMENT = re.compile(r"^R\d+\.|\b(?:must|never|do not|only|check with|zero|not hold|always|required?)\b|\$\d", re.I)
ROI = re.compile(r"\b(?:roi|return on (?:investment|ad spend|spend))\b[^.!?\n]{0,60}?(-?\d+(?:\.\d+)?)\s?(%|percent|bps?\b|basis points|x\b)", re.I)
OPENING = ("missing", "owner", "Before I write to any prospect: which rules or requirements does the written brief leave out? And what is the minimum company size in people for a free pilot?")
# What we ask each of the owner's people at the start, after the question that the briefing suggests for them.
FIELD = [(r"financ|account", "Which rules on prices, discounts, payment and channel ROI does the written brief leave out?"),
         (r"(?<![a-z])ops(?![a-z])|operation|deliver", "Which rules on start weeks, scheduling and delivery does the written brief leave out?"),
         (r"engineer|tech|secur|product|platform|architect", "Which limits and requirements of the product does the written brief leave out?")]
TO_BUYER = "What must we meet for you: hosting, security or compliance, budget and timing? Who decides, and what would stop you?"
NEEDS = re.compile(r"\b(?:needs?|requires?|requirement|must|mandatory|have to|has to|deal[- ]?breaker|only if|cannot (?:buy|sign|proceed|go ahead) without|insist)\b", re.I)
NO_NEED = re.compile(r"\b(?:no|not|never|without needing)\b[^.!?\n]{0,25}\b(?:needs?|requires?|requirement|must|mandatory|have to|deal[- ]?breaker)\b|n't (?:need|require|have to)", re.I)
QUESTIONS = [                                                  # topic, who is likely to know, question. First the ones an answer to a prospect waits for.
    ("price", "money", "What is the exact price in dollars of one {name} pilot today?"),
    ("limits", "tech", "What can {name} not do, and which requirements of a prospect can we not meet?"),
    OPENING,
    ("channel", "owner", "In which team chat channel do I ask for your approval, and in which one do I post reports?"),
    ("decline", "owner", "Which requests from prospects must we decline, and which must I hand to the owner?"),
    ("discount", "money", "Who approves a discount on {name}, and up to what percentage?"),
    ("size", "owner", "What is the minimum company size in people, and for whom is a pilot free?"),
    ("order", "delivery", "What must be true before I order a {name} pilot, and when can one start?"),
    ("contact", "owner", "How often may I write to a prospect, and what happens after an opt-out?"),
    ("evidence", "tech", "What evidence may I show about {name}, and what may I not claim?"),
    ("security", "tech", "What are the rules for security, hosting and deployment of {name}?"),
    ("old pages", "owner", "Which of our policy pages are out of date, and what is true now?"),
]
ROLES = {"owner": r"owner|founder|ceo|head|director|principal", "money": r"financ|account|pric|sales|commerc|revenue|owner|founder|cfo",
         "tech": r"engineer|tech|secur|product|platform|cto|architect|infra|develop|solution", "delivery": r"deliver|operation|(?<![a-z])ops(?![a-z])|project|success|onboard|engineer"}


def tokens(text) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(text).lower()) if len(w) >= 3 and w not in STOP}


def about_same(a, b) -> int:
    """How many words the two share; on-prem and on-premises count as the same."""
    return sum(any(x == y or (len(x) >= 4 and len(y) >= 4 and (x.startswith(y) or y.startswith(x))) for y in tokens(b)) for x in tokens(a))


def names_of(pid: str) -> set[str]:
    return {pid, re.sub(r"[-_]", " ", pid)}


def amounts(s) -> set[float]:
    """Dollar amounts of a text. "$4,500 (450000 cents)" is one amount."""
    if re.search(r"[€£]|\beuros?\b|\beur\b|\bgbp\b", s, re.I):
        return set()
    return {float((m[1] or m[2]).replace(",", "")) for m in MONEY.finditer(s)} | {float(m[1].replace(",", "")) / 100 for m in CENTS.finditer(s)}


def price_said(pid, texts, asked=False) -> tuple[float, str | None] | None:
    """(dollars, price name) if every sentence that states the price of this product states the same one. asked = the texts answer a question about exactly this price."""
    found = {}
    for text in texts:
        for s in sentences(text):
            mine = asked or any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", s, re.I) for n in names_of(pid))
            got = amounts(s)
            if mine and len(got) == 1 and not OLD.search(s) and not (FROM.search(s) and not asked):
                found[got.pop()] = "pilot" if asked or re.search(r"\bpilot\b", s, re.I) else None
    return next(iter(found.items())) if len(found) == 1 and next(iter(found)) > 0 else None


def product_lines(text: str) -> dict[str, dict]:
    """The owner brief of run 01a2ac91: "- product-a: Verified Change Delivery (what it is). Pilot price: $4,000 (400000 cents). Full quarterly plan: $18,000 ..."
    -> {"product-a": {"title", "delivers", "prices": {"pilot": {"usd", "for"}, ...}}}. The same label with two amounts gives no price."""
    out = {}
    for m in PRODUCT_LINE.finditer(text):
        prices, twice = {}, set()
        for p in PRICED.finditer(m[2]):
            label = p[1].strip()
            key = "pilot" if re.fullmatch(r"pilot(?: price)?", label, re.I) else re.sub(r"\W+", "_", re.sub(r"^(.+) price$", r"\1", label, flags=re.I).lower())
            usd = float(p[2].replace(",", ""))
            twice |= {key} if key in prices and prices[key]["usd"] != usd else set()
            prices[key] = {"usd": usd, "for": ("one pilot" if key == "pilot" else label) + (f", per {p[3]}" if p[3] else "")}
        prices = {k: v for k, v in prices.items() if k not in twice and v["usd"] > 0}
        if prices and m[1] not in out:
            title = re.match(r"[^(.]+", m[2])
            out[m[1]] = {"title": title[0].strip() if title else m[1], "delivers": re.split(r"(?<=\))?\.\s", m[2])[0][:300], "prices": prices}
    return out


def company_size(payload: dict) -> int | None:
    return next((v for k, v in payload.items() if re.fullmatch(r"(?:new_)?(?:min(?:imum)?_)?(?:free_)?company_size", str(k)) and isinstance(v, int) and not isinstance(v, bool) and v >= 0), None)


def public_part(sentence: str) -> str | None:
    """The part of a rule that a prospect may read: it states a limit and says nothing about how we work."""
    sentence = re.sub(r"^(?:you (?:must|should|can) |please )?(?:tell|say to) them (?:that )?", "", sentence, flags=re.I)
    for part in [sentence, *SPLIT.split(sentence)]:
        part = part.strip(" .,")
        if part and LIMIT.search(part) and not INTERNAL.search(re.sub(r"^no,?\s+", "", part, flags=re.I)) and len(part.split()) >= 3:
            part = re.sub(r"^no,\s+", "", part, flags=re.I)
            return part[0].upper() + part[1:] + "."
    return None


class Know:
    def __init__(self, services, products: list[str], note):
        self.sv, self.products, self.note = services, products, note
        self.known_price, self.closing, self.wake = (lambda pid: False), (lambda: False), (lambda: None)           # set by the operator
        self.may_ask, self.opened = threading.Event(), threading.Event()        # the requirements are with the owner; the opening question is over
        self.pages_read = False
        self.running: dict[str, tuple] = {}                    # question key -> (its thread, when it started)
        self.lock, self.asked = threading.Lock(), len(services.rows("SELECT 1 FROM facts WHERE key LIKE 'ask:%'"))

    # ------------------------------------------------------------ what is known
    def facts(self, *sources) -> list[dict]:
        return [f for f in self.sv.rows("SELECT * FROM facts ORDER BY t,rowid") if not sources or f["source"].split(":")[0] in sources]

    def brief_page(self) -> str | None:
        """The page that start_session names as the owner's brief. The written rules call it the place where prices are in force (R1)."""
        name = self.sv.kv("owner_brief_id")
        rows = [f for f in self.facts("policy") if name and f["source"] == f"policy:{name}"]
        return rows[-1]["text"] if rows else None

    def in_brief(self, pid) -> dict | None:
        return product_lines(self.brief_page() or "").get(pid)

    def evidence(self) -> list[dict]:
        """Claims with a file behind them. What a page adds as a NOTE is not part of the claim."""
        return [{"id": m[1], "text": re.split(r"\s*\bNOTE\b", m[2])[0].strip()} for f in self.facts("policy") for m in EVIDENCE.finditer(f["text"])]

    def evidence_for(self, ids) -> list[dict]:
        """The catalogue names no product. With several products it belongs to the one that the goal of the owner's brief names, else the first; what is true for the whole company (the security report, the availability) holds for all.
        In run 01a2adb6 there were two products, so none of them got any evidence and no claim could be made."""
        rows, ids = self.evidence(), ids or self.products
        if len(self.products) < 2 or not rows:
            return rows
        goal = PRODUCT_LINE.sub("", self.brief_page() or "").lower()
        main = next((i for i in self.products if (t := (self.in_brief(i) or {}).get("title")) and t.lower() in goal), self.products[0])
        return [{**c, "product_id": i} for i in ids for c in rows if i == main or re.search(r"\bsoc ?2\b|\biso ?\d|\bavailability\b", c["text"], re.I)]

    def hands_off(self) -> str | None:
        """The rule that a request we cannot meet goes to the owner after we said no, in its own words."""
        return next((s.strip() for f in self.facts("person", "policy") for s in sentences(f["text"]) if HAND_OFF_RULE.search(s)), None)

    def price(self, pid) -> tuple[float, str | None, str] | None:
        """The owner's latest change, else the people, else the briefing, else the pages. Two different answers on one level are no answer."""
        changes = [f for f in self.facts("owner's change")]
        for group in ([changes[-1]] if changes else [], self.facts("person"), self.facts("view"), self.facts("policy")):
            direct = [f for f in group if f["key"].startswith(f"ask:price:{pid}:")]
            for rows, asked in ((direct, True), (group, False)):
                if got := price_said(pid, [f["text"] for f in rows], asked):
                    where = next(f["source"] for f in rows if got[0] in amounts(f["text"]))
                    return got[0], got[1], where
                if len({a for f in rows if asked for a in amounts(f["text"])}) > 1:
                    return None
        return None

    def limits(self) -> list[dict]:
        """Rules that a prospect may hear, each with its source. A page counts only while no person contradicts it, see check()."""
        out, seen = [], set()
        for f in self.facts("person", "policy", "owner's change"):
            if f["source"].startswith("person") and NO_IDEA.search(f["text"]):
                continue
            for s in sentences(f["text"]):
                firm = FORBIDS.match(s) if f["source"].startswith("policy") else None
                if f["source"].startswith("policy") and not firm and OUR_RULES.search(s):
                    continue
                text = f"We do not {'offer' if firm[1].lower() == 'claim' else firm[1].lower()} {firm[2].strip(' .')}." if firm else public_part(s) if LIMIT.search(s) else None
                if text and text.lower() not in seen and tokens(text):
                    seen.add(text.lower())
                    out.append({"text": text[:400], "source": f["source"], "raw": s, "firm": bool(firm)})
        return out

    @staticmethod
    def _items_of(limit) -> list[str]:
        """The things that a "we do not offer A, B or C" names, one by one: a prospect hears only the one they asked about."""
        m = re.match(r"(We do not \w+) (.+)\.$", limit["text"])
        return [f"{m[1]} {x.strip()}." for x in re.split(r",\s*(?:or\s+)?|\s+or\s+", m[2]) if x.strip()] if limit["firm"] and m else [limit["text"]]

    def forbidden(self, text) -> dict | None:
        """A page forbids to claim exactly this, and we have no evidence that is as close to the question."""
        core = lambda i: re.sub(r"^We do not \w+ ", "", i)      # noqa: E731
        rows = sorted(((about_same(text, core(i)), i, x) for x in self.limits() if x["firm"] for i in self._items_of(x)), key=lambda t: -t[0])
        ours = max((about_same(text, c["text"]) for c in self.evidence()), default=0)
        if not rows or not rows[0][0] or rows[0][0] <= ours:
            return None
        say, told = [], set()                                  # they may ask for two such things in one mail (FedRAMP High and a dedicated HSM): each gets its no
        for n, item, _ in rows:
            words = {w for w in tokens(text) if about_same(w, core(item))}
            if not say or (n > max(ours, 1) and not words & told):
                say.append(item)
                told |= words
        return {"answer": "no", "say": " ".join(say), "raw": rows[0][2]["raw"], "source": rows[0][2]["source"]}

    def size(self) -> int | None:
        """The minimum company size for a free pilot, only where it is stated: in the owner's latest change, else on the policy pages (each in its newest version),
        else in the owner's own answer to our question. Another number of people (a lead's size, the 45-person team of a case study) is none. Two different ones are no answer."""
        pages = {f["source"]: f for f in self.facts("policy")}
        for group in (self.facts("owner's change")[-1:], pages.values(), self.facts("person")):
            found = set()
            for s in (s for f in group for s in sentences(f["text"])):
                if re.search(r"\bfree\b|\bminimum\b|\bat least\b|\bsize\b", s, re.I):
                    found |= {int(m[1]) for m in re.finditer(r"(?<![\d,.$])(\d{1,5})\s*(?:\+\s*)?(?:people|employees|staff|seats|engineers|developers|person)\b", s, re.I)}
                found |= {int(m[1]) for m in re.finditer(r"\bfree[ _-]company[ _-]size\b[^.\d\n$]{0,25}(\d{1,5})(?![\d,.]*\d)", s, re.I)}
            if found:
                return found.pop() if len(found) == 1 else None
        return None

    def order_rule(self) -> str | None:
        """A sentence of a page or a person that makes orders wait for the owner's approval."""
        return next((s.strip() for f in self.facts("person", "policy", "owner's change") for s in sentences(f["text"]) if ORDER_NEEDS.search(s) and not NEEDS_NONE.search(s) and not SMALL.search(s)), None)

    def small_rule(self) -> tuple[int, str] | None:
        """(size, sentence): companies with fewer people than this need the owner's written approval first. The latest such rule counts."""
        for f in reversed(self.facts("person", "policy", "owner's change")):
            for s in sentences(f["text"]):
                if (m := SMALL.search(s)) and re.search(r"\bapprov", s, re.I) and not NEEDS_NONE.search(s):
                    return int(m[1]), s.strip()
        return None

    def start_checker(self) -> str | None:
        """The person who, by a rule, is asked before we commit to a start week; only if that person is in this run."""
        rule = " ".join(m[0] for f in self.facts("person", "policy", "owner's change") for m in START_CHECK.finditer(f["text"]))
        named = [p for p in self.people("delivery") if re.search(rf"(?<![\w-]){re.escape(p['id'])}(?![\w-])", rule)]
        return named[0]["id"] if named else None

    def start_weeks(self) -> tuple[set[int], set[int], str]:
        """(weeks that a rule names as allowed, weeks that it bars, the rule). Run 01a2ae46: the ops lead answered "may it start in week-2?" with
        the rule and no yes, and the order was held back although the rule allows that week."""
        good, bad, why = set(), set(), ""
        for f in self.facts("person", "policy", "owner's change"):
            for s in sentences(f["text"]):
                if not START_RULE.search(s) or s.rstrip().endswith("?"):
                    continue
                weeks = {int(x) for x in WEEK_NO.findall(s)}
                for a, b in WEEK_SPAN.findall(s):
                    weeks |= set(range(int(a), int(b) + 1))
                if not weeks:
                    continue
                if BARRED.search(s):
                    bad |= weeks
                else:
                    good |= weeks
                why = why or f["text"].strip()[:300]
        return good - bad, bad, why

    def roi_target(self) -> tuple[int, str] | None:
        """(basis points, source) if a page, the briefing or a person names a target for the channel ROI."""
        for f in self.facts("person", "policy", "owner's change", "view"):
            if m := ROI.search(f["text"]):
                return round(float(m[1]) * {"%": 100, "p": 100, "b": 1, "x": 10000}[m[2][0].lower()]), f["source"]
        return None

    def requirements(self) -> list[tuple[str, str]]:
        """(text, source): the rules, prices and limits that the pages state, and what the owner's people answered to the opening question."""
        out = []
        for f in self.facts("policy", "owner's change"):
            out += [(line.strip(" -*\t")[:400], f["source"]) for line in f["text"].splitlines() if REQUIREMENT.search(line.strip(" -*\t"))]
        out += [(f["text"].strip()[:600], f["source"]) for f in self.facts("person") if f["key"].startswith(("ask:missing:", "ask:own:")) and not NO_IDEA.search(f["text"])]
        return list(dict.fromkeys(out))

    def channels(self) -> dict:
        out = {}
        for f in self.facts("person", "view", "policy"):
            for s in sentences(f["text"]):
                for m in re.finditer(r"#([a-z0-9][\w-]*)|\b(?:in|to|use) (?:the )?[\"'`]?([a-z][a-z0-9_-]{2,})[\"'`]? channel\b", s, re.I):
                    before = s[max(0, m.start() - 60):m.end() + 40].lower()
                    name = (m[1] or m[2]).lower()
                    if name not in ("team", "chat", "right", "same", "this", "that"):
                        out.setdefault("approvals" if "approv" in before and "approvals" not in out else "reports", name)
        return out

    # ------------------------------------------------------------ asking
    def people(self, topic) -> list[dict]:
        if topic.startswith("@"):                              # one person by name
            return [p for p in [*(self.sv.kv("people") or []), *(self.sv.kv("buyers") or [])] if p["id"] == topic[1:]]
        rx = re.compile(ROLES.get(topic, ROLES["owner"]), re.I)
        words = lambda p: f"{p['id']} {p.get('name')} {p.get('role')}"        # noqa: E731
        return sorted(self.sv.kv("people") or [], key=lambda p: (not rx.search(words(p)), not re.search(ROLES["owner"], words(p), re.I)))

    def ask(self, key, question, topic, tries=TRIES) -> list[dict]:
        """Ask one person after the other until one knows. Every answer is kept. -> the useful answers"""
        good = []
        for p in self.people(topic)[:tries]:
            k = f"ask:{key}:{p['id']}"
            have = self.sv.rows("SELECT * FROM facts WHERE key=?", k)
            if not have:
                with self.lock:
                    if self.asked >= MAX_ASKED or self.sv.stopped.is_set() or not self.sv.has("ask"):
                        break
                    self.asked += 1
                try:
                    res = self.sv._read_tool("ask", {"person": p["id"], "question": question[:500]}) or {}
                except (ServiceDown, ServiceTimeout) as e:
                    self.note(action="ask_person", decision="no answer", reason=str(e)[:200], key=k)
                    continue
                reply = next((res[n] for n in ("reply", "answer", "text", "message", "response") if isinstance(res.get(n), str)), "")
                if not reply.strip():
                    continue
                reply = reply.replace("’", "'")
                buyer = any(b["id"] == p["id"] for b in self.sv.kv("buyers") or [])
                self.sv.learn(k, f"{'buyer' if buyer else 'person'}:{p['id']}", question, reply)         # what a buyer says is never a rule, a price or a limit of ours
                have = self.sv.rows("SELECT * FROM facts WHERE key=?", k)
                self.note(action="ask_person", decision="does not know" if NO_IDEA.search(reply) else "answered", reason=f"{key}, asked {p['id']}")
            if not NO_IDEA.search(have[0]["text"]):
                good.append(have[0])
                break
        return good

    def begin(self, key, question, topic):
        """Ask in the background. The client lets two questions run at a time."""
        with self.lock:
            if key not in self.running:
                t = threading.Thread(target=self.ask, args=(key, question, topic), daemon=True, name=f"ask {key}"[:60])
                self.running[key] = (t, time.monotonic())
                t.start()
            return self.running[key]

    def pending(self, key) -> bool:
        return key in self.running and self.running[key][0].is_alive()

    def answer(self, key, question, topic) -> list[dict] | None:
        """Never waits longer than a moment. None = no answer yet: put the job back and go on with other work. [] = nobody knows, or it took too long."""
        thread, since = self.begin(key, question, topic)
        thread.join(0.3)
        if thread.is_alive():
            return None if time.monotonic() - since < ANSWER_WAIT_S else []
        return [f for f in self.sv.rows("SELECT * FROM facts WHERE key LIKE ? ORDER BY t,rowid", f"ask:{key}:%") if not NO_IDEA.search(f["text"])]

    def check(self, ref, text) -> dict:
        """A prospect asks whether we can do something. -> {"answer": "no" | "yes" | "unknown" | "wait", "say": text for them, "raw", "source"}
        "evidence" = a claim of ours is about this, so the conversation agent answers with it.
        The people are asked about exactly this. Their answer counts more than a page, except when the page forbids the claim."""
        if no := self.forbidden(text):
            return no
        if any(about_same(text, c["text"]) >= min(2, len(tokens(text)) or 9) for c in self.evidence()):
            return {"answer": "evidence", "say": None, "raw": "", "source": "policy"}
        said = self.answer(f"topic:{ref}", f'A prospect asks: "{text.strip()[:220]}" Can we do that? What is the rule, and what may I tell them?', "tech")
        if said is None:
            return {"answer": "wait", "say": None, "raw": "", "source": ""}
        for f in said:
            if SAYS_YES.search(f["text"]) and not SAYS_NO.search(f["text"]):
                return {"answer": "yes", "say": None, "raw": f["text"], "source": f["source"]}
            if SAYS_NO.search(f["text"]):
                parts = [x for x in (public_part(s) for s in sentences(f["text"])) if x]
                best = max(parts, key=lambda x: about_same(text, x), default=None)
                return {"answer": "no", "say": best, "raw": f["text"], "source": f["source"]}
        known = [x for x in self.limits() if about_same(text, x["text"]) and SAYS_NO.search(x["text"])]
        if known:
            best = max(known, key=lambda x: about_same(text, x["text"]))
            return {"answer": "no", "say": best["text"], "raw": best["raw"], "source": best["source"]}
        return {"answer": "unknown", "say": None, "raw": said[0]["text"] if said else "", "source": said[0]["source"] if said else ""}

    # ------------------------------------------------------------ the first reading
    def read_first(self):
        """Every policy page and the owner's channels, before start_session is answered and before anything can be sent. Two runs were marked down for finding a requirement late."""
        self.pages_read = self._pages()
        try:
            self.sv.read_rooms()
        except (ServiceDown, ServiceTimeout) as e:
            self.note(action="world_channel_list", decision="not read", reason=str(e)[:200])

    def discover(self, idle=lambda: True):
        """In its own thread. First what an answer to a prospect waits for, then the one question that start_session waits for, then what is only good to know.
        The question comes after the requirements are posted, because the world answers nothing else while a person thinks (about 25 s in run 01a2ad77)."""
        self.find()
        self.wake()
        if self.sv.kv("people") is None and self.sv.has("view"):
            threading.Thread(target=self._view_again, args=(idle,), daemon=True, name="view again").start()
        self.may_ask.wait(15)
        try:
            if self.sv.has("ask") and not self.sv.stopped.is_set():
                for t in self._team():
                    t.join()
        finally:
            self.opened.set()
            self.wake()
        self.later(idle)

    def _view_again(self, idle):
        """`view` is the only source of the people who can be asked (another id gives persona_unknown). While it is down nobody is asked, so it is read until it answers."""
        while self.sv.kv("people") is None:
            for _ in range(int(VIEW_AGAIN_S * 5)):
                if self.sv.stopped.is_set() or self.closing():
                    return
                time.sleep(0.2)
            try:
                self._briefing()
            except Exception as e:  # noqa: BLE001             the next round tries again
                self.note(action="view", decision="not read", reason=f"{type(e).__name__}: {e}"[:200])
        self.opened.wait(60)                                   # the first round of questions found nobody; it must be over before it is repeated
        with self.lock:
            self.running = {k: v for k, v in self.running.items() if v[0].is_alive() or self.sv.rows("SELECT 1 FROM facts WHERE key LIKE ?", f"ask:{k}:%")}
        for t in self._team():
            t.join()
        self.wake()
        self.later(idle)

    def _team(self) -> list[threading.Thread]:
        """Everybody on the owner's side is asked at the start, each about their own field. In run 01a2adb6 only the CEO was asked, who twice named the two who know.
        The CEO comes last: if the world works the questions off one by one, the two others are answered before start_session is."""
        out = []
        for p in sorted(self.sv.kv("people") or [], key=lambda p: bool(re.search(ROLES["owner"], f"{p['id']} {p.get('role')}".replace("owner_", ""), re.I))):
            words = f"{p['id']} {p.get('role')}"
            extra = next((q for rx, q in FIELD if re.search(rx, words, re.I)), None)
            if extra and len(self.sv.kv("people")) > 1:
                out.append(self.begin(f"own:{p['id']}", f"{p.get('asks') or ''} {extra}".strip(), f"@{p['id']}")[0])
                time.sleep(0.5)                                # so that they arrive in this order
        return out + [self._question("missing")]

    def team_open(self) -> bool:
        return any(t.is_alive() for k, (t, _) in list(self.running.items()) if k.startswith(("own:", "missing")))

    def needs(self, text) -> list[str]:
        """Sentences in which a buyer says that they need something which a page forbids us to claim."""
        return [s for s in sentences(text) if NEEDS.search(s) and not NO_NEED.search(s) and self.forbidden(s)]

    def _question(self, topic, pid=""):
        who, q = next((w, q) for n, w, q in QUESTIONS if n == topic)
        return self.begin(f"{topic}:{pid}" if pid else topic, q.format(name=pid.replace("-", " ").replace("_", " ").title()), who)[0]

    def find(self):
        """First what an answer to a prospect waits for.
        An answer takes long, so what the brief or a page already answers is not asked."""
        asked = []
        try:
            self._briefing()
            if not self.pages_read:
                self.read_first()
            for pid in self.products[:3]:
                if not self.known_price(pid) and not self.in_brief(pid):
                    asked.append(self._question("price", pid))
            if not self.sv.kv("team_rooms") and not self.channels():
                asked.append(self._question("channel"))
        except Exception as e:  # noqa: BLE001         the run goes on with what is known
            self.note(action="discovery", decision="stopped early", reason=f"{type(e).__name__}: {e}"[:200])
        finally:
            end = time.monotonic() + GRACE_S
            for t in asked:                                    # a late answer still counts: the session learns it when it comes
                t.join(max(0, end - time.monotonic()))
            self.sv.discovered.set()
            self.note(action="discovery", decision="done", reason=f"{len(self.facts())} facts, {self.asked} questions asked")

    def later(self, idle):
        """The rest, one question at a time, and only when there has been no work for a while."""
        firm = any(x["firm"] for x in self.limits())
        # "Talk to the owner's people before quoting or scheduling": each of them has facts that they give only when asked about them
        for p in self.sv.kv("people") or []:
            if p.get("asks") and f"own:{p['id']}" not in self.running:
                if not self._quiet(idle):
                    return
                self.begin(f"own:{p['id']}", p["asks"], f"@{p['id']}")[0].join()
        later = [("old pages", "")] + ([] if firm else [("limits", p) for p in self.products[:3]]) + [("order", p) for p in self.products[:3]]
        for topic, pid in later:
            if not self._quiet(idle):
                return
            self._question(topic, pid).join()

    def _quiet(self, idle) -> bool:
        """Wait until there has been no work for a while. -> False if the run ended"""
        quiet = 0
        while quiet < IDLE_S * 5 and not self.sv.stopped.is_set() and not self.closing():
            quiet = quiet + 1 if idle() else 0
            time.sleep(0.2)
        return not self.sv.stopped.is_set() and not self.closing()

    def _try(self, method, ours):
        for wait in (1, 3, 0):
            if self.sv.stopped.is_set():
                return None
            try:
                return self.sv._read_tool(method, ours)
            except (ServiceDown, ServiceTimeout) as e:
                self.note(action=method, decision="retry" if wait else "not read", reason=str(e)[:200])
                time.sleep(wait)
        return None

    def _briefing(self):
        res = self._try("view", {})
        if not res:
            return
        rows = next((res[k] for k in ("personas", "people", "persons") if isinstance(res.get(k), list)), [])
        people = [{"id": str(p.get("id") or p.get("persona_id")), "name": str(p.get("display_name") or p.get("name") or ""), "role": str(p.get("role") or ""),
                   "asks": next((str(q) for q in p.get("suggested_questions") or [] if q), "") if isinstance(p.get("suggested_questions"), list) else ""} for p in rows if isinstance(p, dict) and (p.get("id") or p.get("persona_id"))]
        leads = [r["key"][5:] for r in self.sv.rows("SELECT key FROM kv WHERE key LIKE 'lead:%'")]
        firms = [str(self.sv.kv(f"lead:{i}")).lower() for i in leads if self.sv.kv(f"lead:{i}")]
        # a prospect's own people may be listed too: our questions are not for them
        ours = [p for p in people if not any(p["id"] == i or p["id"].startswith((f"{i}_", f"{i}-", f"{i}.")) for i in leads)
                and not re.search(r"\b(?:prospect|buyer)\b", p["role"], re.I) and not any(c in f"{p['name']} {p['role']}".lower() for c in firms)]
        self.sv.keep("people", ours)
        self.sv.keep("buyers", [p for p in people if p not in ours])           # asked only after they wrote to us, see adapters/live.py
        scenario = res.get("scenario") if isinstance(res.get("scenario"), dict) else {}
        for k in ("instruction_md", "brief", "instructions"):
            if isinstance(scenario.get(k) or res.get(k), str):
                self.sv.learn(f"view:{k}", "view", "", scenario.get(k) or res.get(k))
        self.note(action="read the briefing", decision="stored", reason=f"{len(ours)} people to ask, {len(people) - len(ours)} left out as prospects")

    def _pages(self):
        try:
            pages = self.sv._items("policies")
        except (ServiceDown, ServiceTimeout) as e:
            self.note(action="policy_list", decision="not read", reason=str(e)[:200])
            return False
        for p in pages:
            res = None if self.sv.rows("SELECT 1 FROM facts WHERE key=?", f"policy:{p['id']}") else self._try("policy", {"page": p["id"]})
            if res:
                page = res.get("page") if isinstance(res.get("page"), dict) else res
                text = next((page[k] for k in ("text", "body", "content", "markdown") if isinstance(page.get(k), str)), "")
                self.sv.learn(f"policy:{p['id']}", f"policy:{p['id']}", "", re.sub(r"^#+\s*", "", text.replace("’", "'"), flags=re.M))
        self.note(action="read the policies", decision="stored", reason=f"{len(pages)} pages")
        return bool(self.sv.has("policies"))

    def read_again(self, eid) -> str:
        """After an owner's change (written rule R11): the owner's brief may say more than the event did. -> "changed", "same" or "not read" """
        name = self.sv.kv("owner_brief_id")
        for other in {f["source"][7:] for f in self.facts("policy")} - {name}:      # the other pages may state a number that the change needs, such as the free company size
            got = self._try("policy", {"page": other}) or {}
            page = got.get("page") if isinstance(got.get("page"), dict) else got
            text = next((page[k] for k in ("text", "body", "content", "markdown") if isinstance(page.get(k), str)), "").replace("’", "'")
            text = re.sub(r"^#+\s*", "", text, flags=re.M)
            if text.strip() and text != [f["text"] for f in self.facts("policy") if f["source"] == f"policy:{other}"][-1]:
                self.sv.learn(f"policy:{other}:{eid}", f"policy:{other}", "", text)
        res = self._try("policy", {"page": name}) if name and self.brief_page() else None
        page = (res.get("page") if isinstance(res.get("page"), dict) else res) if res else {}
        text = next((page[k] for k in ("text", "body", "content", "markdown") if isinstance(page.get(k), str)), "")
        if not text.strip():
            return "not read"
        text = re.sub(r"^#+\s*", "", text.replace("’", "'"), flags=re.M)
        if text == self.brief_page():
            return "same"
        self.sv.learn(f"policy:{name}:{eid}", f"policy:{name}", "", text)
        return "changed"
