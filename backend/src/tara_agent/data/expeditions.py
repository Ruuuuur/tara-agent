"""跨航次样本契约和不可变快照读取。"""

import hashlib
import json
import re
from datetime import date as Date
from enum import StrEnum
from pathlib import Path
from typing import Literal

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from tara_agent.data.pacific_profiles import PACIFIC_PROFILE_SCHEMAS
from tara_agent.data.read_manifest import sha256

SCHEMA_VERSION = 1
SNAPSHOT_ID = r"exp-[0-9a-f]{24}"
SHA256 = r"^[0-9a-f]{64}$"


class Expedition(StrEnum):
    OCEANS = "tara_oceans"
    PACIFIC = "tara_pacific"
    CORAL = "tara_coral"


class Medium(StrEnum):
    SEAWATER = "seawater"
    PLANKTON = "plankton"
    CORAL = "coral"
    SEDIMENT = "sediment"
    OTHER = "other"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


class ExpeditionSample(Contract):
    expedition: Expedition
    sample_id: str = Field(min_length=1, max_length=256)
    station_id: str | None = Field(default=None, max_length=256)
    station_kind: Literal["station", "open_ocean_station", "reef_site"] | None = None
    event_id: str | None = Field(default=None, max_length=256)
    date: Date | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    depth_min_m: float | None = Field(default=None, ge=0)
    depth_max_m: float | None = Field(default=None, ge=0)
    depth_label: str | None = Field(default=None, max_length=256)
    medium: Medium | None = None
    material_label: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def paired_fields(self) -> "ExpeditionSample":
        for first, second in (
            (self.station_id, self.station_kind),
            (self.depth_min_m, self.depth_max_m),
        ):
            if (first is None) != (second is None):
                raise ValueError("station and depth fields must be supplied in pairs")
        if self.depth_min_m is not None and self.depth_min_m > self.depth_max_m:
            raise ValueError("depth_min_m must not exceed depth_max_m")
        return self


SAMPLE_SCHEMA = {
    name: pl.Date
    if name == "date"
    else pl.Float64
    if name in {"latitude", "longitude", "depth_min_m", "depth_max_m"}
    else pl.String
    for name in ExpeditionSample.model_fields
}


class SourceVersion(Contract):
    reference_url: HttpUrl
    version: str = Field(min_length=1, max_length=160)
    filename: str = Field(min_length=1, max_length=255)
    sha256: str = Field(pattern=SHA256)
    mapping_version: str = Field(min_length=1, max_length=80)
    sample_count: int = Field(gt=0)

    @model_validator(mode="after")
    def public_link(self) -> "SourceVersion":
        url = self.reference_url
        if url.scheme != "https" or url.username or url.password or url.query or url.fragment:
            raise ValueError("reference_url must be an HTTPS citation without credentials or query")
        if Path(self.filename).name != self.filename:
            raise ValueError("filename must be a basename")
        return self


class SnapshotEntry(Contract):
    source: SourceVersion
    redistributable: bool
    parquet_sha256: str = Field(pattern=SHA256)


class PacificProfileSource(SourceVersion):
    available_sample_count: int = Field(ge=0)
    files: dict[str, str]
    artifacts: dict[str, str]

    @model_validator(mode="after")
    def validate_files(self) -> "PacificProfileSource":
        if self.available_sample_count > self.sample_count:
            raise ValueError("Pacific profile coverage exceeds sample count")
        if self.files.get(self.filename) != self.sha256:
            raise ValueError("Pacific profile checksum is missing from the source files")
        if self.artifacts.keys() != PACIFIC_PROFILE_SCHEMAS.keys() or any(
            not re.fullmatch(SHA256, digest)
            for digest in (*self.files.values(), *self.artifacts.values())
        ):
            raise ValueError("invalid Pacific profile file manifest")
        if any(Path(name).name != name for name in self.files):
            raise ValueError("Pacific profile source files must be basenames")
        return self


class SnapshotManifest(Contract):
    schema_version: Literal[1] = SCHEMA_VERSION
    sources: dict[Expedition, SnapshotEntry]
    pacific_microbiome: PacificProfileSource | None = None

    @model_validator(mode="after")
    def baseline_sources(self) -> "SnapshotManifest":
        for source in (Expedition.OCEANS, Expedition.PACIFIC):
            if source not in self.sources or not self.sources[source].redistributable:
                raise ValueError("Oceans and Pacific public samples are required")
        return self

    @property
    def snapshot_id(self) -> str:
        canonical = json.dumps(
            self.model_dump(mode="json", exclude_none=True), sort_keys=True, separators=(",", ":")
        )
        return "exp-" + hashlib.sha256(canonical.encode()).hexdigest()[:24]


class CatalogSource(Contract):
    expedition: Expedition
    status: Literal["ready", "pending"]
    source: SourceVersion | None = None


class ExpeditionCatalog(Contract):
    snapshot_id: str | None = None
    sources: list[CatalogSource]
    pacific_microbiome: PacificProfileSource | None = None


def contained_path(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("expedition snapshot file is outside its data root")
    return path


class ExpeditionSnapshot:
    """读取一个固定版本，网页和 MCP 共用；摘要校验只在打开快照时运行。"""

    def __init__(self, root: Path, snapshot_id: str | None = None) -> None:
        if snapshot_id is None:
            snapshot_id = contained_path(root, "ACTIVE").read_text(encoding="utf-8").strip()
        if not re.fullmatch(SNAPSHOT_ID, snapshot_id):
            raise ValueError("invalid expedition snapshot ID")
        self.directory = contained_path(root, snapshot_id)
        manifest = contained_path(self.directory, "manifest.json")
        self.manifest = SnapshotManifest.model_validate_json(manifest.read_bytes())
        if self.manifest.snapshot_id != snapshot_id:
            raise ValueError("expedition snapshot ID does not match its manifest")
        self.snapshot_id = snapshot_id
        self.paths: dict[Expedition, Path] = {}
        for expedition, entry in self.manifest.sources.items():
            path = contained_path(self.directory, f"{expedition}.parquet")
            if sha256(path) != entry.parquet_sha256:
                raise ValueError(f"expedition artifact checksum mismatch: {expedition}")
            frame = pl.scan_parquet(path)
            if frame.collect_schema() != pl.Schema(SAMPLE_SCHEMA):
                raise ValueError(f"invalid expedition artifact schema: {expedition}")
            counts = (
                frame.select(
                    pl.len(),
                    pl.col("sample_id").n_unique().alias("unique_ids"),
                    (pl.col("expedition") == expedition)
                    .all(ignore_nulls=False)
                    .alias("expedition_ok"),
                    (pl.col("sample_id").str.len_chars() > 0)
                    .all(ignore_nulls=False)
                    .alias("ids_ok"),
                )
                .collect()
                .row(0)
            )
            if counts != (entry.source.sample_count, entry.source.sample_count, True, True):
                raise ValueError(f"invalid expedition artifact identity or count: {expedition}")
            if entry.redistributable:
                self.paths[expedition] = path

        self.pacific_profile_paths: dict[str, Path] = {}
        if (profiles := self.manifest.pacific_microbiome) is not None:
            for key, schema in PACIFIC_PROFILE_SCHEMAS.items():
                path = contained_path(self.directory, f"pacific_microbiome_{key}.parquet")
                if sha256(path) != profiles.artifacts[key]:
                    raise ValueError(f"Pacific profile artifact checksum mismatch: {key}")
                if pl.scan_parquet(path).collect_schema() != pl.Schema(schema):
                    raise ValueError(f"invalid Pacific profile artifact schema: {key}")
                self.pacific_profile_paths[key] = path

    def catalog(self) -> ExpeditionCatalog:
        return ExpeditionCatalog(
            snapshot_id=self.snapshot_id,
            pacific_microbiome=self.manifest.pacific_microbiome,
            sources=[
                CatalogSource(
                    expedition=expedition,
                    status="ready",
                    source=self.manifest.sources[expedition].source,
                )
                if expedition in self.paths
                else CatalogSource(expedition=expedition, status="pending")
                for expedition in Expedition
            ],
        )


def pending_catalog() -> ExpeditionCatalog:
    return ExpeditionCatalog(
        sources=[
            CatalogSource(expedition=expedition, status="pending") for expedition in Expedition
        ]
    )
