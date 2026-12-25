"""The agent as a process, started with the documented command, against a fake relay."""
import os, signal, subprocess, sys, time

import pytest

from evals.fake_simhours import FakeRelay
from opagent.registry import ROOT


@pytest.fixture
def agent(tmp_path):
    sh, made = FakeRelay(), []

    def start():
        env = {**os.environ, "SIMHOURS_RELAY_URL": sh.url, "SIMHOURS_RELAY_KEY": sh.key}
        made.append(subprocess.Popen([sys.executable, "-m", "adapters.relay", "--model", "fake", "--folder", str(tmp_path)], cwd=ROOT, env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True))
        return made[-1]
    yield sh, start, lambda: (tmp_path / "relay.log").read_text()
    for p in made:
        if p.poll() is None:
            p.kill()
        p.communicate()
    sh.server.stop()


def test_one_ctrl_c_does_not_stop_it_two_do_and_the_log_says_so(agent):
    sh, start, log = agent
    p = start()
    assert sh.ask("describe", kind="health")[0]["contract"] == "operator"
    p.send_signal(signal.SIGINT)
    assert sh.ask("status", timeout=5)[0]["state"] == "idle" and "STILL RUNNING" in log()
    p.send_signal(signal.SIGINT)
    assert p.wait(15) == 0 and "STOPPED by SIGINT" in log()


def test_a_second_copy_refuses_and_a_closed_terminal_is_logged(agent):
    sh, start, log = agent
    p = start()
    assert sh.ask("describe", kind="health")[0]["contract"] == "operator"
    q = start()
    assert "already running" in q.communicate(timeout=20)[1] and q.returncode == 1
    p.send_signal(signal.SIGHUP)
    assert p.wait(15) == 0 and "STOPPED by SIGHUP" in log()
    time.sleep(2.5)                                            # the fake relay's polls of the ended process run out; one could take the next call
    assert start() and sh.ask("status")[0]["state"] == "idle"          # the lock is free again
