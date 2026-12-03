"""个人反馈经验管理和基于真实链路的人工审核接口。"""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from tara_agent.agent.conversation import build_analysis_reference
from tara_agent.agent.experience import ExperienceDraft, FeedbackInput
from tara_agent.agent.provider import AgentModelError
from tara_agent.api.dependencies import CurrentUserDependency
from tara_agent.persistence.models import FeedbackExperience
from tara_agent.persistence.repositories import TraceNotFoundError

router = APIRouter(prefix="/experiences", tags=["experiences"])


def database(request):
    value = request.app.state.database
    if value is None:
        raise HTTPException(503, "数据库不可用")
    return value


def public(record):
    return {
        key: getattr(record, key)
        for key in (
            "id",
            "source_trace_id",
            "feedback",
            "guidance",
            "keywords",
            "status",
            "version",
            "evaluations",
            "history",
        )
    }


async def trace(request, user, trace_id):
    try:
        record, _ = await request.app.state.run_repository.get_trace(trace_id, user_id=user.id)
    except TraceNotFoundError as exc:
        raise HTTPException(404, "分析不存在") from exc
    if record.status != "completed" or not (record.output_data or {}).get("tool"):
        raise HTTPException(422, "请选择已完成且实际调用工具的分析")
    return record


async def owned(session, user, experience_id):
    record = await session.scalar(
        select(FeedbackExperience)
        .where(
            FeedbackExperience.id == experience_id,
            FeedbackExperience.user_id == user.id,
            FeedbackExperience.status != "deleted",
        )
        .with_for_update()
    )
    if record is None:
        raise HTTPException(404, "经验不存在")
    return record


@router.get("")
async def list_experiences(request: Request, user: CurrentUserDependency):
    async with database(request).session() as session:
        records = await session.scalars(
            select(FeedbackExperience)
            .where(FeedbackExperience.user_id == user.id, FeedbackExperience.status != "deleted")
            .order_by(FeedbackExperience.created_at.desc())
            .limit(100)
        )
        return [public(x) for x in records]


@router.post("")
async def create_experience(
    payload: ExperienceDraft, request: Request, user: CurrentUserDependency
):
    if user.is_guest:
        raise HTTPException(403, "请使用个人账号保存经验")
    await trace(request, user, payload.source_trace_id)
    async with database(request).session() as session:
        record = FeedbackExperience(user_id=user.id, **payload.model_dump())
        session.add(record)
        await session.flush()
        return public(record)


class Review(BaseModel):
    status: Literal["active", "disabled", "rejected"]


@router.post("/{experience_id}/review")
async def review(
    experience_id: UUID, payload: Review, request: Request, user: CurrentUserDependency
):
    async with database(request).session() as session:
        record = await owned(session, user, experience_id)
        record.history = [
            *record.history,
            dict(
                previous=record.status,
                status=payload.status,
                at=datetime.now(UTC).isoformat(),
                event="human_review",
                reviewer=user.id,
                independently_validated=False,
            ),
        ]
        record.status = payload.status
        return public(record)


@router.post("/generate")
async def generate(payload: FeedbackInput, request: Request, user: CurrentUserDependency):
    if user.is_guest:
        raise HTTPException(403, "请使用个人账号保存经验")
    source = await trace(request, user, payload.source_trace_id)
    reference = build_analysis_reference(source.id, source.output_data)
    if reference is None:
        raise HTTPException(422, "来源分析缺少可核验的工具摘要")
    agent = request.app.state.agent
    reflect = getattr(getattr(agent, "model", None), "reflect_experience", None)
    if reflect is None:
        raise HTTPException(503, "当前模型未启用经验提炼")
    try:
        reflection = await reflect(
            {"analysis": reference.model_dump(mode="json"), "scientist_feedback": payload.feedback}
        )
    except AgentModelError as exc:
        raise HTTPException(502, str(exc)) from exc
    if not reflection.reusable:
        return {"created": False, "reason": reflection.rationale}
    from pydantic import ValidationError

    try:
        draft = ExperienceDraft(
            source_trace_id=source.id,
            feedback=payload.feedback,
            guidance=reflection.guidance,
            keywords=reflection.keywords,
        )
    except ValidationError as exc:
        raise HTTPException(502, "模型生成的经验不满足范围要求，请重新尝试") from exc
    async with database(request).session() as session:
        usage = reflection.usage
        record = FeedbackExperience(
            user_id=user.id,
            **draft.model_dump(),
            history=[
                {
                    "event": "model_generated",
                    "model": agent.model.name,
                    "rationale": reflection.rationale,
                    "usage": usage.model_dump(mode="json")
                    if hasattr(usage, "model_dump")
                    else usage,
                    "at": datetime.now(UTC).isoformat(),
                }
            ],
        )
        session.add(record)
        await session.flush()
        return {"created": True, "experience": public(record)}


@router.delete("/{experience_id}")
async def delete_experience(experience_id: UUID, request: Request, user: CurrentUserDependency):
    # 逻辑删除保留审核来源；历史 Trace 已保存的经验快照不变。
    async with database(request).session() as session:
        record = await owned(session, user, experience_id)
        record.history = [
            *record.history,
            dict(
                event="deleted",
                previous=record.status,
                actor=user.id,
                at=datetime.now(UTC).isoformat(),
            ),
        ]
        record.status = "deleted"
        return {"deleted": True}
