"""用固定版本的公开资料，将 Pacific mOTU 丰度关联到航次样本。"""

import csv
import gzip
import math
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import polars as pl

from tara_agent.data.expeditions import PacificProfileSource
from tara_agent.data.pacific_profiles import (
    PACIFIC_PROFILE_METHOD,
    PACIFIC_PROFILE_SCHEMAS,
    PacificHabitat,
)
from tara_agent.data.read_manifest import sha256

RECORD = "https://zenodo.org/records/17844029"
PROFILE = "RMD-motus-profiles.tsv.gz"
SUPPLEMENT = "supplementary-table-1.xlsx"
MEMBERSHIP = "RMD-motus-membership.tsv"
GENOMES = "genomes-aggregated-summary.tsv"
SOURCE_DIGESTS = {
    PROFILE: "46d04e866b148d153e466d67a45af02126875976abd622014056ad48f2b52e9e",
    SUPPLEMENT: "4b5c527dd37b403a78bf3047a9e1675b36f1f16aa156ac870c2b630518d4f2cc",
    MEMBERSHIP: "3fbf4d8b49493b087f447fbea226ad1136864e7f36f902833da9b46e7c601456",
    GENOMES: "8af9e1806be793d2d83a4277ef4357425f8e7ebb87b8feaab2ceabfcc8c44dd6",
}
HABITATS = {habitat.value.replace("_", " "): habitat for habitat in PacificHabitat}
HABITATS["coral-surrounding water"] = PacificHabitat.CORAL_SURROUNDING_WATER


def _sample_metadata(path: Path) -> list[tuple[str, str, PacificHabitat]]:
    """读取固定版本补充表 1 的珊瑚、海水工作表，按列名识别字段。"""
    records = []
    with ZipFile(path) as book:
        strings = [
            "".join(text.text or "" for text in cell.findall(".//{*}t"))
            for cell in ET.fromstring(book.read("xl/sharedStrings.xml"))
        ]
        for sheet_id in (2, 3):
            sheet = ET.fromstring(book.read(f"xl/worksheets/sheet{sheet_id}.xml"))
            cells = [
                {
                    cell.attrib["r"].rstrip("0123456789"): strings[int(value)]
                    for cell in row
                    if cell.get("t") == "s" and (value := cell.findtext("{*}v")) is not None
                }
                for row in sheet.findall(".//{*}row")
            ]
            columns = {name: key for key, name in cells[0].items()}
            for row in cells[1:]:
                if not row:
                    continue
                published_id = row[columns["sample"]]
                biosample = row[columns["biosample"]]
                habitat = HABITATS[row[columns["biome_group"]].casefold()]
                records.append((published_id, biosample, habitat))
    return records


def _profile_rows(
    path: Path, sample_ids: dict[bytes, str], expected_units: int,
) -> tuple[set[str], set[str], list[tuple[str, str, float]]]:
    """保留所有类群身份，稀疏存储正值；只有完整、可用曲线中的零才可省略。"""
    indices: dict[bytes, int] = {}
    names: list[str] = []
    sample_masks = {key: bytearray((expected_units + 7) // 8) for key in sample_ids}
    counts: Counter[bytes] = Counter()
    missing: Counter[bytes] = Counter()
    positive = []
    with gzip.open(path, "rb") as stream:
        if stream.readline().strip() != b"motu\tsample\tabd\trelabd":
            raise ValueError("invalid Tara Pacific mOTU profile header")
        for line in stream:
            motu, published_id, abundance = line.split(b"\t", 2)
            sample_id = sample_ids.get(published_id)
            if sample_id is None:
                continue
            index = indices.get(motu)
            if index is None:
                index = len(indices)
                if not motu or index >= expected_units:
                    raise ValueError("unexpected Tara Pacific mOTU identifier count")
                indices[motu] = index
                names.append(motu.decode())
            mask = sample_masks[published_id]
            byte, bit = divmod(index, 8)
            if mask[byte] & (1 << bit):
                raise ValueError("duplicate Tara Pacific sample and mOTU pair")
            mask[byte] |= 1 << bit
            counts[published_id] += 1
            value = abundance.split(b"\t", 1)[1].strip()
            if value == b"0":
                continue
            if value == b"NA":
                missing[published_id] += 1
                continue
            relative = float(value)
            if not math.isfinite(relative) or not 0 <= relative <= 1:
                raise ValueError("relative mOTU abundance must be a fraction between 0 and 1")
            if relative:
                positive.append((sample_id, names[index], relative))

    for sample in sample_ids:
        if counts[sample] != expected_units or missing[sample] not in (0, expected_units):
            raise ValueError("incomplete Tara Pacific sample profile")
    usable = {sample_ids[key] for key in sample_ids if not missing[key]}
    return set(names), usable, positive


def _taxon_labels(directory: Path) -> dict[str, str]:
    with (directory / GENOMES).open(encoding="utf-8") as stream:
        lineages = {
            row["genome"]: tuple(row["GTDBTK_TAXONOMY"].split(";"))
            for row in csv.DictReader(stream, delimiter="\t")
            if row["GTDBTK_TAXONOMY"].startswith("d__")
        }
    shared: dict[str, tuple[str, ...]] = {}
    with (directory / MEMBERSHIP).open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            motu = row["motu"]
            if (lineage := lineages.get(row["genome"])) is None:
                continue
            if motu not in shared:
                shared[motu] = lineage
                continue
            # 多个成员分类不一致时，只显示共同的最深命名分类。
            prefix = []
            for left, right in zip(shared[motu], lineage, strict=False):
                if left != right:
                    break
                prefix.append(left)
            shared[motu] = tuple(prefix)
    return {
        motu: names[-1]
        for motu, lineage in shared.items()
        if (names := [rank[3:] for rank in lineage if rank[3:].strip()])
    }


def prepare_profiles(
    directory: Path, staging: Path, provenance: dict[str, str],
) -> PacificProfileSource:
    for name, expected in SOURCE_DIGESTS.items():
        if sha256(directory / name) != expected:
            raise ValueError(f"Pacific mOTU source checksum mismatch: {name}")
    matched = [
        (published_id.encode(), biosample, habitat, provenance.get(biosample))
        for published_id, biosample, habitat in _sample_metadata(directory / SUPPLEMENT)
    ]
    if (
        len(matched) != 1207
        or len({sample for sample, _, _, _ in matched}) != len(matched)
        or len({sample_id for _, _, _, sample_id in matched}) != len(matched)
        or any(sample_id is None for _, _, _, sample_id in matched)
    ):
        raise ValueError("Tara Pacific mOTU samples do not uniquely map to the provenance archive")
    units, usable, rows = _profile_rows(
        directory / PROFILE, {key: sample_id for key, _, _, sample_id in matched}, 37929
    )
    if len(usable) != 1203:
        raise ValueError("unexpected number of usable Tara Pacific mOTU profiles")
    labels = _taxon_labels(directory)
    records = {
        "samples": [
            (sample_id, biosample, habitat, sample_id in usable)
            for _, biosample, habitat, sample_id in matched
        ],
        "units": [(motu, labels.get(motu)) for motu in sorted(units)],
        "abundance": rows,
    }
    digests = {}
    for key, schema in PACIFIC_PROFILE_SCHEMAS.items():
        artifact = staging / f"pacific_microbiome_{key}.parquet"
        frame = pl.DataFrame(records[key], schema=schema, orient="row").sort(next(iter(schema)))
        frame.write_parquet(artifact, row_group_size=32768)
        digests[key] = sha256(artifact)
    return PacificProfileSource(
        reference_url=RECORD,
        version="17844029",
        filename=PROFILE,
        sha256=SOURCE_DIGESTS[PROFILE],
        mapping_version=PACIFIC_PROFILE_METHOD,
        sample_count=len(matched),
        available_sample_count=len(usable),
        files=SOURCE_DIGESTS,
        artifacts=digests,
    )
