"""共享跨航次样本筛选与分航次描述统计。"""

from datetime import date
from typing import Annotated

import polars as pl
from pydantic import Field, model_validator

from tara_agent.analysis.models import Page
from tara_agent.data.expeditions import (
    SNAPSHOT_ID,
    CatalogSource,
    Contract,
    Expedition,
    ExpeditionSample,
    ExpeditionSnapshot,
    Medium,
)
from tara_agent.domain.contracts import DataProvenance, ResultMetadata, ResultWarning

Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]
Depth = Annotated[float, Field(ge=0)]
SampleID = Annotated[str, Field(min_length=1, max_length=256)]


class BoundingBox(Contract):
    west: Longitude = Field(description="Western boundary in signed degrees; west is negative.")
    south: Latitude
    east: Longitude = Field(description="Eastern boundary in signed degrees; west is negative.")
    north: Latitude

    @model_validator(mode="after")
    def ordered_latitudes(self) -> "BoundingBox":
        if self.south > self.north:
            raise ValueError("south must not exceed north")
        return self


class ExpeditionFilters(Contract):
    sample_ids: list[SampleID] | None = Field(default=None, min_length=1, max_length=100)
    media: list[Medium] | None = Field(default=None, min_length=1, max_length=len(Medium))
    date_from: date | None = None
    date_to: date | None = None
    bbox: BoundingBox | None = Field(
        default=None,
        description=(
            "Inclusive signed coordinates in [-180, 180] longitude. For 120°E to 145°W "
            "set west=120, east=-145. West greater than east crosses 180°; do not reorder."
        ),
    )
    depth_min_m: Depth | None = None
    depth_max_m: Depth | None = None
    snapshot_id: str | None = Field(default=None, pattern=f"^{SNAPSHOT_ID}$")

    @model_validator(mode="after")
    def ordered_bounds(self) -> "ExpeditionFilters":
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must not exceed date_to")
        if (
            self.depth_min_m is not None
            and self.depth_max_m is not None
            and self.depth_min_m > self.depth_max_m
        ):
            raise ValueError("depth_min_m must not exceed depth_max_m")
        return self


class ExpeditionQuery(ExpeditionFilters):
    expeditions: list[Expedition] | None = Field(default=None, min_length=1, max_length=3)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)
    limit: int = Field(default=25, ge=1, le=100)


class MissingExclusions(Contract):
    total: int
    coordinates: int
    depth: int
    medium: int
    date: int


class ExpeditionSummary(CatalogSource):
    matched_samples: int | None = None
    known_stations: int | None = None
    date_from: date | None = None
    date_to: date | None = None
    excluded_missing: MissingExclusions | None = None


class ExpeditionResult(Contract):
    snapshot_id: str
    items: list[ExpeditionSample]
    page: Page
    summaries: list[ExpeditionSummary]
    metadata: ResultMetadata


class ExpeditionSnapshotChanged(ValueError):
    pass


def predicates(query: ExpeditionFilters) -> dict[str, pl.Expr]:
    conditions = {}
    if query.bbox is not None:
        west, east = query.bbox.west, query.bbox.east
        longitude = pl.col("longitude")
        longitudes = (
            longitude.is_between(west, east)
            if west <= east
            else (longitude >= west) | (longitude <= east)
        )
        coordinates = pl.col("latitude").is_not_null() & longitude.is_not_null()
        conditions["coordinates"] = (
            pl.when(coordinates)
            .then(pl.col("latitude").is_between(query.bbox.south, query.bbox.north) & longitudes)
            .otherwise(None)
        )
    if query.media is not None:
        conditions["medium"] = pl.col("medium").is_in(query.media)
    if query.date_from is not None or query.date_to is not None:
        dates = pl.col("date")
        conditions["date"] = dates.is_between(
            query.date_from or date.min, query.date_to or date.max
        )
    if query.depth_min_m is not None or query.depth_max_m is not None:
        lower = pl.col("depth_min_m")
        upper = pl.col("depth_max_m")
        checks = [lower.is_not_null() & upper.is_not_null()]
        if query.depth_min_m is not None:
            checks.append(lower >= query.depth_min_m)
        if query.depth_max_m is not None:
            checks.append(upper <= query.depth_max_m)
        conditions["depth"] = pl.when(checks[0]).then(pl.all_horizontal(checks[1:])).otherwise(None)
    return conditions


def query_expedition_samples(
    snapshot: ExpeditionSnapshot,
    query: ExpeditionQuery,
) -> ExpeditionResult:
    if query.snapshot_id and query.snapshot_id != snapshot.snapshot_id:
        raise ExpeditionSnapshotChanged(
            "Expedition data version changed. Start from the first page."
        )
    selected = set(query.expeditions) if query.expeditions else set(snapshot.paths)
    available = snapshot.catalog().sources
    predicates_by_field = predicates(query)
    filters = list(predicates_by_field.values())
    known_match = pl.all_horizontal([test.fill_null(True) for test in filters]) if filters else None
    matching = pl.all_horizontal(filters) if filters else pl.col("sample_id").is_not_null()
    summaries = []
    frames = []
    for entry in available:
        if entry.expedition not in selected:
            continue
        if entry.source is None:
            summaries.append(ExpeditionSummary(expedition=entry.expedition, status="pending"))
            continue
        frame = pl.scan_parquet(snapshot.paths[entry.expedition])
        if query.sample_ids is not None:
            frame = frame.filter(pl.col("sample_id").is_in(query.sample_ids))
        filtered = frame.filter(matching)
        matched, stations, first, last = (
            filtered.select(
                pl.len(),
                pl.col("station_id").drop_nulls().n_unique(),
                pl.col("date").min().alias("first"),
                pl.col("date").max().alias("last"),
            )
            .collect()
            .row(0)
        )
        exclusions = dict.fromkeys(MissingExclusions.model_fields, 0)
        if known_match is not None:
            # 仅将其他已知条件未排除的记录计入缺失统计；同一记录可能缺多个字段。
            exclusions.update(
                frame.select(
                    (known_match & pl.any_horizontal([test.is_null() for test in filters]))
                    .sum()
                    .alias("total"),
                    *(
                        (known_match & test.is_null()).sum().alias(field)
                        for field, test in predicates_by_field.items()
                    ),
                )
                .collect()
                .row(0, named=True)
            )
        summaries.append(
            ExpeditionSummary(
                expedition=entry.expedition,
                status="ready",
                source=entry.source,
                matched_samples=matched,
                known_stations=stations,
                date_from=first,
                date_to=last,
                excluded_missing=MissingExclusions(**exclusions),
            )
        )
        frames.append(filtered)
    total = sum(summary.matched_samples or 0 for summary in summaries)
    items = (
        pl.concat(frames)
        .sort("expedition", "sample_id")
        .slice(query.offset, query.limit)
        .collect()
        .to_dicts()
        if frames
        else []
    )
    warnings = [
        ResultWarning(
            code="sampling_design_differs",
            message="统计仅描述目录中的样本记录和已知站点。各航次的采样设计不同。",
        )
    ]
    if any(summary.status == "pending" for summary in summaries):
        warnings.append(
            ResultWarning(
                code="expedition_pending",
                message="请求的航次尚未接入，无法提供该航次的统计。",
            )
        )
    return ExpeditionResult(
        snapshot_id=snapshot.snapshot_id,
        items=[ExpeditionSample.model_validate(item) for item in items],
        page=Page(limit=query.limit, offset=query.offset, total=total),
        summaries=summaries,
        metadata=ResultMetadata(
            provenance=DataProvenance(
                source_datasets=[
                    summary.source.filename for summary in summaries if summary.source
                ],
                sample_count=total,
                excluded_sample_count=sum(
                    summary.source.sample_count - summary.matched_samples
                    for summary in summaries
                    if summary.source is not None and summary.matched_samples is not None
                ),
                filters=query.model_dump(
                    mode="json",
                    exclude_none=True,
                    exclude={"limit", "offset", "snapshot_id"},
                ),
            ),
            warnings=warnings,
        ),
    )
