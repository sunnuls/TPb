from dataclasses import replace
import json
from unittest.mock import patch

import pytest

from sim_engine.local_coordination import LocalTable, Observation
from app.simulation_runner import SimulationRunner


def test_actual_exchange_plan_and_application():
    table = LocalTable(42)
    table.step()
    events = table.step()
    assert [event["event"] for event in events] == [
        "STATE_RECEIVED", "STATE_RECEIVED", "PLAN_CREATED", "ACTION_APPLIED", "ACTION_APPLIED"]
    assert set(table.last_plan["received_from"]) == set(table.TEAM)
    assert sorted(table.last_actions[bot] for bot in table.TEAM) == ["call", "fold"]
    assert table.changed_actions == 1
    assert table.plans_applied == 1
    assert table.messages_received == 2
    assert all(event["plan_id"] == table.last_plan["id"] for event in events if event["event"] == "ACTION_APPLIED")


def test_no_plan_before_both_messages():
    table = LocalTable()
    table.step()
    with pytest.raises(ValueError, match="Waiting"):
        table.coordinate()


@pytest.mark.parametrize("change", [{"table": "phone"}, {"hand": 99}, {"revision": 99},
                                     {"bot": "USB123"}, {"hole": ("As", "As")}, {"active": False}])
def test_reject_foreign_or_stale_messages(change):
    table = LocalTable()
    table.step()
    bot = table.TEAM[0]
    message = Observation(table.TABLE, table.hand, table.revision, bot, table.holes[bot], (), True)
    with pytest.raises(ValueError):
        table.receive(replace(message, **change))


def test_reproducibility_and_conservation():
    left, right = LocalTable(12), LocalTable(12)
    for _ in range(120):
        assert left.step() == right.step()
        assert sum(left.stacks.values()) + left.pot == 3000
        assert min(left.stacks.values()) >= 0
        cards = [card for hole in left.holes.values() for card in hole] + left.board
        assert len(cards) == len(set(cards))
    assert left.hand == 20
    assert left.finished


def test_duplicate_message():
    table = LocalTable()
    table.step()
    bot = table.TEAM[0]
    message = Observation(table.TABLE, table.hand, table.revision, bot, table.holes[bot], (), True)
    table.receive(message)
    with pytest.raises(ValueError):
        table.receive(message)


def test_runner_real_log_and_clean_shutdown(tmp_path):
    runner = SimulationRunner(tmp_path)
    with patch("subprocess.Popen", side_effect=AssertionError("No subprocess allowed")), \
         patch("subprocess.run", side_effect=AssertionError("No device commands allowed")):
        runner.start(seed=42, hands=2, interval=0.01)
        runner._thread.join(timeout=5)
        status = runner.status()
        runner.stop()
    assert status["state"] == "completed", status["error"]
    assert status["table"]["plans_applied"] == 8
    events = [json.loads(line) for line in next(tmp_path.glob("*.jsonl")).read_text().splitlines()]
    assert events[-1]["event"] == "SESSION_COMPLETED"
    assert sum(e["event"] == "STATE_RECEIVED" for e in events) == 16
    assert len({e["session"] for e in events}) == 1


def test_local_runner_rejects_phone_start():
    from app.bot_runner import BotRunner
    runner = BotRunner(local_only=True)
    with patch("subprocess.Popen", side_effect=AssertionError("No phone process")):
        assert not runner.start("b89dde68", tap=True)["ok"]
        assert not runner._bots
        runner.stop_all()


def test_stop_and_restart(tmp_path):
    runner = SimulationRunner(tmp_path)
    first = runner.start(seed=1, hands=50, interval=1)["session"]
    runner.stop()
    assert runner.status()["state"] == "stopped"
    second = runner.start(seed=2, hands=1, interval=0.01)["session"]
    runner._thread.join(timeout=5)
    runner.stop()
    assert first != second
    assert runner.status()["state"] == "completed"
