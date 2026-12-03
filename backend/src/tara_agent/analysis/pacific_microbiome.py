"""用作者发布的相对丰度查询 Tara Pacific 微生物的组成和检出。"""

import polars as pl
from pydantic import Field

from tara_agent.analysis.expedition_samples import (
    ExpeditionFilters,
    ExpeditionSnapshotChanged,
    SampleID,
    predicates,
)
from tara_agent.data.expeditions import (
    Contract,
    Expedition,
    ExpeditionSnapshot,
    PacificProfileSource,
    SourceVersion,
)
from tara_agent.data.pacific_profiles import PACIFIC_PROFILE_METHOD, PacificHabitat
from tara_agent.domain.contracts import DataProvenance, ResultMetadata, ResultWarning


class PacificMicrobiomeQuery(ExpeditionFilters):
    habitats: list[PacificHabitat] | None = Field(default=None, min_length=1, max_length=6)
    station_ids: list[SampleID] | None = Field(
        default=None, min_length=1, max_length=100,
        description="Exact Pacific station IDs from query_expedition_samples. No inferred IDs.",
    )
    motu_ids: list[SampleID] | None = Field(
        default=None, min_length=1, max_length=20,
        description="Exact published mOTU IDs, such as IDs returned by an earlier query.",
    )
    top_n: int = Field(default=5, ge=1, le=20, description="Limit per habitat for top mOTUs.")


class PacificCoverage(Contract):
    habitat: PacificHabitat
    matched_samples: int
    profiled_samples: int
    missing_profiles: int


class PacificAbundance(Contract):
    habitat: PacificHabitat
    motu_id: str
    taxon_label: str | None
    detected_samples: int
    mean_relative_abundance: float
    prevalence: float


class PacificMicrobiomeResult(Contract):
    snapshot_id: str
    method_version: str = PACIFIC_PROFILE_METHOD
    source: PacificProfileSource
    sample_source: SourceVersion
    summaries: list[PacificCoverage]
    groups: list[PacificAbundance]
    metadata: ResultMetadata


def query_pacific_microbiome(
    snapshot: ExpeditionSnapshot, query: PacificMicrobiomeQuery,
) -> PacificMicrobiomeResult:
    if query.snapshot_id and query.snapshot_id != snapshot.snapshot_id:
        raise ExpeditionSnapshotChanged(
            "Expedition data version changed. Start from the first page."
        )
    source = snapshot.manifest.pacific_microbiome
    if source is None:
        raise ValueError("Tara Pacific microbiome profiles are not enabled.")
    paths = snapshot.pacific_profile_paths
    sample_source = snapshot.manifest.sources[Expedition.PACIFIC].source
    conditions = list(predicates(query).values())
    if query.sample_ids:
        conditions.append(pl.col("sample_id").is_in(query.sample_ids))
    if query.station_ids:
        conditions.append(pl.col("station_id").is_in(query.station_ids))
    samples = pl.scan_parquet(snapshot.paths[Expedition.PACIFIC])
    if conditions:
        samples = samples.filter(*conditions)
    covered = pl.scan_parquet(paths["samples"]).join(
        samples.select("sample_id"), on="sample_id", how="semi"
    )
    if query.habitats:
        covered = covered.filter(pl.col("habitat").is_in(query.habitats))
    covered = covered.collect()
    counts = {
        row["habitat"]: (row["len"], row["profiled"])
        for row in covered.group_by("habitat").agg(
            pl.len(), pl.col("profile_available").sum().alias("profiled")
        ).to_dicts()
    }
    habitats = set(query.habitats) if query.habitats is not None else set(counts)
    summaries = [
        PacificCoverage(
            habitat=habitat, matched_samples=matched, profiled_samples=profiled,
            missing_profiles=matched - profiled,
        )
        for habitat in sorted(habitats)
        for matched, profiled in [counts.get(habitat, (0, 0))]
    ]
    usable = covered.filter(pl.col("profile_available")).select("sample_id", "habitat")
    # unassigned 是未分配信号汇总，不是一个类群。保留发布方原始比例的分母。
    measurements = pl.scan_parquet(paths["abundance"]).filter(pl.col("motu_id") != "unassigned")
    units = pl.scan_parquet(paths["units"]).filter(pl.col("motu_id") != "unassigned")
    unknown = []
    if query.motu_ids is not None:
        units = units.filter(pl.col("motu_id").is_in(query.motu_ids))
        known = set(units.select("motu_id").collect().get_column("motu_id"))
        unknown = sorted(set(query.motu_ids) - known)
        measurements = measurements.filter(pl.col("motu_id").is_in(sorted(known)))
    signals = (
        measurements.join(usable.lazy(), on="sample_id")
        .group_by("habitat", "motu_id")
        .agg(pl.len().alias("detected_samples"), pl.col("relative_abundance").sum().alias("total"))
    )
    denominators = usable.group_by("habitat").len(name="denominator").lazy()
    if query.motu_ids is None:
        ranked = signals.join(denominators, on="habitat").join(units, on="motu_id")
    else:
        # 查询指定且存在的 mOTU 时，保留其未检出组；缺失表的组仍不参与统计。
        ranked = units.join(denominators, how="cross").join(
            signals, on=("habitat", "motu_id"), how="left"
        ).with_columns(pl.col("detected_samples", "total").fill_null(0))
    ranked = ranked.with_columns(
        (pl.col("total") / pl.col("denominator")).alias("mean_relative_abundance"),
        (pl.col("detected_samples") / pl.col("denominator")).alias("prevalence"),
    ).sort(
        "habitat", "mean_relative_abundance", "motu_id", descending=[False, True, False]
    )
    if query.motu_ids is None:
        ranked = ranked.group_by("habitat", maintain_order=True).head(query.top_n)
    groups = [
        PacificAbundance.model_validate(row)
        for row in ranked.select(*PacificAbundance.model_fields).collect().to_dicts()
    ]
    warnings = [
        ResultWarning(
            code="pacific_profile_interpretation",
            message="按样本等权汇总相对测序信号。均值和检出率以具有可用丰度的样本数为分母。未分配信号不参加类群排名，保留原始比例。",
        )
    ]
    missing = sum(group.missing_profiles for group in summaries)
    if missing:
        warnings.append(ResultWarning(
            code="pacific_profile_missing",
            message="已排除丰度数据缺失的样本。",
            details={"excluded_samples": missing},
        ))
    if unknown:
        warnings.append(ResultWarning(
            code="pacific_motu_unknown",
            message="部分指定的 mOTU 编号在此数据版本中找不到。",
            details={"motu_ids": unknown},
        ))
    if any(not group.taxon_label for group in groups):
        warnings.append(ResultWarning(
            code="pacific_motu_labels",
            message="部分 mOTU 仅显示来源编号，发布的 RMD 分类映射未提供可用名称。",
        ))
    return PacificMicrobiomeResult(
        snapshot_id=snapshot.snapshot_id, source=source, sample_source=sample_source,
        summaries=summaries, groups=groups,
        metadata=ResultMetadata(
            provenance=DataProvenance(
                source_datasets=[source.filename, sample_source.filename, *sorted(
                    set(source.files) - {source.filename}
                )],
                sample_count=usable.height,
                excluded_sample_count=missing,
                filters=query.model_dump(mode="json", exclude_none=True, exclude={"snapshot_id"}),
            ),
            warnings=warnings,
        ),
    )
