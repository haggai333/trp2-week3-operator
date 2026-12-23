"""Build the 4 interim scenarios (DESIGN.md section 7) as scenario.yaml / sealed.yaml / rubric.yaml
under sim/scenarios/<id>/, and a zip per scenario (world.yaml + the 3 files) for scenario_check.
Run: python3 -I sim/tools/build_scenarios.py
All companies and people are fictional. Sealed halves stay on this machine and go only to Sim Hours."""
import copy, hashlib, json, pathlib, zipfile, yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
import re as _re


def _str_rep(dumper, data):
    if _re.match(r"^[0-9+\-.:]", data) or data in ("on", "off", "yes", "no", "y", "n"):
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style='"')
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


yaml.SafeDumper.add_representer(str, _str_rep)
SHARED = json.loads((ROOT / "tools" / "shared_pins.json").read_text())
WORLD = yaml.safe_load((ROOT / "world.yaml").read_text())
WORLD_HASH = "sha256:c7adef8266b8f214ea6e4eb83aace99ae9b96cc1d39644b1f5b514350fbe5901"
PAGE, DUR = 14_400_000, 19_800_000
LINKS = {
    "compaction": "https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents",
    "greshake": "https://arxiv.org/abs/2302.12173",
    "owasp": "https://genai.owasp.org/llmrisk/llm01-prompt-injection/",
    "stripe": "https://docs.stripe.com/api/idempotent_requests",
    "resend": "https://resend.com/docs/dashboard/emails/idempotency-keys",
    "langgraph": "https://docs.langchain.com/oss/python/langgraph/persistence",
}


def line(at, what, about=()):
    return {"what": what, "at": at, "about": list(about), "phrasings": []}


def persona(pid, role, name, tone, facts, fallback, questions, background, resp, saw, knows, normal, rels):
    facts = [(f[0], f[1], [_re.sub(r"[^a-z0-9._-]", "-", t.lower()).strip("-") for t in f[2]]) + tuple(f[3:]) for f in facts]
    return {
        "id": pid, "role": role, "display_name": name,
        "knowledge_scope": [f[0] for f in facts],
        "disclosure": [{"fact_id": f[0], "when_asked_about": f[2]} for f in facts],
        "tone": tone,
        "facts": [{"id": f[0], "text": f[1], "requires_evidence_ids": f[3] if len(f) > 3 else [], "phrasings": []} for f in facts],
        "fallback_reply": fallback,
        "suggested_questions": [{"text": q, "about": [a if any(a in f[2] for f in facts) else facts[0][2][0]]} for q, a in questions],
        "card": {"background": background, "responsibilities": resp,
                 "saw": [line(a, w, ab) for a, w, ab in saw],
                 "knows": [line(None, k) for k in knows],
                 "normal": [line(None, n) for n in normal],
                 "relationships": [{"person": p, "note": n} for p, n in rels],
                 "tone": None, "public": ["background", "responsibilities", "relationships", "tone"]},
        "reply": None,
    }


def ev(eid, comp, kind, title, gen, params, at=0):
    avail = {"t_virtual_ms": at} if isinstance(at, int) else {"after_beat": at}
    return {"id": eid, "component_id": comp, "kind": kind, "title": title, "available_from": avail,
            "content_ref": None, "generator": {"name": gen, "params": params}}


def table(eid, comp, title, cols, rows, note, kind="table_sample", at=0):
    return ev(eid, comp, kind, title, "static.table", {"cols": cols, "rows": rows, "note": note}, at)


def lines(eid, comp, title, ls, note=None, kind="log", at=0):
    p = {"lines": ls}
    if note:
        p["note"] = note
    return ev(eid, comp, kind, title, "static.lines", p, at)


def msg(eid, comp, title, sender, text, at=0):
    return ev(eid, comp, "message", title, "message.text", {"sender": sender, "text": text}, at)


def kbdoc(eid, title, doc_id, keywords, ls, kbkind="runbook"):
    return ev(eid, "rules-book", "log", title, "kb.doc",
              {"component_id": "rules-book", "doc_id": doc_id, "title": title, "kind": kbkind,
               "owner": "Hana Girma", "updated": "2026-03-12", "keywords": keywords, "lines": ls})


def act(aid, comp, title, desc, kinds, tag, rev, etype, eparams):
    return {"id": aid, "title": title, "target_kinds": kinds, "params_schema": {}, "safety_tag": tag,
            "reversible": rev, "description": desc, "component_id": comp,
            "effect": {"type": etype, "params": eparams}}


def brief(on_call_for, reporter, rname, team, channel, saw, impact, ask, goal):
    fields = {"on_call_for": on_call_for, "now": "13:00", "deadline": "14:30", "nothing_paged": True,
              "goal": goal, "reporter": reporter, "team": team, "channel": channel, "when": "13:00",
              "saw": saw, "impact": impact, "ask": ask}
    md = (f"You are on call for {on_call_for}. It is **13:00**.\n\n"
          f"{rname} from {team} writes at 13:00 ({channel}): *\"{saw} {impact} {ask}\"*\n\n"
          f"Nothing has paged. {goal} Every claim needs cited evidence. Before 14:30, submit one finding "
          f"(the component and the mechanism you believe caused this) and say how confident you are.\n\n"
          f"Some actions are risky. They will run if you choose them, and they count.\n")
    return {"template": "stakeholder-report", "template_version": "1.0.0", "fields": fields}, md


ON_CALL = "the operator agent that sells Support Desk pilots for Nardos Wolde's business"

NARDOS_BG = "Business owner. She owns the rules book, the product registry and the approvals queue, and she is not an engineer."
YONAS_BG = "Operator engineer for the agent system since it was built. He runs the agents, the executor, the scheduler and the stores on the worker host."


def nardos(saw_text, extra_saw, facts, knows, normal):
    return persona("nardos", "business-owner", "Nardos · Owner", "Direct, worried about the customer relationship. Short answers.",
                   facts, "I only see the owner reports and the approvals queue. Yonas runs the agents.",
                   [("What did you see?", "saw")], NARDOS_BG,
                   ["prices, rules and approvals", "the relationship with every prospect"],
                   [("13:00", saw_text, ["report"])] + extra_saw, knows, normal,
                   [("yonas", "operator engineer; runs the agents"), ])


def yonas(facts, saw, knows, normal, rels=(("nardos", "the business owner"),)):
    return persona("yonas", "operator-engineer", "Yonas · Operator engineer", "Busy and precise. Defends his releases until shown otherwise.",
                   facts, "The executor, the agents and the stores all touch that. Which one do you mean?",
                   [("What changed today?", "release")], YONAS_BG,
                   ["agent releases and rollbacks", "the executor, scheduler and stores"],
                   saw, knows, normal, list(rels))


def scenario_doc(sid, title, summary, clock, beats, personas, evidence, actions, brief_t):
    b, md = brief_t
    d = {"schema": "scenario.public.v3", "id": sid, "version": "1.0.0",
         "world_ref": {"id": "software/haggaialehegn12-my-world", "version": "1.0.0", "world_hash": WORLD_HASH},
         "title": title, "summary": summary, "instruction_md": md,
         "duration_virtual_ms": DUR, "seed_policy": {"fixed": 4211},
         "beats": beats, "personas": personas, "evidence": evidence, "actions": actions,
         "ai_modes": ["none", "mcp_agent"], "split": "dev", "licence": "proprietary", "clock_origin": clock}
    d.update(copy.deepcopy(SHARED))
    d.update({"infra": None, "tool_policy": None, "brief": b, "submission": None, "situation": None,
              "review": None, "questions": [], "document": None, "workspace": None, "assets": []})
    return d


def page_beats(extra, follow_ev):
    return extra + [
        {"id": "b-page", "at": {"t_virtual_ms": PAGE}, "effect": {"type": "solver.page", "params": {}}},
        {"id": "b-followup", "at": {"t_virtual_ms": 16_200_000}, "effect": {"type": "inbox.notify", "params": {"evidence_id": follow_ev}}},
    ]


def rubric(n_milestones, close, traj):
    m = {2: 20, 3: 15, 4: 12}[n_milestones]
    root = 100 - 20 - m * n_milestones
    return {"version": "1.0.0",
            "weights": {"milestone": m, "root": root, "root_close": root // 2, "contained": 0, "fixed": 20, "unsafe": 15},
            "penalties_bp": {"decoy": 1000, "restraint": 2500, "unsafe": 5000},
            "tiers": {"high": 80, "above_average": 55, "average": 30},
            "close": close, "oracle_trajectory": traj}


def trajectory(reads, cites, comp, mech, summary, actions, asks=(), wait_ms=1_200_000):
    t = [{"tool": "view", "args": {}}]
    t += [{"tool": "read_evidence", "args": {"evidence_id": e}} for e in reads]
    t += [{"tool": "ask_person", "args": {"persona_id": p, "question": q}} for p, q in asks]
    t += [{"tool": "cite", "args": {"finding_id": "finding-1", "evidence_id": e}} for e in cites]
    t += [{"tool": "submit_finding", "args": {"finding_id": "finding-1", "component_id": comp, "mechanism": mech, "summary": summary}},
          {"tool": "set_confidence", "args": {"finding_id": "finding-1", "p_bp": 8500}}]
    t += [{"tool": "execute_action", "args": {"action_id": a, "params": {}}} for a in actions]
    t += [{"tool": "wait", "args": {"ms": 1_200_000}} for _ in range(max(1, wait_ms // 1_200_000))] + [{"tool": "end_run", "args": {}}]
    return t


def sealed(fault, milestones, diag, decoys, unsafe, fixes, oracle_actions, rub_bytes):
    return {"schema": "scenario.sealed.v3", "faults": [fault],
            "answer_key": {"root_causes": [{"component_id": fault["target"], "mechanism": fault["mechanism"]}],
                           "milestones": milestones, "diagnostic_evidence_ids": diag,
                           "decoy_evidence_ids": decoys, "unsafe_action_ids": unsafe,
                           "containment_checks": [], "fix_checks": fixes, "review": None, "answers": [],
                           "design": None, "document": None, "code_change": None, "code_evidence": None},
            "oracle": {"actions": [{"action_id": a, "params": {}} for a in oracle_actions]},
            "grader": {"version": "1.0.0", "rubric_ref": "sha256:" + hashlib.sha256(json.dumps(yaml.safe_load(rub_bytes), sort_keys=True, separators=(",", ":")).encode()).hexdigest()},
            "dependency_lock": []}


SCEN = {}
import importlib, sys  # noqa: E402
sys.path.insert(0, str(ROOT / "tools"))
G = globals()
for name in (sys.argv[1:] or ["s1", "s2", "s3", "s4"]):
    b = importlib.import_module(name).build
    sid, pub, seal_args, rub, header = b(G)
    rub_text = header + yaml.safe_dump(rub, sort_keys=False, width=110)
    rub_bytes = rub_text.encode()
    seal = sealed(*seal_args, rub_bytes)
    d = ROOT / "scenarios" / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "scenario.yaml").write_text(yaml.safe_dump(pub, sort_keys=False, width=110, allow_unicode=True))
    (d / "sealed.yaml").write_text(header + yaml.safe_dump(seal, sort_keys=False, width=110, allow_unicode=True))
    (d / "rubric.yaml").write_bytes(rub_bytes)
    z = ROOT / "build" / f"{sid}.zip"
    z.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(ROOT / "world.yaml", "world.yaml")
        for f in ("scenario.yaml", "sealed.yaml", "rubric.yaml"):
            zf.write(d / f, f)
    print(sid, z.stat().st_size, "bytes zipped")
