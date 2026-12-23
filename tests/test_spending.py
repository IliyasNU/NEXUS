"""Nothing costs money without permission, and never more than was permitted."""

from __future__ import annotations

import pytest

from lab import Lab
from nexus import db, demo
from nexus.agents import base
from nexus.agents.mock import MockAdapter
from nexus.util import NexusError


@pytest.fixture
def lab(tmp_path, database_url):
    return Lab(tmp_path / "home", database_url)


@pytest.fixture
def submit(lab, user_repo):
    def run():
        return lab.nexus.create_objective(lab.nexus.add_project(user_repo)["id"], demo.objective())

    return run


def pool(lab: Lab, pool_id: str) -> dict:
    with lab.store.read() as tx:
        return tx.get(db.pools, pool_id)


def test_paid_agents_wait_for_permission(lab, submit):
    lab.agent("paid", billing="api")
    objective = submit()
    approval = lab.run_until(lambda: lab.approval("spend"))
    for _ in range(10):
        lab.engine.tick()
    assert lab.runs() == []
    assert lab.task("todo")["note"] == {"code": "needs_authorization"}
    lab.nexus.decide(approval["id"], True)
    assert pool(lab, "pool-paid")["authorized_usd"] == 5
    lab.until_objective(objective["id"], "acceptance")


def test_refused_permission_is_not_asked_for_again(lab, submit):
    lab.agent("paid", billing="api")
    submit()
    lab.nexus.decide(lab.run_until(lambda: lab.approval("spend"))["id"], False)
    for _ in range(10):
        lab.engine.tick()
    assert lab.approval("spend") is None and lab.runs() == []


def test_costs_are_booked_and_the_limit_holds(lab, submit, monkeypatch):
    lab.agent("paid", billing="api", stop={"after": 1, "how": "fail"})
    lab.nexus.authorize_spending("pool-paid", 1.0)
    original = MockAdapter.parse

    def with_costs(self, stream, line):
        return [
            base.Event("usage", data={"cost_usd": 0.6}) if e.kind == "error" else e
            for e in original(self, stream, line)
        ]

    monkeypatch.setattr(MockAdapter, "parse", with_costs)
    submit()
    lab.run_until(lambda: lab.approval("spend"))
    assert len(lab.runs()) == 2  # 0.60 left room for one more, 1.20 did not
    assert pool(lab, "pool-paid")["spent_usd"] == pytest.approx(1.2)


def test_a_paid_pool_is_used_by_one_run_at_a_time(lab, user_repo):
    lab.nexus.add_pool("paid", "acme", "Paid", "api")
    lab.nexus.authorize_spending("paid", 10)
    behaviour = {"behaviour": {"recipe": "files", "files": {}, "delay": 0.2}}
    lab.nexus.add_agent("one", "mock", "paid", config=behaviour)
    lab.nexus.add_agent("two", "mock", "paid", config=behaviour)
    tasks = [{"key": k, "title": k, "review": False, "checks": [{"id": "ok", "run": "true"}]} for k in ("a", "b")]
    project = lab.nexus.add_project(user_repo)
    objective = lab.nexus.create_objective(project["id"], {"title": "Two", "tasks": tasks})
    lab.until_objective(objective["id"], "acceptance")
    first, second = lab.runs()
    assert first["finished_at"] < second["created_at"]


def test_a_subscription_agent_that_starts_to_bill_is_stopped_and_switched_off(lab, submit):
    lab.agent("alpha", billing="subscription", stop={"after": 2, "how": "billing"}, priority=1)
    lab.agent("beta", billing="subscription")
    objective = submit()
    lab.until_objective(objective["id"], "acceptance")
    assert [(r["agent_id"], r["outcome"]) for r in lab.runs()] == [
        ("alpha", "billing_blocked"),
        ("beta", "completed"),
    ]
    with lab.store.read() as tx:
        assert tx.get(db.agents, "alpha")["enabled"] is False


def test_keys_in_the_environment_never_reach_an_agent(monkeypatch):
    for name in base.BILLING_ENV:
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("SOME_OTHER_SECRET", "secret")
    environment = MockAdapter().environment("subscription")
    assert "secret" not in environment.values()
    assert environment["PATH"]


def test_paid_credentials_are_refused_on_a_subscription_pool(lab):
    lab.nexus.add_pool("plan", "anthropic", "Plan", "subscription")
    for config in ({"env": {"ANTHROPIC_API_KEY": "x"}}, {"env_passthrough": ["OPENAI_API_KEY"]}):
        with pytest.raises(NexusError, match="paid API usage"):
            lab.nexus.add_agent("agent", "mock", "plan", config=config)


def test_provider_reports_steer_new_work_away_before_the_limit(lab, submit):
    lab.agent("alpha", priority=5)
    lab.agent("beta")
    from nexus.service import record_quota
    from nexus.util import in_seconds

    with lab.store.write() as tx:
        record_quota(tx, "pool-alpha", [{"name": "weekly", "used": 0.97, "resets_at": in_seconds(500)}])
    objective = submit()
    lab.until_objective(objective["id"], "acceptance")
    assert [r["agent_id"] for r in lab.runs()] == ["beta"]
