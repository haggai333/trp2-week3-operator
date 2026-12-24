import pytest

from evals.cases import load
from opagent.local import Local


@pytest.fixture
def w(tmp_path):
    return Local(tmp_path / "run")


@pytest.fixture
def quoted(w):
    load(w, "marta-lindqvist")
    w.run(hours=1)
    w.reply("marta-lindqvist", "What does it cost?")
    w.run(hours=1)
    return w
