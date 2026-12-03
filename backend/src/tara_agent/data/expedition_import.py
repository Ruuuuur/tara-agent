"""离线构建、校验与激活航次元数据。原始文件只读，运行时使用独立 Parquet 快照。"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

import polars as pl

from tara_agent.data.expeditions import (
    SAMPLE_SCHEMA,
    Expedition,
    ExpeditionSample,
    ExpeditionSnapshot,
    Medium,
    SnapshotEntry,
    SnapshotManifest,
    SourceVersion,
)
from tara_agent.data.pacific_profile_import import prepare_profiles
from tara_agent.data.read_manifest import sha256
from tara_agent.data.reader import ProcessedDataReader

PACIFIC_MD5 = "f68e9c629df7b9d91a4340a81d14d57e"
PACIFIC_DOI = "https://doi.org/10.5281/zenodo.6299409"
OCEANS_REFERENCE = "https://tara-expeditions-euk-metab.gitlab.io/vade-mecum/oceans.html"
MISSING = {"", "na", "nan", "n/a", "nav", "npr", "nac", "nap", "none", "not available"}
PACIFIC_COLUMNS = {
    "sample_id": "sample-id_source",
    "design": "sampling-design_label",
    "event_id": "sampling-event_label",
    "date": "sampling-event_datetime-utc_start_yyyy-mm-ddThh:mm:ssZ00",
    "latitude": "sampling-event_latitude_start_dd.dddddd",
    "longitude": "sampling-event_longitude_start_ddd.dddddd",
    "depth_label": "sampling-event_depth-below-sea-surface_nominal",
    "depth_min_m": "sampling-event_depth-below-sea-surface_min_metre",
    "depth_max_m": "sampling-event_depth-below-sea-surface_max_metre",
    "material_label": "sample-material_label",
}
PACIFIC_MEDIA = {
    "SEAWATER": Medium.SEAWATER,
    "PLANKTON": Medium.PLANKTON,
    "CORAL": Medium.CORAL,
    "SEDIMENT": Medium.SEDIMENT,
    **dict.fromkeys(
        (
            "AEROSOL",
            "CCALGAE",
            "MALGAE",
            "FISH",
            "FISH-GILL",
            "FISH-GUT",
            "PLASTIC",
            "SEAGRASS",
            "HYDROZOA",
            "ECHINOD",
        ),
        Medium.OTHER,
    ),
}


def present(value: str | None) -> str | None:
    if value is None or value.strip().casefold() in MISSING:
        return None
    return value.strip()


def number(value: str | None) -> float | None:
    value = present(value)
    return float(value) if value is not None else None


def sampling_date(value: str | None) -> date | None:
    value = present(value)
    return datetime.fromisoformat(value.replace("Z+00", "+00:00")).date() if value else None


def oceans_samples(reader: ProcessedDataReader) -> Iterable[ExpeditionSample]:
    columns = (
        "sample_id_pangaea",
        "station",
        "event_date",
        "event_latitude",
        "event_longitude",
        "depth_nominal",
        "depth",
        "sample_material",
        "size_fraction",
    )
    for row in reader.scan_context().select(*columns).collect().iter_rows(named=True):
        depth_label = present(row["depth_nominal"])
        match = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*[-–]\s*(\d+(?:\.\d+)?))?", depth_label or "")
        lo, hi = (float(match[1]), float(match[2] or match[1])) if match else (None, None)
        station = present(row["station"])
        raw = present(row["sample_material"])
        # 这份 Oceans 缓存是浮游生物条形码样本背景；粒径级样本归为 plankton。
        # FSW 或缺失粒径的记录没有足够依据纳入这一类。
        medium = (
            Medium.PLANKTON
            if raw and row["depth"] not in {"FSW", "ZZZ"} and present(row["size_fraction"])
            else None
        )
        yield ExpeditionSample(
            expedition=Expedition.OCEANS,
            sample_id=row["sample_id_pangaea"],
            station_id=station,
            station_kind="station" if station else None,
            date=row["event_date"].date() if row["event_date"] else None,
            latitude=row["event_latitude"],
            longitude=row["event_longitude"],
            depth_min_m=lo,
            depth_max_m=hi,
            depth_label=depth_label,
            medium=medium,
            material_label=raw,
        )


def read_tsv(path: Path, required: Iterable[str]) -> Iterable[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, delimiter="\t", strict=True)
        names = next(rows, [])
        # Pacific 在字段名之前有一行列序号。按字段名定位，不依赖物理列位置。
        if names and all(value == str(i) for i, value in enumerate(names, 1)):
            names = next(rows, [])
        if not set(required) <= set(names) or len(names) != len(set(names)):
            raise ValueError(f"{path.name}: missing or duplicate TSV columns")
        for values in rows:
            if not values or all(not value.strip() for value in values):
                continue
            if len(values) != len(names):
                raise ValueError(f"{path.name}:{rows.line_num}: unexpected TSV column count")
            yield dict(zip(names, values, strict=True))


def pacific_samples(path: Path) -> Iterable[ExpeditionSample]:
    for raw in read_tsv(path, PACIFIC_COLUMNS.values()):
        row = {key: present(raw[column]) for key, column in PACIFIC_COLUMNS.items()}
        design = re.fullmatch(r"(OA\d{3})-(I\d{2})-(S\d{2})-C\d{3}", row["design"] or "")
        station = None
        kind = None
        if design and design[2] not in {"I00", "I99"} and design[3] not in {"S00", "S99"}:
            station, kind = f"{design[2]}-{design[3]}", "reef_site"
        elif design and design[1] not in {"OA000", "OA999"}:
            station, kind = design[1], "open_ocean_station"
        lo, hi = number(row["depth_min_m"]), number(row["depth_max_m"])
        # 源表存在反向深度区间；保留原始标签，避免交换端点来补造深度。
        if lo is None or hi is None or not 0 <= lo <= hi:
            lo, hi = None, None
        yield ExpeditionSample(
            expedition=Expedition.PACIFIC,
            sample_id=row["sample_id"],
            station_id=station,
            station_kind=kind,
            event_id=row["event_id"],
            date=sampling_date(row["date"]),
            latitude=number(row["latitude"]),
            longitude=number(row["longitude"]),
            depth_min_m=lo,
            depth_max_m=hi,
            depth_label=row["depth_label"],
            medium=PACIFIC_MEDIA.get(row["material_label"]),
            material_label=row["material_label"],
        )


def coral_samples(path: Path) -> Iterable[ExpeditionSample]:
    """维护者按实际来源字段映射到规范 TSV，后续版本复用同一校验契约。"""
    columns = [column for column in SAMPLE_SCHEMA if column != "expedition"]
    for raw in read_tsv(path, columns):
        row = {name: present(raw[name]) for name in columns}
        for field in ("latitude", "longitude", "depth_min_m", "depth_max_m"):
            row[field] = number(row[field])
        yield ExpeditionSample(expedition=Expedition.CORAL, **row)


def write_source(
    directory: Path,
    expedition: Expedition,
    samples: Iterable[ExpeditionSample],
    *,
    reference: str,
    version: str,
    filename: str,
    digest: str,
    mapping: str,
    redistributable: bool = True,
) -> SnapshotEntry:
    path = directory / f"{expedition}.parquet"
    frame = pl.DataFrame(
        (sample.model_dump() for sample in samples), schema=SAMPLE_SCHEMA, orient="row"
    )
    ids = frame.get_column("sample_id")
    if not frame.height or ids.n_unique() != frame.height:
        raise ValueError(f"{expedition}: empty dataset or duplicate source sample IDs")
    if any(not value.strip() or value != value.strip() for value in ids):
        raise ValueError(f"{expedition}: invalid source sample ID")
    frame.sort("sample_id").write_parquet(path)
    return SnapshotEntry(
        source=SourceVersion(
            reference_url=reference,
            version=version,
            filename=filename,
            sha256=digest,
            mapping_version=mapping,
            sample_count=frame.height,
        ),
        parquet_sha256=sha256(path),
        redistributable=redistributable,
    )


def prepare(
    root: Path,
    oceans_dir: Path,
    pacific_file: Path,
    coral: tuple[Path, str, str, bool] | None = None,
    pacific_profiles: Path | None = None,
) -> str:
    with pacific_file.open("rb") as stream:
        if (
            hashlib.file_digest(stream, lambda: hashlib.md5(usedforsecurity=False)).hexdigest()
            != PACIFIC_MD5
        ):
            raise ValueError("Pacific provenance TSV does not match Zenodo 6299409 MD5")
    reader = ProcessedDataReader(oceans_dir)
    context = reader.manifest.sources["context_general"]
    artifact = reader.manifest.artifacts["context"]
    artifact_path = reader.processed_dir / reader.manifest.generation / artifact.relative_path
    if sha256(artifact_path) != artifact.sha256:
        raise ValueError("Oceans context Parquet does not match its core manifest")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=root) as folder:
        staging = Path(folder)
        sources = {
            Expedition.OCEANS: write_source(
                staging,
                Expedition.OCEANS,
                oceans_samples(reader),
                reference=OCEANS_REFERENCE,
                version=reader.manifest.generation,
                filename=context.filename,
                digest=context.sha256,
                mapping="oceans-metadata-v1",
            ),
            Expedition.PACIFIC: write_source(
                staging,
                Expedition.PACIFIC,
                pacific_samples(pacific_file),
                reference=PACIFIC_DOI,
                version="20220131d",
                filename="TARA-PACIFIC_samples-provenance_20220131d.tsv",
                digest=sha256(pacific_file),
                mapping="pacific-metadata-v1",
            ),
        }
        if coral is not None:
            path, reference, version, redistributable = coral
            sources[Expedition.CORAL] = write_source(
                staging,
                Expedition.CORAL,
                coral_samples(path),
                reference=reference,
                version=version,
                filename=path.name,
                digest=sha256(path),
                mapping="coral-normalized-tsv-v1",
                redistributable=redistributable,
            )
        profiles = None
        if pacific_profiles is not None:
            accession_column = "sample-id_biosamples"
            provenance: dict[str, str] = {}
            ambiguous: set[str] = set()
            for row in read_tsv(pacific_file, (accession_column, PACIFIC_COLUMNS["sample_id"])):
                if accession := present(row[accession_column]):
                    if accession in provenance:
                        ambiguous.add(accession)
                    provenance[accession] = row[PACIFIC_COLUMNS["sample_id"]].strip()
            for accession in ambiguous:
                del provenance[accession]
            profiles = prepare_profiles(pacific_profiles, staging, provenance)
        manifest = SnapshotManifest(sources=sources, pacific_microbiome=profiles)
        # 在暂存区完整验证后再发布不可变目录。不覆盖同版本的已有快照。
        candidate = staging / manifest.snapshot_id
        candidate.mkdir()
        for artifact in staging.glob("*.parquet"):
            artifact.rename(candidate / artifact.name)
        (candidate / "manifest.json").write_text(
            manifest.model_dump_json(indent=2, exclude_none=True) + "\n", encoding="utf-8"
        )
        ExpeditionSnapshot(staging, manifest.snapshot_id)
        destination = root / manifest.snapshot_id
        try:
            candidate.rename(destination)
        except OSError:
            if not destination.is_dir():
                raise
            ExpeditionSnapshot(root, manifest.snapshot_id)
        return manifest.snapshot_id


def activate(root: Path, snapshot_id: str) -> ExpeditionSnapshot:
    snapshot = ExpeditionSnapshot(root, snapshot_id)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(snapshot_id + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    try:
        temporary.chmod(0o644)
        temporary.replace(root / "ACTIVE")
    finally:
        temporary.unlink(missing_ok=True)
    return snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("prepare")
    setup.add_argument("--oceans-dir", type=Path, required=True)
    setup.add_argument("--pacific-file", type=Path, required=True)
    setup.add_argument("--pacific-profiles", type=Path)
    setup.add_argument("--coral-file", type=Path)
    setup.add_argument("--coral-source-url")
    setup.add_argument("--coral-version")
    setup.add_argument("--coral-redistributable", action="store_true")
    commands.add_parser("activate").add_argument("snapshot")
    commands.add_parser("verify").add_argument("snapshot", nargs="?")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            coral = (args.coral_file, args.coral_source_url, args.coral_version)
            if (any(coral) or args.coral_redistributable) and not all(coral):
                parser.error("Coral requires a file, source HTTPS URL and version")
            snapshot_id = prepare(
                args.root,
                args.oceans_dir,
                args.pacific_file,
                (*coral, args.coral_redistributable) if all(coral) else None,
                args.pacific_profiles,
            )
            snapshot = ExpeditionSnapshot(args.root, snapshot_id)
        elif args.command == "activate":
            snapshot = activate(args.root, args.snapshot)
        else:
            snapshot = ExpeditionSnapshot(args.root, args.snapshot)
    except (OSError, ValueError, RuntimeError, csv.Error, pl.exceptions.PolarsError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(snapshot.catalog().model_dump(mode="json"), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
