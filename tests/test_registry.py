import shutil, subprocess
from pathlib import Path

import pytest, yaml

from opagent.registry import ROOT, Registry

WEEK2 = Path.home() / "trp2-week2-harness"


@pytest.fixture
def base(tmp_path):
    shutil.copytree(ROOT / "registries", tmp_path / "r")
    return tmp_path / "r"


def edit(path, **kw):
    d = yaml.safe_load(path.read_text()); d.update(kw); path.write_text(yaml.safe_dump(d))


def test_all_entries_are_valid():
    r = Registry()
    assert r.owner()["goal"] == {"qualified_calls": 6, "paid_pilots": 2, "prospects": 30, "weeks": 4}
    assert set(r.products()) == {"support-desk", "policy-check"}
    assert set(r.agents()) == {"lead", "research", "outreach", "conversation", "pilot"}
    assert r.rejected == {}


@pytest.mark.parametrize("kind,file,bad", [
    ("products", "support-desk", {"prices": {"pilot": {"usd": -5, "for": "x"}}}),
    ("products", "support-desk", {"discount": 20}),
    ("agents", "conversation", {"tools": ["send_reply", "delete_everything"]}),
])
def test_invalid_entry_is_never_read(base, kind, file, bad):
    edit(base / kind / f"{file}.yaml", **bad)
    r = Registry(base)
    assert file not in getattr(r, kind)()
    assert f"{file}.yaml" in r.rejected


def test_invalid_owner_stops_the_system(base):
    edit(base / "owner.yaml", fictional=False)
    with pytest.raises(ValueError):
        Registry(base).owner()


def test_only_the_pilot_agent_can_order_and_conversation_cannot():
    holders = [a for a, e in Registry().agents().items() if "submit_order" in e["tools"]]
    assert holders == ["pilot"]


@pytest.mark.skipif(not WEEK2.exists(), reason="Week 2 repo is not on this machine")
def test_every_claim_file_exists_at_the_week2_commit():
    for p in Registry().products().values():
        for c in p["claims"]:
            for f in c["evidence"]:
                assert subprocess.run(["git", "-C", str(WEEK2), "cat-file", "-e", f"{c['commit']}:{f.rstrip('/')}"]).returncode == 0, f


def test_offer_doc_matches_the_registry():
    from opagent.offer_doc import render
    assert (ROOT / "OFFER.md").read_text() == render(Registry())


def test_two_writers_at_once_lose_no_change_and_do_not_fail(base):
    from concurrent.futures import ThreadPoolExecutor
    r = Registry(base)
    before = r.products()["support-desk"]["price_version"]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda usd: r.change(prices={"support-desk": {"pilot": usd}}), range(100, 140)))
    assert r.products()["support-desk"]["price_version"] == before + 40
