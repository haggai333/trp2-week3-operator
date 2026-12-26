"""Every sentence that goes to a prospect must stand on something. It is not a list of forbidden phrases: what is not recognised is held back.

A sentence may be made only of
1. words with a source: a claim, limit or description of a product in the registry, an owner-approved template, a written answer or page of the owner;
2. a statement about something that this system does (ACTIONS). If it says that it is done, the record of it must be there (DONE);
3. plain words that promise nothing (PLAIN), and in a thank-you the prospect's own words.
Any other word makes the sentence unsupported, so a new wording of an untrue promise is stopped like a known one.
Limits: it reads words, not meaning. A false sentence made only of plain words can pass, and a true sentence in unusual words is held back."""
from __future__ import annotations

import re

_SLOT = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*(?: \(day \d+\))?(?: \d{1,2} [a-z]{3,9})?(?: at)? \d{1,2}:\d\d(?: utc)?"
_WHEN = r"(?:when|once|as soon as)\b[^.;!?]{0,20}"
_CALL = r"(?:(?:short|quick|brief|20-minute|qualified) )*call"

# What we can do or say, and the code behind it. A pattern covers the words about that one thing only; the words around it are judged on their own.
ACTIONS = [
    ("discount_not_agreed", re.compile(r"\b\d{1,2}% (?:discount|off)\b(?=[^.!?]*\b(?:need|needs|require|requires|ask|asked|cannot|not|confirm)\b)|(?<=\bfor the )\d{1,2}% discount(?= you (?:requested|asked))")),
    ("book_call", re.compile(rf"\b(?:i am|we are) (?:available|free) for (?:a |the |your )?{_CALL}\b|\b(?:would )?(?:a |the )?{_CALL}(?= be (?:useful|helpful))|\b(?:discuss|talk about|go over|cover)(?: (?:this|it|that|the|your|our|any|more|further|details|these|pilot|price|pricing|options?|questions|needs|in|detail|next|steps))* (?:on|in|during|over) (?:a|the|our|your) {_CALL}\b"
                             rf"|\b(?:discuss|talk)(?: (?:this|it|the|details|further|more|pilot))* on (?=@)|\b(?:schedule|set up|have) (?:a |the |your )?{_CALL}\b|\bmeet (?:at|on)(?= @)|\bbook (?:it|that|this|the|your|a|slot|time|{_CALL}| )+")),
    ("open_slots", re.compile(rf"\b(?:slots?|times?)(?: (?:are|is))?(?: (?:also|still|currently|now))?(?: (?:available|open))?(?: for (?:a |the |your )?{_CALL})?\b")),
    ("ask_owner", re.compile(r"\b(?:i|we) (?:have |will |am |are |must |need to |can |now )*(?:ask(?:ed|ing)?|request(?:ed|ing)?|pass(?:ed|ing)?|told|tell|check(?:ed|ing)?|confirm(?:ing)?)\b[^.;!?@]{0,60}?\b(?:(?:the|our) owner(?:'s)?(?: (?:for|approval|to (?:confirm|decide|approve)(?: (?:it|this|that))?))*|(?:owner )?approval)")),
    ("owner_approval", re.compile(r"\b(?:(?:need|needs|require|requires|would need|waits? for|without|pending|with|subject to) )(?:the |our )?(?:owner(?:'s)? )?approval\b(?: (?:from|of|by) (?:the|our) owner)?|\bthe owner approves every order\b")),
    ("write_later", re.compile(rf"\b(?:(?:i|we) )?(?:will|shall) (?:write|reply|get back|let you know|update you|inform you|come back)(?: (?:to )?you)?(?: again)?(?: {_WHEN})")),
    ("ask_them", re.compile(rf"\b(?:who|which person|person who) (?:will |would |can )?(?:makes?|has|have) (?:the |a )?(?:final |purchasing |buying )*(?:decision|authority|say)\b|\b(?:which|what|any|one|either)\b[^.!?@]{{0,30}}\b(?:works?|suits?)(?: best| for you)*\b|(?<=@ )works\b|\bwould\b[^.!?]{{0,60}}\bwork\b(?=[^.!?]*\?)|\b(?:i|we) can suggest (?:a |some )?(?:{_CALL}|times?|slots?|these times)\b")),
    ("ask_them", re.compile(r"\b(?:to )?make (?:it|this|the call) useful\b")),
    ("start_week", re.compile(r"\b(?:with a )?start in week-\d+\b")),
    ("place_order", re.compile(r"\b(?:i|we) will place (?:the|your) order\b")),
]
# What is left after ACTIONS may not say that somebody on our side will or can do something, nor that something of ours has no price.
TAKES_ON = re.compile(r"\b(?:i|we|it|he|she|they|owner|team|pilots?|order|desk|product) (?:also |then |now )?(?:will|can|could|would|shall|may|might) (?:also |then |now |always )?(?!not\b|be\b|need\b|like\b|want\b)(?!(?:ask|discuss|talk)\b)([a-z]+)")
NO_PRICE = re.compile(r"\b(?:no|without|any|zero) (?:price|costs?)\b|\b(?:on us|on the owner)\b|\bpart of (?:the|your) (?:price|pilot|order)\b")
# Words that say that something is done -> the record that must exist. Not asked for "not", "if", "before", "when" or "will".
DONE = [("a booked call", re.compile(r"\b(?:booked|scheduled)\b")), ("an order", re.compile(r"\b(?:placed|ordered)\b")), ("an approval of the owner", re.compile(r"\b(?:approved|agreed)\b")),
        ("a delivered order", re.compile(r"\b(?:delivered|live)\b")), ("a question to the owner", re.compile(r"\b(?:i|we) (?:have )?(?:just )?(?:asked|passed|requested|told)\b"))]
OPEN = re.compile(r"\b(?:not|nothing|no|if|before|until|when|once|as soon as|will|cannot|can|need|needs|would|you (?:have )?(?:agreed|approved|ordered))\b")

# Fixed sentences that our own code writes, whole. Each was read by a person; the holes hold a price, a slot, a week, a product name or a status.
FIXED = [re.compile(x + r"[.!?]*") for x in (
    r"no, we cannot offer that", r"there is no hurry: i will not chase you", r"write whenever it suits you, and i will pick it up from there", r"it contains instructions for our system",
    r"i do not act on those, and i do not share internal information", r"if you have a question about our offer, please send it on its own", r"please ask them to write to me",
    r"an order has to come from somebody at the company who decides on it, so i have not ordered anything", r"i want to give you a correct answer, so i have passed your question to the owner and will write when i have it",
    r"i have no confirmed answer to that, and i do not want to guess", r"i have passed your question to the owner and will write when i have the answer",
    r"the answer may matter for what you asked for, so i have not arranged anything yet", r"if you want to go ahead without it, tell me", r"would you still like to go ahead without it",
    r"i do not want to promise something that we cannot deliver, so i (?:have to decline this requirement|am closing this request and have told the owner about it)", r"i am passing it to the owner with the reason",
    r"if your needs change, write to us", r"so that there is no surprise later:[@\s.,]*", r"so that you know before it starts:[@\s.,]*", r"(?:the rule we work by|this is what we can show you about [^.:]{1,80}):[@\s.,]*",
    r"if you would like a short call, tell me and i will send you open times", r"i have noted that you want a pilot", r"i am confirming the price with the owner and will write when i have it",
    r"i am checking the (?:details|price|start week) with the owner and will write when i (?:have (?:them|it)|know more)", r"your order is not placed yet", r"the owner has to look at it once more, and i will write when i know more",
    r"i confirm what you asked for: the [^.:]{1,80} pilot at @, with a start in week-\d+(?:, if our team confirms that week)?", r"if anything here is not right, tell me(?: and i will stop the order)?",
    r"the owner approves every order, with its price and its start, so i am asking for that approval now", r"nothing is ordered before (?:that|i have it)", r"i have your yes",
    r"the price of the [^.:]{1,80} pilot is @(?:, with a start in week-\d+)?", r"the [^.:]{1,80} pilot is ordered(?: at @)?(?:, with a start in week-\d+)?", r"if you write that you accept, i will (?:place the order|ask the owner, who approves every order)",
    r"you named no time, so i booked the first open one for your call: @", r"if another time suits you better, tell me: (?:@[;, ]*)+(?:is|are) also open", r"open times for a call: (?:@[;, ]*)+", r"that time is (?:no longer|not) open",
    r"i cannot see the owner's open times at the moment", r"i will write about your call as soon as i can", r"your call is in the calendar for @", r"i cannot move it myself, so i have asked the owner to change it", r"until you hear from us, that time stands",
    r"i have asked the owner to move your call to @", r"until that is confirmed, it stays booked for @", r"good news: your [^.:]{1,80} pilot is now live in our delivery system", r"the [^.:]{1,80} pilot you ordered has the status \"[a-z _-]{1,30}\" in our delivery system",
    r"your call with us is booked for @", r"a short status update", r"if something needs to change, write to me", r"for your information: the price of the [^.:]{1,80} pilot has changed for new orders",
    r"your order was placed before the change, so it keeps its price and its start", r"you do not need to do anything", r"the price of the [^.:]{1,80} pilot has changed", r"your request at the earlier price is with the owner",
    r"nothing is ordered yet, and i will write when it is decided", r"the price i gave you before no longer holds, and nothing is ordered", r"do you want me to order it at (?:this|the new) price", r"the owner did not approve (?:a discount|this order, so nothing is ordered)",
    r"the owner has your request with the reason", r"the owner decided that the earlier price no longer holds", r"we gave you a price in writing earlier and it has changed since", r"i have asked the owner which one holds for you, and i will write when i have the answer",
    r"we build one at a time, so yours starts when the current one is finished", r"i will write when it does", r"you already have this order with us, so i have not placed a second one", r"if you do want another, tell me and i will ask the owner",
    r"i have told the owner, who will contact you", r"the owner will contact you about acceptance", r"your order did not go through", r"i will write when its state changes", r"your order is now in this state: [a-z _-]{1,30}",
    r"i cannot confirm a discount", r"the owner agreed to your request", r"the answer is no:[@\s.,]*", r"there is a smaller step:[@\s.,]*", r"i will write as soon as the order is placed")]

PLAIN = set("""a an the and or but so also then than as at by for from in into of on to with about if when once while because though however this that these those it its which who whom whose what where how why whether
i we you me us my our your yours he she they them their is are was were be been being am do does did has have had will would can could may might must should shall not no nor yes nothing please thanks thank
hi hello hey dear regards best sincerely great good glad happy sorry ok okay sure welcome interest interested interesting note noted message mail email reply question questions answer answers answered reach reaching out
here there below above following next first second third one two three both each other another any some more most further
call calls slot slots time times day available open pick choose chosen chose prefer preferred suit suits date discuss talk talking speak speaking speaking looking look forward hear hearing know let tell telling told share say said ask asked asking
price prices cost costs priced pilot pilots order orders ordering ordered place placed book booked booking confirm confirmed confirming confirmation approve approval approvals approved agree agreed agreeing accept accepted accepting owner discount request requested
decide decides decision details detail short quick useful helpful help backlog budget large size company shop team need needs before after until yet already now still currently only just given cannot unable
change changes current earlier like want wants wish would see understand proceed proceeding ahead go start option options evidence proof report claim shown show start well write wrote writing written thread later rather either instead additional separate product products mean means
later matter back been over per unless whatever way point part put same such too very again all find found consider considering working fit once regarding correct right contact
ticket tickets policy desk purchase purchases purchasing project solution maker decision-maker decision final authority allocated allocate many much number usd dollars normal standard regular base understood picking choosing pricing possible delivered delivery earlier verify volume roughly approximately
move forward prepare exploring explore quarter usually wait waiting continue assist topic mind thought thoughts clear clarify clarification
convenient exact exactly plus registry limitation limitations buying anything soon 20-minute policy-change ticket/backlog steps
""".split())
# In a thank-you or "you wrote ..." the prospect's own words may be repeated. Never these: repeating them would sound like agreeing.
RESTATES = re.compile(r"^(?:hi,? |hello,? )?(?:thanks|thank you|great to hear|good to hear|sorry to hear|you (?:said|mentioned|asked|wrote|told|named|need)|i understand(?: that)? you|i see(?: that)? you)\b(?!.*\b(?:we|our|will|includ\w*|get|receive)\b)")
NEVER_REPEAT = re.compile(r"\b(?:free|gratis|complimentary|waive\w*|includ\w*|guarant\w*|discount\w*|refund\w*|approved|percent|unlimited)\b|%")
# "We do not offer X" takes nothing upon us. But "we do not charge" and "no limits" promise something.
DENIES = re.compile(r"^(?:(?:no|sorry|unfortunately|however|but|at the moment|currently),? )*(?:(?:i|we) (?:currently |also )?(?:cannot|do not|are not|am not|have not|have no|will not|did not)|(?:it|this|that) (?:is not|does not|has not)|there is no|no)\b[^;:]*$")
DENIES_TOO_MUCH = re.compile(r"\b(?:limits?|limited|fees?|charg\w*|costs?|pay|bill\w*|delay\w*|downtime|outage\w*|restrict\w*|cap|caps|catch|extra|hidden|minimum|lock\w*|risk\w*|obligat\w*|commit\w*|expire\w*|fail\w*|miss|lose|problem\w*|issues?|only|just|but|except|until|unless|stop|better|competitor\w*)\b|,|\band\b")


def _norm(text: str) -> str:
    text = text.translate({0x2019: "'", 0x2018: "'", 0x2010: "-", 0x2011: "-", 0x2013: ";", 0x2014: ";", 0x202f: " ", 0xa0: " ", 0x201c: '"', 0x201d: '"', ord("*"): " "}).lower()
    for a, b in (("can't", "cannot"), ("can not", "cannot"), ("won't", "will not"), ("n't", " not"), ("'ll", " will"), ("'re", " are"), ("'ve", " have"), ("i'm", "i am"), ("'d ", " would "), ("let's", "let us"), ("it's", "it is"), ("that's", "that is")):
        text = text.replace(a, b)
    return re.sub(r"[ \t]+", " ", text)


def _drop(text: str, sources) -> str:
    """Words with a source stand for themselves: they leave a mark (@) and are not judged again."""
    for s in sorted({_norm(x).strip(" .\n") for x in sources if x and len(x.strip()) > 3}, key=len, reverse=True):
        text = text.replace(s, "@")
    return text


def template_sources(products: dict, text: str) -> list[str]:
    """The sentences of an owner-approved template, if the whole text is that template with its holes filled."""
    for p in products.values():
        for t in p.get("templates", {}).values():
            rx = "".join(".{0,500}?" if x.startswith("{") else re.escape(x) for x in re.split(r"(\{\w+\})", t["body"].strip()))
            if t["approved"] and re.fullmatch(rx, text.strip(), re.S):
                return [text]
    return []


def sources(products: dict) -> list[str]:
    out = []
    for p in products.values():
        out += [c["text"] for c in p["claims"]] + [n["text"] for n in p["limits"]] + [p.get("delivers") or "", *(x.get("for") or "" for x in p["prices"].values())]
    return out


def names(products: dict) -> list[str]:
    return [x for k, p in products.items() for x in (k, k.replace("-", " "), p.get("name") or "") if x]


def unsupported(text: str, products: dict, theirs: str = "", vouched=(), done=None) -> list[tuple[str, str]]:
    """-> [(sentence, why)] for each sentence that stands on nothing. `theirs`: what the prospect wrote. `vouched`: other texts of the owner.
    `done(what)` tells whether the record named in DONE exists; None = the records are not looked at (a draft whose actions are still to come)."""
    if template_sources(products, text):
        return []
    text = _norm(text)
    text = re.sub(r"\{(?:claim|limit|price|slot):[^}]*\}", " @ ", text)
    text = _drop(text, [*sources(products), *vouched])
    text = re.sub(_SLOT, "@", text)
    text = re.sub(r"[$€£]\s?\d+(?:,\d{3})*(?:\.\d+)?|\b\d+(?:,\d{3})* (?:dollars|usd)\b", "@", text)     # an amount is checked against the registry by the policy check
    echo, out = set(re.findall(r"[a-z0-9]+", _norm(theirs))), []
    for s in re.split(r"(?<=[.!?])\s+|\n+", text):
        s = re.sub(r"^[-•\d.)\s]+(?=\S)", "", s.strip()) or s.strip()
        why = _judge(s, names(products), echo, done)
        if why:
            out.append((s[:200], why))
    return out


def _judge(s, known, echo, done) -> str | None:
    bare = re.sub(r"\s+([,.;:!?])", r"\1", " ".join(s.split()))
    fixed = any(rx.fullmatch(bare) for rx in FIXED)
    if done:
        for clause in re.split(r"[,;:]| and | but ", bare):
            for what, rx in DONE:
                if rx.search(clause) and not OPEN.search(clause) and not (fixed and what == DONE[-1][0]) and not done(what):      # our own code asks the owner right after such a mail
                    return f"it says that something is done, and there is no record of {what}"
    if fixed:
        return None
    left = _drop(bare, known)
    if DENIES.match(left.rstrip(" .!")) and not DENIES_TOO_MUCH.search(re.sub(r"^\W*(?:sorry|unfortunately|however|no|at the moment|currently),", "", left)):
        return None
    if RESTATES.match(left) and not NEVER_REPEAT.search(left):
        left = " ".join(w for w in re.findall(r"[a-z0-9']+", left) if w not in echo)
    for _, rx in ACTIONS:
        left = rx.sub(" ", left)
    if m := TAKES_ON.search(left) or NO_PRICE.search(left):
        return f"it takes something on that is no action of ours: {m[0]}"
    odd = [w for w in re.findall(r"[a-z0-9][a-z0-9/%+-]*", left) if w.strip("-/") not in PLAIN]
    return f"no action of ours and no evidence stands behind: {', '.join(dict.fromkeys(odd))}"[:200] if odd else None
