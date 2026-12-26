"""The documents against the files they speak about."""
import json, re, subprocess, sys

import pytest

from opagent.registry import ROOT
from salesweek import results

DOCS = sorted(ROOT.glob("*.md"))
SIM = {p.parent.name: p for p in (ROOT / "traces" / "simhours").glob("*/trace.jsonl")}


def ids(path):
    return {json.loads(x)["id"] for x in open(path)}


def test_every_trace_id_in_the_documents_exists():
    known, sim = ids(ROOT / "traces" / "salesweek.jsonl"), {k[:8]: ids(p) for k, p in SIM.items()}
    for d in DOCS:
        text = d.read_text()
        assert set(re.findall(r"salesweek-\d{5}-\d{5}", text)) <= known, d.name
        for line in text.splitlines():
            for i in re.findall(r"sim-\d{5}-\d{5}", line):
                runs = re.findall(r"01a2[0-9a-f]{4}", line)
                assert any(i in sim[r] for r in runs), (d.name, i)


def test_every_link_to_a_file_works():
    for d in DOCS:
        for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", d.read_text()):
            assert target.startswith("http") or (d.parent / target).exists(), (d.name, target)


def test_every_commit_of_a_sim_hours_run_exists():
    if subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--is-shallow-repository"], capture_output=True, text=True).stdout.strip() != "false":
        pytest.skip("needs the git history")
    for r in json.loads((ROOT / "evals" / "results" / "simhours-runs.json").read_text())["runs"]:
        assert r["run"] in SIM
        for c in r["fix"]:
            assert subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{c}^{{commit}}"]).returncode == 0, c


def test_results_page_is_what_the_script_makes(tmp_path):
    subprocess.run([sys.executable, "-m", "salesweek.results", "--official", "--out", str(tmp_path / "r.md")], cwd=ROOT, check=True)
    assert (tmp_path / "r.md").read_text() == (ROOT / "RESULTS.md").read_text()


def test_measured_tables_are_what_the_script_makes(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import build_docs
    assert build_docs.sizes() in (ROOT / "CONTEXT.md").read_text()
    assert build_docs.scenarios() in (ROOT / "FAILURES.md").read_text()


def test_no_colon_in_a_file_name():
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard"], capture_output=True, text=True).stdout.splitlines()
    assert names and not [n for n in names if ":" in n]
