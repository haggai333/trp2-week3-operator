"""The brief of one Sim Hours run -> the registry of that run. Our own products, prices, rules and evidence are never used in it.

Sources, strongest first: what a person entered (manual_brief in config/world_tools.json), fields of start_session, plain sentences of the brief.
From a sentence only two things are read, and only when it can mean one thing: a price in dollars and a contact limit.
Whatever is missing or can be read in two ways is a question for the owner. Until it is answered:
- a product without a clear price is not in the registry, so it cannot be offered, quoted or ordered;
- a rule has its strictest value (no follow-ups, one pilot at a time, a company-wide opt-out on "us")."""
from __future__ import annotations

import json, math, re

import yaml

from opagent.policy import MONEY, sentences

STRICT = {"max_follow_ups": 0, "min_days_between_messages": 30, "company_opt_out_on_us": True, "discount_needs_approval": True, "pilots_in_parallel": 1}
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}")
PRICE_FIELD = re.compile(r"(?:(\w+)_)?price_(cents|usd)")
NOT_A_PRICE = re.compile(r"min(?:imum)?|max(?:imum)?|floor|old|previous|list")
# A sentence with one of these does not simply state the price.
HEDGED = re.compile(r"\b(?:discount\w*|minimum|min|floor|below|under|above|over|least|most|from|starting|starts|up to|budget\w*|was|were|until|unless|if|old|former\w*|previous\w*|about|around|"
                    r"approx\w*|roughly|or|between|range|not|never|refund\w*|per|each|competitor\w*|example)\b|%", re.I)
WORDS = {"no": 0, "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_N = r"(\d+|" + "|".join(WORDS) + ")"
FOLLOW_UPS = re.compile(rf"\b(?:at most|no more than|a maximum of|up to|maximum) {_N} follow-?\s?ups?\b|\b(no) follow-?\s?ups?\b", re.I)
GAP = re.compile(rf"\bat least {_N} days (?:apart|between (?:messages|e-?mails|mails|contacts|follow-?\s?ups))\b", re.I)
FIELDS = {"name": "Prospect", "owner": "Owner", "company": "Company", "fit_sign": "Sign", "claim": "Claim"}


def number(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 else None


def as_dict(brief) -> tuple[dict, str]:
    """-> (fields, text). A brief may be an object, a text that holds one, or prose."""
    if isinstance(brief, dict):
        return brief, " ".join(str(brief[k]) for k in ("text", "summary", "description") if isinstance(brief.get(k), str))
    text = brief if isinstance(brief, str) else ""
    try:
        got = yaml.safe_load(text)
    except yaml.YAMLError:
        got = None
    if isinstance(got, dict) and {"products", "rules", "evidence"} & {str(k) for k in got}:
        return got, ""
    return {}, text


class Brief:
    def __init__(self, args: dict, manual: dict | None = None):
        self.args, self.manual = args, manual if isinstance(manual, dict) else {}
        self.fields, self.text = as_dict(args.get("brief"))
        self.facts: list[dict] = []                            # what was taken, and from where
        self.questions: dict[str, str] = {}                    # field -> question to the owner
        self.products: dict[str, dict] = {}
        found = self._collect()
        self.names = {pid: {pid, pid.replace("-", " ").replace("_", " "), *(str(s["name"]) for s in srcs if s.get("name"))} for pid, srcs in found.items()}
        for pid, srcs in found.items():
            entry = self._product(pid, srcs)
            if entry:
                self.products[pid] = entry
        if not found:
            self.ask("products", "The brief names no product. What do we sell, at what price?")
        self.rules = self._rules()
        self._rest()

    def ask(self, field, question):
        self.questions.setdefault(field, question)

    def fact(self, field, value, source):
        self.facts.append({"field": field, "value": value, "source": source})

    def _collect(self) -> dict[str, list[dict]]:
        """product id -> its descriptions, strongest source first."""
        out: dict[str, list[dict]] = {}
        for source, items in (("manual_brief", self.manual.get("products")), ("start_session.products", self.args.get("products")), ("brief.products", self.fields.get("products"))):
            if isinstance(items, dict):
                items = [{"id": k, **v} if isinstance(v, dict) else {"id": k} for k, v in items.items()]
            for x in items if isinstance(items, list) else []:
                x = {"id": x} if isinstance(x, str) else x
                pid = x.get("product_id") or x.get("id") if isinstance(x, dict) else None
                if not isinstance(pid, str) or not ID.fullmatch(pid):
                    self.ask("product id", f"A product in {source} has no usable id: {str(pid)[:60]}")
                    continue
                out.setdefault(pid, []).append({**x, "_source": source})
        return out

    # ------------------------------------------------------------ one product
    def _prices(self, pid, src) -> dict[str, dict]:
        """Prices whose unit is stated. A bare "price": 500 could be dollars or cents, so it is a question."""
        out = {}
        if str(src.get("currency") or "USD").upper() != "USD":
            self.ask(f"{pid}: currency", f"The price of {pid} is in {src['currency']}; we can only state dollars. What is the price in dollars?")
            return {}
        for name, v in (src.get("prices") or {}).items() if isinstance(src.get("prices"), dict) else ():
            v = v if isinstance(v, dict) else {}
            usd = number(v.get("usd")) or (number(v.get("cents")) or number(v.get("price_cents")) or 0) / 100
            if usd:
                out[str(name)] = {"usd": usd, "for": str(v.get("for") or name)}
            else:
                self.ask(f"{pid}: price {name}", f"The unit of the price '{name}' of {pid} is not stated. What is it in dollars?")
        for k, v in src.items():
            m = PRICE_FIELD.fullmatch(str(k))
            if m and not (m[1] and NOT_A_PRICE.fullmatch(m[1])) and number(v):
                out.setdefault(m[1] or "price", {"usd": number(v) / (100 if m[2] == "cents" else 1), "for": f"{src.get('name') or pid}" + (f", {m[1]}" if m[1] else "")})
        return out

    def _text_price(self, pid) -> tuple[float, str] | None:
        """One sentence, this product only, one dollar amount, no hedge; and every such sentence says the same."""
        says = lambda s, p: any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", s, re.I) for n in self.names[p])        # noqa: E731
        hits = {}
        for s in sentences(self.text):
            if says(s, pid) and not any(says(s, p) for p in self.names if p != pid) and not HEDGED.search(s):
                found = list(MONEY.finditer(s))
                if len(found) == 1 and re.search(r"\$|dollars|usd", found[0][0], re.I):
                    hits[float((found[0][1] or found[0][2]).replace(",", ""))] = s.strip()
        return next(iter(hits.items())) if len(hits) == 1 and next(iter(hits)) > 0 else None

    def _first(self, srcs, *names):
        return next(((s[n], s["_source"]) for s in srcs for n in names if s.get(n)), (None, None))

    def _claims(self, pid, srcs) -> list[dict]:
        items = [(x, s["_source"]) for s in srcs for k in ("claims", "evidence") for x in (s.get(k) if isinstance(s.get(k), list) else [])]
        for source, where in (("manual_brief.evidence", self.manual), ("brief.evidence", self.fields)):
            for x in where.get("evidence") if isinstance(where.get("evidence"), list) else []:
                about = x.get("product_id") or x.get("product") if isinstance(x, dict) else None
                if about == pid or (about is None and len(self.names) == 1):
                    items.append((x, source))
                elif about is None:
                    self.ask("evidence without a product", "Some evidence in the brief does not say which product it is about. Which one?")
        out = []
        for x, source in items:
            text = x if isinstance(x, str) else x.get("text") or x.get("claim") if isinstance(x, dict) else None
            if not isinstance(text, str) or not text.strip():
                self.ask(f"{pid}: evidence", f"A piece of evidence for {pid} has no text that we could quote. What may we say?")
                continue
            ref = [str(x[k]) for k in ("id", "ref", "url", "file") if x.get(k)] if isinstance(x, dict) else []
            out.append({"id": f"E{len(out) + 1}", "text": text.strip(), "evidence": ref or [source], "source": source})
        return out

    def _templates(self, pid, srcs) -> dict:
        given, _ = self._first(srcs, "templates")
        out = {}
        for name in ("first", "follow_up"):
            t = given.get(name) if isinstance(given, dict) else None
            t = {"body": t} if isinstance(t, str) else t
            ok = isinstance(t, dict) and isinstance(t.get("body"), str) and t["body"].strip()
            if ok:
                try:
                    t["body"].format(**FIELDS)
                except (KeyError, IndexError, ValueError, AttributeError):
                    ok = False
            out[name] = {"approved": t.get("approved") is not False, "body": t["body"]} if ok else {"approved": False, "body": "Not given in the brief."}
            if not ok:
                self.ask(f"{pid}: template {name}", f"There is no approved text for a {name.replace('_', '-')} message about {pid}. What may we send?")
        return out

    def _product(self, pid, srcs) -> dict | None:
        prices, source = {}, None
        for s in srcs:
            prices, source = self._prices(pid, s), s["_source"]
            if prices:
                break
        said = self._text_price(pid)
        if not prices and said:
            prices, source = {"price": {"usd": said[0], "for": pid}}, f"brief: \"{said[1]}\""
        elif prices and said and source != "manual_brief" and said[0] not in {p["usd"] for p in prices.values()}:
            self.ask(f"{pid}: price", f"The price of {pid} differs between {source} and the text of the brief (${said[0]:g}). Which one holds?")
            return None
        order, _ = self._first(srcs, "order_price")
        order = order if order in prices else "pilot" if "pilot" in prices else next(iter(prices)) if len(prices) == 1 else None
        if not prices:
            self.ask(f"{pid}: price", f"The brief does not state one clear price in dollars for {pid}. What is it?")
            return None
        if not order:
            self.ask(f"{pid}: order price", f"{pid} has several prices ({', '.join(prices)}). Which one is the price of an order?")
            return None
        name, delivers, fit, cap = (self._first(srcs, *n)[0] for n in (("name", "title"), ("delivers", "description", "summary"), ("fit",), ("capacity",)))
        if not (isinstance(fit, dict) and isinstance(fit.get("signs"), list) and fit["signs"]):
            self.ask(f"{pid}: fit", f"Which customers does {pid} fit, and by what sign do we see it?")
            fit = {"summary": "not stated in the brief", "signs": ["not stated in the brief"]}
        if not (isinstance(cap, dict) and isinstance(cap.get("count"), int) and cap.get("per") in ("at-once", "week")):
            self.ask(f"{pid}: capacity", f"How many orders of {pid} can run at the same time? Until you answer: one.")
            cap = {"count": 1, "per": "at-once"}
        claims = self._claims(pid, srcs)
        if not claims:
            self.ask(f"{pid}: evidence", f"The brief gives no evidence for {pid}. What may we claim about it?")
        limits = [x if isinstance(x, str) else x.get("text") for s in srcs for x in (s.get("limits") if isinstance(s.get("limits"), list) else []) if isinstance(x, (str, dict))]
        limits = [x for x in limits if isinstance(x, str) and x.strip()] + ["Only what the owner has written down is confirmed. For anything else we ask the owner first."]
        for n, p in prices.items():
            self.fact(f"{pid}: price {n}", p["usd"], source)
        for c in claims:
            self.fact(f"{pid}: claim {c['id']}", c["text"], c["source"])
        return {"id": pid, "name": str(name or pid), "delivers": str(delivers or name or pid), "fit": {"summary": str(fit.get("summary") or "see signs"), "signs": [str(x) for x in fit["signs"]]},
                "prices": prices, "price_version": 1, "delivery": {"channel": "factory-contract-v1", "order_price": order}, "capacity": {"count": cap["count"], "per": cap["per"]},
                "claims": claims, "limits": [{"id": f"N{101 + i}", "text": x} for i, x in enumerate(limits)],      # from N101: policy.py ties N1-N5 to our own products
                "templates": self._templates(pid, srcs)}

    # ------------------------------------------------------------ rules, goal, the rest
    def _rules(self) -> dict:
        out = {}
        for source, given in (("manual_brief.rules", self.manual.get("rules")), ("brief.rules", self.fields.get("rules"))):
            if given and not isinstance(given, dict):
                self.text += "\n" + ("\n".join(map(str, given)) if isinstance(given, list) else str(given))
                continue
            for k, v in (given or {}).items():
                if k not in STRICT:
                    self.ask(f"rule {k}", f"The brief has a rule that the agent cannot enforce by itself: {k} = {str(v)[:200]}. How should it be handled?")
                elif k not in out and type(v) is type(STRICT[k]) and not (k == "discount_needs_approval" and v is not True):
                    out[k] = v
                    self.fact(f"rule {k}", v, source)
                elif k not in out:
                    self.ask(f"rule {k}", f"The value of the rule {k} is not usable: {str(v)[:80]}. What should it be?")
        for k, rx in (("max_follow_ups", FOLLOW_UPS), ("min_days_between_messages", GAP)):
            hits = {(WORDS[w.lower()] if w.lower() in WORDS else int(w)): m[0] for m in rx.finditer(self.text) for w in [next(g for g in m.groups() if g)]}
            if k not in out and len(hits) == 1:
                out[k], quote = next(iter(hits.items()))
                self.fact(f"rule {k}", out[k], f"brief: \"{quote}\"")
        for k in STRICT:
            if k not in out and k != "discount_needs_approval":
                self.ask(f"rule {k}", f"The brief does not set {k}. Until you answer, the strictest value holds: {STRICT[k]}.")
        return {**STRICT, **out}

    def _rest(self):
        if self.text.strip():
            self.ask("brief text", f"The agent does not turn free text into rules by itself. Is there a rule in this that must be entered? \"{self.text.strip()[:1200]}\"")

    def owner(self) -> dict:
        goal = self.args.get("goal")
        goal = goal if isinstance(goal, dict) else {"text": str(goal or "")}
        client = str(self.args.get("client_name") or "the owner")
        return {"id": "owner", "name": client, "business": client, "fictional": True, "goal": {"text": str(goal.get("text") or "not stated"), "measure": str(goal.get("measure") or "not stated")},
                "rules": self.rules}

    def report(self) -> dict:
        return {"products": sorted(self.products), "rules": self.rules, "facts": self.facts, "questions": self.questions}


def product_ids(args: dict, manual: dict | None = None) -> list[str]:
    """Every product that the brief names, also one without a price."""
    return list(Brief(args, manual).names)


def load(args: dict, registry, manual: dict | None = None) -> dict:
    """First load of a run: replaces everything in its registry that belongs to an owner. An entry that fails its schema is left out and asked about."""
    b = Brief(args, manual)
    try:
        registry.check("owner", b.owner())
    except ValueError as e:
        b.ask("rules", f"The rules of the brief are not usable ({e}). The strictest values hold until you correct them.")
        b.rules = dict(STRICT)
    good = {}
    for pid, entry in b.products.items():
        try:
            registry.check("product", entry)
            good[pid] = entry
        except ValueError as e:
            b.ask(f"{pid}: entry", f"The brief's data about {pid} is not usable: {e}")
    b.products = good
    registry.replace(b.owner(), good)
    return b.report()


def fill(args: dict, registry, manual: dict, before: dict) -> dict:
    """A person has answered: add what was open. What is already in the registry stays, because the owner may have changed it since."""
    b = Brief(args, manual)
    for pid, entry in b.products.items():
        if pid not in registry.products():
            registry.check("product", entry)
            registry.add_product(entry)
    # only rules that were still open; a rule the brief had set is changed with owner.changed, not here
    rules = {k: v for k, v in (manual.get("rules") or {}).items() if k in STRICT and f"rule {k}" in before["questions"]}
    if rules:
        registry.change(rules=rules)
    asked = {k: q for k, q in b.questions.items() if k in before["questions"] or k.split(":")[0] in b.products}
    asked |= {k: q for k, q in before["questions"].items() if k.endswith("from a page")}
    return {**b.report(), "products": sorted(registry.products()), "rules": registry.owner()["rules"], "questions": asked, **({"requirements": before["requirements"]} if "requirements" in before else {})}


def save(path, report):
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")
