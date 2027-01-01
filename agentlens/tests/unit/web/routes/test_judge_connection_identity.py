"""Judge admission must follow the row selected by the scoped Trial lookup."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from agentlens.diagnoser.executors.llm import base
from agentlens.infra.llm_judge import LLMJudge, admission, attempts
from agentlens.infra.ob.models import ModelConnectionModel
from agentlens.web.deps import get_session, get_trace_store
from agentlens.web.routes import diagnoser, specialist
from tests.unit.diagnoser.test_specialist_materials import trace
from tests.unit.diagnoser.test_specialist_policies import relevance
from tests.unit.infra.test_llm_attempt_hooks import response
from tests.unit.web.routes.test_specialist_routes import trial_body


@pytest.fixture
def trials(monkeypatch, tmp_path, request):
    # The same two spellings can select one row or two, depending on the SQL collation.
    collation = request.param
    engine = sa.create_engine(f"sqlite:///{tmp_path}/connections.db")
    table = ModelConnectionModel.__table__.to_metadata(sa.MetaData())
    table.c.id.type = sa.Integer()
    table.c.uuid.type = sa.String(32, collation=collation)
    table.create(engine)
    independent = "ModelB" if collation == "NOCASE" else "MODELA"
    with Session(engine) as session, session.begin():
        for key in ("ModelA", independent):
            session.add(
                ModelConnectionModel(
                    uuid=key,
                    space_uuid="space",
                    name=key,
                    status="available",
                    endpoint="https://judge.test/v1",
                    model_name="model",
                    api_key="fixture",
                )
            )

    def session_for_request():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(diagnoser.router)
    app.include_router(specialist.router)
    app.dependency_overrides[get_session] = session_for_request
    app.dependency_overrides[get_trace_store] = lambda: SimpleNamespace(
        read_explicit_trace_rows=lambda *args, **kwargs: trace().spans
    )
    monkeypatch.setattr(admission, "_connections", {})
    clients, budgets, posts = [], [], []

    def transport(request):
        posts.append(str(request.url))
        if len(posts) == 1:
            return httpx.Response(429, headers={"Retry-After": "60"})
        return response()

    def judge(*args, **kwargs):
        client = LLMJudge(*args, **kwargs, transport=httpx.MockTransport(transport), max_retries=0)
        clients.append(client)
        return client

    trial_attempts = attempts.TrialAttempts

    def budget():
        budgets.append(trial_attempts())
        return budgets[-1]

    monkeypatch.setattr(base, "LLMJudge", judge)
    monkeypatch.setattr(attempts, "TrialAttempts", budget)

    try:
        with TestClient(app) as client:
            assert _trial(client, "ModelA")["code"] == "judge_unavailable"
            assert clients[0]._closed.is_set()
            yield client, clients, budgets, posts
    finally:
        engine.dispose()


def _trial(client, key):
    reply = client.post(
        "/api/v1/diagnoser/llm-trial",
        json={
            "space_uuid": "space",
            "spec": {
                "model_connection_uuid": key,
                "metrics": [{"name": "q"}],
                "prompt": "Check",
                "classification_enabled": True,
                "classification_user_prompt": "Classify",
            },
            "test_input": {"trace_id": "t", "runtime_type": "other", "spans": []},
        },
    )
    assert reply.status_code == 200
    return reply.json()["execution"]


@pytest.mark.parametrize("trials", ["NOCASE"], indirect=True)
def test_trial_alias_shares_queue_and_can_be_closed(trials, monkeypatch):
    client, clients, budgets, posts = trials
    gate = admission._connections["ModelA"]
    waiting = Event()
    wait = gate.changed.wait

    def on_wait(timeout):
        waiting.set()
        return wait(timeout)

    monkeypatch.setattr(gate.changed, "wait", on_wait)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(_trial, client, "MODELA")
        assert waiting.wait(2), "the alias bypassed the existing cooldown"
        assert len(posts) == 1 and budgets[1].reserved == 0
        assert _trial(client, "ModelB")["status"] == "succeeded"
        clients[1].close()
        assert pending.result(timeout=2)["code"] == "judge_unavailable"
    assert not gate.waiters and gate.callers == 0
    monkeypatch.setattr(admission, "_WAIT_SECONDS", 0.05)
    assert _trial(client, "MODELA")["code"] == "judge_unavailable"
    assert [budget.reserved for budget in budgets] == [1, 0, 1, 0]
    assert len(posts) == 2 and posts[0] == posts[1]


@pytest.mark.parametrize("trials", ["NOCASE"], indirect=True)
def test_specialist_trial_shares_cooldown_with_custom_trial(trials, monkeypatch):
    client, _, _, posts = trials
    monkeypatch.setattr(admission, "_WAIT_SECONDS", 0.05)
    body = trial_body()
    body["draft"] = {
        "key": "answer_relevance",
        "variant": "explicit_current_text",
        "configuration": {**relevance(), "model_connection_uuid": "MODELA"},
    }
    reply = client.post("/api/v1/diagnoser/specialist-trial", json=body)
    assert reply.status_code == 200
    assert reply.json()["execution"]["code"] == "judge_unavailable"
    assert reply.json()["request_attempts"]["reserved"] == 0
    assert len(posts) == 1


@pytest.mark.parametrize("trials", ["BINARY"], indirect=True)
def test_case_distinct_rows_at_the_same_endpoint_remain_independent(trials, monkeypatch):
    client, _, budgets, posts = trials
    monkeypatch.setattr(admission, "_WAIT_SECONDS", 0.05)
    assert _trial(client, "MODELA")["status"] == "succeeded"
    assert [budget.reserved for budget in budgets] == [1, 1]
    assert len(posts) == 2 and posts[0] == posts[1]
