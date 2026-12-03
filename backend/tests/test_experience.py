from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tara_agent.agent.conversation import conversation_context_payload, planning_context
from tara_agent.agent.experience import ExperienceDraft, applicable_experiences
from tara_agent.agent.models import ConversationContext, RouteDecision


def test_experience_selection_and_trace_payload():
    record = SimpleNamespace(
        id=uuid4(),
        version=1,
        guidance="检查海区覆盖",
        source_trace_id=uuid4(),
        keywords=["温度"],
        status="active",
    )
    selected = applicable_experiences([record], "温度与功能的关系")
    assert len(selected) == 1
    assert applicable_experiences([record], "查找样本") == []
    record.status = "disabled"
    assert applicable_experiences([record], "温度") == []
    context = ConversationContext(learned_experiences=selected)
    decision = RouteDecision(kind="analysis", rationale="需要计算")
    assert (
        conversation_context_payload(planning_context(context, decision))["learned_experiences"]
        == selected
    )


def test_empty_keyword_cannot_match_every_question():
    with pytest.raises(ValidationError):
        ExperienceDraft(
            source_trace_id=uuid4(),
            feedback="需要检查海区",
            guidance="分析前检查海区覆盖",
            keywords=[""],
        )


@pytest.mark.anyio
async def test_review_allows_draft_without_evaluation_and_records_human_decision(monkeypatch):
    from contextlib import asynccontextmanager

    from tara_agent.api.routes import experiences
    from tara_agent.api.routes.experiences import Review

    record = SimpleNamespace(status="draft", history=[], evaluations=[])

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr(experiences, "database", lambda request: SimpleNamespace(session=session))

    async def owned(session, user, experience_id):
        return record

    monkeypatch.setattr(experiences, "owned", owned)
    monkeypatch.setattr(experiences, "public", lambda value: {"status": value.status})
    result = await experiences.review(
        uuid4(), Review(status="active"), object(), SimpleNamespace(id="owner")
    )
    assert result["status"] == "active"
    assert record.evaluations == []
    assert record.history[-1]["event"] == "human_review"
    assert record.history[-1]["independently_validated"] is False


@pytest.mark.anyio
async def test_deletion_disables_future_reuse_and_preserves_history(monkeypatch):
    from contextlib import asynccontextmanager

    from tara_agent.api.routes import experiences

    record = SimpleNamespace(status="active", history=[{"event": "human_review"}])

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr(experiences, "database", lambda request: SimpleNamespace(session=session))

    async def owned(session, user, experience_id):
        return record

    monkeypatch.setattr(experiences, "owned", owned)
    result = await experiences.delete_experience(uuid4(), object(), SimpleNamespace(id="owner"))
    assert result == {"deleted": True}
    assert record.status == "deleted"
    assert record.history[0]["event"] == "human_review"
    assert record.history[-1]["event"] == "deleted"
    assert applicable_experiences([record], "温度") == []


def test_sample_query_uses_verified_source_task_when_generated_keywords_are_rule_phrases():
    record = SimpleNamespace(
        id=uuid4(),
        version=1,
        guidance="增加数据核验",
        source_trace_id=uuid4(),
        keywords=["单位未核实标注"],
        status="active",
    )
    sources = {record.id: "get_sample_info"}
    selected = applicable_experiences(
        [record], "查询样本 TARA_A100000032 的采样位置和环境信息。", sources
    )
    assert selected[0]["match_reason"] == "source_task"
    assert applicable_experiences([record], "比较各海区的多样性", sources) == []
    assert (
        applicable_experiences(
            [record], "查询样本 TARA_A100000032", {record.id: "diversity_analysis"}
        )
        == []
    )
