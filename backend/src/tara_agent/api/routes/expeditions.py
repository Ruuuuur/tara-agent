"""登录后的跨航次数据目录和样本查询。"""

from fastapi import APIRouter, HTTPException, Request

from tara_agent.analysis.expedition_samples import (
    ExpeditionQuery,
    ExpeditionResult,
    ExpeditionSnapshotChanged,
    query_expedition_samples,
)
from tara_agent.api.dependencies import CurrentUserDependency
from tara_agent.data.expeditions import ExpeditionCatalog, ExpeditionSnapshot, pending_catalog

router = APIRouter(prefix="/expeditions", tags=["expeditions"])


@router.get("", response_model=ExpeditionCatalog)
def catalog(request: Request, _: CurrentUserDependency) -> ExpeditionCatalog:
    snapshot: ExpeditionSnapshot | None = request.app.state.expedition_snapshot
    return snapshot.catalog() if snapshot is not None else pending_catalog()


@router.post("/samples/query", response_model=ExpeditionResult)
def query(query: ExpeditionQuery, request: Request, _: CurrentUserDependency) -> ExpeditionResult:
    snapshot: ExpeditionSnapshot | None = request.app.state.expedition_snapshot
    if snapshot is None:
        raise HTTPException(status_code=503, detail="Expedition data are not configured.")
    try:
        return query_expedition_samples(snapshot, query)
    except ExpeditionSnapshotChanged as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
