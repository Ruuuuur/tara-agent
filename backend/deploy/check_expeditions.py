"""独立用原始 TSV 复核隔离网页 API 与标准 MCP 的西部至中部太平洋示例。"""

import argparse
import asyncio
import csv
import json
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

QUERY = {
    "expeditions": ["tara_oceans", "tara_pacific", "tara_coral"],
    "bbox": {"west": 120, "east": -145, "south": -30, "north": 40},
    "media": ["seawater", "plankton"],
    "depth_min_m": 0,
    "depth_max_m": 10,
    "limit": 25,
}
MISSING = {"", "n/a", "na", "nan", "nav", "npr", "nac", "nap", "none", "not available"}


def valid_text(value):
    return value.strip() if value and value.strip().lower() not in MISSING else None


def parse_number(value):
    return float(value) if valid_text(value) is not None else None


def independent_oceans(row):
    raw_depth = valid_text(row["depth_nominal"])
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*[-–]\s*(\d+(?:\.\d+)?))?", raw_depth or "")
    interval = (float(match.group(1)), float(match.group(2) or match.group(1))) if match else None
    water = (
        True
        if (
            valid_text(row["sample_material"])
            and valid_text(row["size_fraction"])
            and row["depth"] not in ("FSW", "ZZZ")
        )
        else None
    )
    return (
        row["sample_id_pangaea"],
        valid_text(row["station"]),
        row["event_date"],
        parse_number(row["event_latitude"]),
        parse_number(row["event_longitude"]),
        interval,
        water,
    )


def independent_pacific(row):
    station = None
    design = row["sampling-design_label"].split("-")
    if len(design) == 4:
        oa, island, site, colony = design
        if (
            re.fullmatch(r"OA\d{3}", oa)
            and re.fullmatch(r"I\d{2}", island)
            and re.fullmatch(r"S\d{2}", site)
            and re.fullmatch(r"C\d{3}", colony)
        ):
            if island[1:] not in ("00", "99") and site[1:] not in ("00", "99"):
                station = "-".join((island, site))
            elif oa[2:] not in ("000", "999"):
                station = oa
    prefix = "sampling-event_depth-below-sea-surface_"
    left = parse_number(row[prefix + "min_metre"])
    right = parse_number(row[prefix + "max_metre"])
    depth = (left, right) if left is not None and right is not None and 0 <= left <= right else None
    material = valid_text(row["sample-material_label"])
    return (
        row["sample-id_source"],
        station,
        row["sampling-event_datetime-utc_start_yyyy-mm-ddThh:mm:ssZ00"],
        parse_number(row["sampling-event_latitude_start_dd.dddddd"]),
        parse_number(row["sampling-event_longitude_start_ddd.dddddd"]),
        depth,
        material in ("PLANKTON", "SEAWATER") if material else None,
    )


def independent_summary(path, convert, numbered=False):
    items = []
    missing = {"total": 0, "coordinates": 0, "depth": 0, "medium": 0, "date": 0}
    sample_count = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if numbered:
            next(stream)
        for raw in csv.DictReader(stream, delimiter="\t"):
            if not any(raw.values()):
                continue
            sample_count += 1
            sample_id, station, sampled_at, lat, lon, depth, water = convert(raw)
            checks = {
                "coordinates": None
                if lat is None or lon is None
                else (-30 <= lat <= 40 and (lon >= 120 or lon <= -145)),
                "depth": None if depth is None else 0 <= depth[0] <= depth[1] <= 10,
                "medium": water,
            }
            if False in checks.values():
                continue
            if None in checks.values():
                missing["total"] += 1
                for field, matches in checks.items():
                    if matches is None:
                        missing[field] += 1
                continue
            date = datetime.fromisoformat(sampled_at).date().isoformat() if sampled_at else None
            items.append(
                {
                    "sample_id": sample_id,
                    "station_id": station,
                    "date": date,
                    "latitude": lat,
                    "longitude": lon,
                    "depth_min_m": depth[0],
                    "depth_max_m": depth[1],
                }
            )
    dates = sorted(item["date"] for item in items if item["date"])
    return {
        "source_sample_count": sample_count,
        "matched_samples": len(items),
        "known_stations": len({item["station_id"] for item in items if item["station_id"]}),
        "date_from": dates[0] if dates else None,
        "date_to": dates[-1] if dates else None,
        "excluded_missing": missing,
        "items": sorted(items, key=lambda item: item["sample_id"]),
    }


def latency(samples):
    return {
        "count": len(samples),
        "median_ms": round(statistics.median(samples), 2),
        "max_ms": round(max(samples), 2),
    }


async def verify(args):
    independent = {
        "tara_oceans": independent_summary(args.oceans, independent_oceans),
        "tara_pacific": independent_summary(args.pacific, independent_pacific, numbered=True),
    }
    async with (
        httpx.AsyncClient(base_url=args.web, trust_env=False, timeout=10) as web,
        httpx2.AsyncClient(trust_env=False, timeout=10) as http,
        Client(streamable_http_client(args.mcp, http_client=http), read_timeout_seconds=10) as mcp,
    ):
        assert (await web.get("/")).status_code == 200
        assert (await web.get("/expeditions")).status_code == 404
        assert (await web.get("/api/v1/expeditions")).status_code == 401
        response = await web.post("/api/v1/auth/guest", headers={"Origin": args.web}, json={})
        response.raise_for_status()
        assert (await web.get("/api/v1/auth/me")).json()["is_guest"]
        catalog = (await web.get("/api/v1/expeditions")).raise_for_status().json()
        resources = await mcp.read_resource("tara://data/catalog")
        assert json.loads(resources.contents[0].text)["expeditions"] == catalog
        tools = (await mcp.list_tools()).tools
        assert len(tools) == 8 and sum(t.name == "query_expedition_samples" for t in tools) == 1
        api = (
            (await web.post("/api/v1/expeditions/samples/query", json=QUERY))
            .raise_for_status()
            .json()
        )
        call = await mcp.call_tool("query_expedition_samples", {"query": QUERY})
        assert not call.is_error and call.structured_content == api
        for result in api["summaries"]:
            expedition = result["expedition"]
            if expedition == "tara_coral":
                assert result["status"] == "pending" and result["matched_samples"] is None
                continue
            expected = independent[expedition].copy()
            examples = expected.pop("items")
            assert result["source"]["sample_count"] == expected.pop("source_sample_count")
            assert {key: result[key] for key in expected} == expected, expedition
            check_query = {**QUERY, "expeditions": [expedition]}
            check = (
                (
                    await web.post(
                        "/api/v1/expeditions/samples/query",
                        json=check_query,
                    )
                )
                .raise_for_status()
                .json()
            )
            first_page = (
                [{key: item[key] for key in examples[0]} for item in check["items"]]
                if examples
                else []
            )
            assert first_page == examples[:25]
        timings = {"website_api": [], "mcp": []}
        for _ in range(20):
            start = time.perf_counter()
            response = await web.post("/api/v1/expeditions/samples/query", json=QUERY)
            assert response.status_code == 200 and response.json() == api
            timings["website_api"].append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            response = await mcp.call_tool("query_expedition_samples", {"query": QUERY})
            assert not response.is_error and response.structured_content == api
            timings["mcp"].append((time.perf_counter() - start) * 1000)
    return {
        "snapshot_id": api["snapshot_id"],
        "filter": QUERY,
        "web_api_equals_mcp": True,
        "guest_login_required": True,
        "mcp_tool_count": len(tools),
        "independent_raw_tsv_checks": {
            expedition: {k: v for k, v in result.items() if k != "items"}
            for expedition, result in independent.items()
        },
        "first_page_per_expedition_matches_raw_tsv": True,
        "coral_status": "pending",
        "warm_serial_latency": {key: latency(series) for key, series in timings.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oceans", type=Path, required=True)
    parser.add_argument("--pacific", type=Path, required=True)
    parser.add_argument("--web", default="http://127.0.0.1:3018")
    parser.add_argument("--mcp", default="http://127.0.0.1:8019/mcp")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(verify(args)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
