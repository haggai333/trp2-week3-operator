"""The combined version for the comparison in one-vs-several-plan.md: one agent `sales` with both instructions, both tool lists and both
contexts. It is made from the two real registry entries, so it cannot drift from them. Nothing outside the evals uses it."""
from opagent.registry import Registry


def merge(a: dict, b: dict) -> dict:
    """a = outreach, b = conversation."""
    return {"id": "sales", "job": f"{a['job']}. {b['job']}",
            "instructions": f"You have two kinds of work. (1) If the trigger says that a step was assigned by lead: {a['instructions']} "
                            f"(2) If the trigger is a reply or an owner decision: {b['instructions']}",
            "tools": list(dict.fromkeys(a["tools"] + b["tools"])), "context": list(dict.fromkeys(a["context"] + b["context"])),
            "never_sees": [x for x in a["never_sees"] if x in b["never_sees"]], "context_budget_chars": a["context_budget_chars"] + b["context_budget_chars"]}


class CombinedRegistry(Registry):
    def agents(self):
        all_ = super().agents()
        one = merge(all_["outreach"], all_["conversation"])
        return {**all_, "outreach": {**one, "role": "outreach"}, "conversation": {**one, "role": "conversation"}}      # role = which job it is doing
