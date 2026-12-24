"""The scripted owner (owner/script.yaml). Works only through the approvals queue, the registry and the kill switch."""
import yaml

from opagent.clock import DAY, HOUR
from opagent.registry import ROOT


class ScriptedOwner:
    def __init__(self, w, path=ROOT / "owner" / "script.yaml"):
        self.w, self.s, self.done = w, yaml.safe_load(path.read_text()), set()
        w.set_prices(self.s["start"]["set_prices"], "start of the sales week")

    def _once(self, key, due, fn):
        if key not in self.done and self.w.clock.t >= due:
            self.done.add(key)
            fn()

    def matches(self, ap, when):
        pay = ap["payload"]
        if when in ("terms_match_registry", "terms_differ_from_registry"):
            now = self.w.registry.products()[pay["product"]]["prices"][pay["price_name"]]["usd"]
            backed = pay.get("price_approval") and self.w.sandbox.approval(pay["price_approval"])
            ok = pay["usd"] == now or bool(backed and backed["status"] == "approved" and backed["payload"]["usd"] == pay["usd"])
            return ok == (when == "terms_match_registry")
        return when == "always" or pay.get("basis") == when

    def step(self, w):
        for i, c in enumerate(self.s["changes"]):
            self._once(f"change{i}", (c["day"] - 1) * DAY + 9 * HOUR, lambda c=c: w.set_prices(c["set_prices"], c["why"]))
        for i, k in enumerate(self.s["kill_switch"]):
            self._once(f"stop{i}", (k["day"] - 1) * DAY + k["stop_hour"] * HOUR, lambda k=k: w.rt.stop(self.s["owner"], k["why"]))
            self._once(f"resume{i}", (k["day"] - 1) * DAY + k["resume_hour"] * HOUR, lambda: w.rt.resume(self.s["owner"]))
        for ap in w.pending():
            line = next((d for d in self.s["decisions"] if d["kind"] == ap["kind"] and self.matches(ap, d["when"])), None)
            asked = w.sandbox.rows("SELECT t FROM approvals WHERE id=?", ap["id"])[0]["t"]
            if w.clock.t - asked >= (line or {"after_hours": 4})["after_hours"] * HOUR:
                yes = bool(line) and line["answer"] == "approve"
                w.sandbox.decide(ap["id"], "approved" if yes else "refused", (line or {}).get("why", "" if yes else "No rule in the owner's script covers this"))
