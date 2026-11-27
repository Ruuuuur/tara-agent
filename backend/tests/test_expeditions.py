"""跨航次数据的来源规则、版本切换与网页/MCP 共用契约。"""

import csv
import hashlib
import json
from uuid import uuid4

import httpx
import pytest
from starlette.testclient import TestClient

from tara_agent.agent.conversation import build_analysis_reference
from tara_agent.agent.models import ModelStreamDelta, RouteDecision, ToolName, ToolPlan
from tara_agent.agent.multistep import AnalysisDecision, WorkflowSelection
from tara_agent.analysis.expedition_samples import (
    ExpeditionQuery,
    query_expedition_samples,
)
from tara_agent.api.app import create_app
from tara_agent.config import Settings
from tara_agent.data import expedition_import
from tara_agent.data.expedition_import import PACIFIC_COLUMNS, activate, prepare
from tara_agent.data.expeditions import SAMPLE_SCHEMA, Expedition, ExpeditionSnapshot
from tara_agent.data_service.app import create_app as create_data_service
from tara_agent.mcp.http import HTTPSettings, build_app
from tara_agent.mcp.transport import CATALOG_URI

from .test_mcp_external import processed as processed


def write_tsv(path, columns, rows, *, numbered=False):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, delimiter="\t")
        if numbered:
            stream.write("\t".join(str(index) for index in range(1, len(columns) + 1)) + "\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


@pytest.fixture
def dataset(tmp_path, processed, monkeypatch):
    # 使用同名 ID、同站复样、跨日界线、反向区间及不同介质检验数据边界。
    rows = [
        (
            "TARA_TEST_001",
            "OA001-I00-S00-C000",
            "2017-01-02T12:00:00Z",
            "1",
            "179",
            "0",
            "5",
            "SEAWATER",
        ),
        ("p-2", "OA001-I00-S00-C000", "2017-01-03T12:00:00Z", "1", "-179", "4", "4", "PLANKTON"),
        ("p-3", "OA000-I01-S02-C001", "2017-01-04T12:00:00Z", "2", "175", "9", "2", "PLANKTON"),
        ("p-4", "OA000-I01-S02-C003", "2017-01-05T12:00:00Z", "nap", "178", "2", "5", "CORAL"),
        ("p-5", "OA000-I01-S02-C002", "2017-01-06T12:00:00Z", "2", "176", "5", "5", "CORAL"),
        ("p-6", "OA001-I00-S00-C000", "2017-01-07T12:00:00Z", "2", "177", "5", "5", "UNKNOWN"),
    ]
    fields = (
        "sample_id",
        "design",
        "date",
        "latitude",
        "longitude",
        "depth_min_m",
        "depth_max_m",
        "material_label",
    )
    pacific = write_tsv(
        tmp_path / "pacific.tsv",
        list(PACIFIC_COLUMNS.values()),
        [
            {PACIFIC_COLUMNS[key]: value for key, value in zip(fields, row, strict=True)}
            for row in rows
        ],
        numbered=True,
    )
    monkeypatch.setattr(
        expedition_import,
        "PACIFIC_MD5",
        hashlib.md5(pacific.read_bytes(), usedforsecurity=False).hexdigest(),
    )
    root = tmp_path / "expeditions"
    version = prepare(root, processed.processed_dir, pacific)
    return root, version, pacific


def test_filters_and_unavailable_are_distinct(dataset):
    root, version, _ = dataset
    snapshot = activate(root, version)
    broad = query_expedition_samples(snapshot, ExpeditionQuery(limit=100))
    same_id = [row.expedition for row in broad.items if row.sample_id == "TARA_TEST_001"]
    assert same_id == [Expedition.OCEANS, Expedition.PACIFIC]
    assert broad.summaries[1].known_stations == 2
    query = ExpeditionQuery(
        expeditions=["tara_pacific", "tara_coral"],
        bbox={"west": 170, "south": -3, "east": -170, "north": 3},
        depth_min_m=0,
        depth_max_m=10,
        media=["seawater", "plankton"],
        limit=1,
    )
    result = query_expedition_samples(snapshot, query)
    assert result.page.total == 2
    assert result.summaries[0].known_stations == 1
    assert result.summaries[0].date_to.isoformat() == "2017-01-03"
    assert result.summaries[0].excluded_missing.model_dump() == {
        "total": 2,
        "coordinates": 0,
        "depth": 1,
        "medium": 1,
        "date": 0,
    }
    assert result.summaries[1].status == "pending" and result.summaries[1].matched_samples is None
    page = query_expedition_samples(
        snapshot,
        query.model_copy(update={"offset": 1, "snapshot_id": result.snapshot_id}),
    )
    assert result.items[0].sample_id == "TARA_TEST_001"
    assert page.items[0].sample_id == "p-2"
    assert result.summaries == page.summaries
    empty = query_expedition_samples(
        snapshot,
        ExpeditionQuery(expeditions=["tara_pacific"], date_from="2020-01-01"),
    )
    assert empty.items == [] and empty.summaries[0].matched_samples == 0


def test_coral_update_and_failed_activation_keep_prior_data(dataset, processed, tmp_path):
    root, baseline, pacific = dataset
    before = activate(root, baseline)
    query = ExpeditionQuery(expeditions=[Expedition.OCEANS, Expedition.PACIFIC])
    expected = query_expedition_samples(before, query)
    columns = [name for name in SAMPLE_SCHEMA if name != "expedition"]
    coral = tmp_path / "coral.tsv"
    reference = "https://example.org/tara-coral-acceptance-fixture"
    fixtures = [
        {
            "sample_id": "TARA_TEST_001",
            "station_id": "S01",
            "station_kind": "reef_site",
            "date": "2026-06-01",
            "medium": "coral",
            "material_label": "fixture",
        },
        {"sample_id": "CORAL-FIXTURE-2", "medium": "seawater"},
    ]

    write_tsv(coral, columns, fixtures[:1])
    private = prepare(
        root, processed.processed_dir, pacific, (coral, reference, "fixture-1", False)
    )
    assert ExpeditionSnapshot(root, private).catalog().sources[-1].source is None
    assert ExpeditionSnapshot(root).snapshot_id == baseline
    first = prepare(root, processed.processed_dir, pacific, (coral, reference, "fixture-1", True))
    assert activate(root, first).catalog().sources[-1].source.sample_count == 1
    assert before.catalog().sources[-1].status == "pending"
    write_tsv(coral, columns, fixtures)
    second = prepare(root, processed.processed_dir, pacific, (coral, reference, "fixture-2", True))
    updated = activate(root, second)
    assert updated.catalog().sources[-1].source.sample_count == 2
    after_update = query_expedition_samples(updated, query)
    assert after_update.items == expected.items and after_update.summaries == expected.summaries
    assert (
        ExpeditionSnapshot(root).manifest.sources[Expedition.PACIFIC]
        == before.manifest.sources[Expedition.PACIFIC]
    )

    write_tsv(coral, columns, [fixtures[0], fixtures[0]])
    with pytest.raises(ValueError, match="duplicate source sample IDs"):
        prepare(root, processed.processed_dir, pacific, (coral, reference, "bad", True))
    assert ExpeditionSnapshot(root).snapshot_id == second
    (root / first / "tara_coral.parquet").write_bytes(b"broken")
    with pytest.raises(ValueError, match="checksum mismatch"):
        activate(root, first)
    assert ExpeditionSnapshot(root).snapshot_id == second
    assert activate(root, baseline).catalog().sources[-1].status == "pending"

    pacific.write_text("not the publisher file\n")
    with pytest.raises(ValueError, match="Zenodo"):
        prepare(root, processed.processed_dir, pacific)
    assert ExpeditionSnapshot(root).snapshot_id == baseline


def test_website_and_http_mcp_have_identical_response(dataset, processed):
    root, version, _ = dataset
    activate(root, version)
    settings = Settings(
        environment="test",
        processed_data_dir=processed.processed_dir,
        expeditions_data_dir=root,
    )
    web = create_app(settings)
    mcp = build_app(
        HTTPSettings(
            public_url="https://testserver/mcp",
            auth_mode="none",
            expeditions_data_dir=root,
            processed_data_dir=processed.processed_dir,
        )
    )
    query = {"expeditions": ["tara_oceans", "tara_pacific", "tara_coral"], "limit": 1}
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
    }
    with TestClient(web) as api, TestClient(mcp) as client:
        catalog = api.get("/api/v1/expeditions").json()
        response = api.post("/api/v1/expeditions/samples/query", json=query)
        assert response.status_code == 200
        listed = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
            },
        ).json()["result"]["tools"]
        assert len(listed) == 8
        assert any(
            item["name"] == "query_expedition_samples" and item["annotations"]["readOnlyHint"]
            for item in listed
        )
        called = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "query_expedition_samples", "arguments": {"query": query}},
            },
        )
        result = called.json()["result"]
        assert not result.get("isError") and result["structuredContent"] == response.json()
        data = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "resources/read",
                "params": {"uri": CATALOG_URI},
            },
        )
        result = json.loads(data.json()["result"]["contents"][0]["text"])
        assert result["expeditions"] == catalog
        wrong = {**query, "snapshot_id": "exp-" + "0" * 24}
        assert api.post("/api/v1/expeditions/samples/query", json=wrong).status_code == 409
        invalid = {**query, "bbox": {"west": 0, "east": 0, "north": 0, "south": 20}}
        assert api.post("/api/v1/expeditions/samples/query", json=invalid).status_code == 422
        oversized_offset = {**query, "offset": 2**64}
        assert (
            api.post("/api/v1/expeditions/samples/query", json=oversized_offset).status_code == 422
        )


class ExpeditionChatModel:
    """固定模型决定，实际运行聊天、白名单、版本校验和科学查询。"""

    name = "expedition-test-model"

    async def route(self, question, context, tools):
        capability = (
            "taxon_abundance" if "Dinoflagellata" in question else "expedition_sample_query"
        )
        return RouteDecision(kind="analysis", rationale="Use the requested data.",
                             capability_requirements=[capability])

    async def plan(self, question, context, tools):
        if "Dinoflagellata" in question:
            assert ToolName.TAXON_ABUNDANCE in {tool.name for tool in tools}
            assert ToolName.QUERY_EXPEDITION_SAMPLES not in {tool.name for tool in tools}
            return ToolPlan(tool_name="taxon_abundance", rationale="Oceans V9 abundance",
                            arguments={"query": {"marker": "v9", "taxon": "Dinoflagellata"}})
        assert [tool.name for tool in tools] == [ToolName.QUERY_EXPEDITION_SAMPLES]
        if "TARA_TEST_001" in question:
            query = {"expeditions": ["tara_pacific"], "sample_ids": ["TARA_TEST_001"]}
        else:
            query = {"expeditions": ["tara_oceans", "tara_pacific", "tara_coral"], "limit": 1}
        return ToolPlan(tool_name="query_expedition_samples", rationale="Read sample records",
                        arguments={"query": query})

    async def stream_answer(self, question, plan, result, answer_language="zh"):
        if plan.tool_name is ToolName.QUERY_EXPEDITION_SAMPLES:
            assert answer_language == "en"
            assert result["summaries"][0]["source"]["reference_url"].startswith("https://")
            if "TARA_TEST_001" in question:
                assert result["items"][0]["station_id"] != ""
        yield ModelStreamDelta(kind="answer", content="Reported results from the selected data.")


@pytest.mark.parametrize("remote", [False, True])
def test_chat_queries_pacific_and_compares_expeditions(dataset, processed, tmp_path, remote):
    root, version, _ = dataset
    activate(root, version)
    settings = Settings(environment="test", processed_data_dir=processed.processed_dir,
                        expeditions_data_dir=root, _env_file=None)
    transport = None
    if remote:
        token = "test-data-service-token-0123456789abcdef"
        token_file = tmp_path / "token.txt"
        token_file.write_text(token)
        service = create_data_service(settings, token=token)
        transport = httpx.ASGITransport(app=service)
        settings = Settings(
            environment="test", data_service_url="http://127.0.0.1:8008",
            data_service_token_file=token_file, _env_file=None,
        )

    web = create_app(settings, agent_model=ExpeditionChatModel(), data_service_transport=transport)
    with TestClient(web) as client:
        catalog = client.get("/api/v1/health").raise_for_status().json()["expeditions"]
        assert catalog["snapshot_id"] == version
        sources = {item["expedition"]: item for item in catalog["sources"]}
        assert sources["tara_pacific"]["status"] == "ready"
        assert sources["tara_pacific"]["source"]["sample_count"] == 6
        assert sources["tara_coral"]["status"] == "pending"
        assert sources["tara_coral"]["source"] is None
        sample = client.post("/api/v1/chat", json={
            "question": "Where was Tara Pacific sample TARA_TEST_001 collected?"
        }).raise_for_status().json()
        assert sample["tool"]["name"] == ToolName.QUERY_EXPEDITION_SAMPLES
        assert sample["result"]["snapshot_id"] == version
        assert [(row["expedition"], row["sample_id"]) for row in sample["result"]["items"]] == [
            ("tara_pacific", "TARA_TEST_001")
        ]
        reference = build_analysis_reference(uuid4(), sample)
        assert reference is not None
        [record] = reference.result_summary["returned_sample_records"]
        assert record["expedition"] == "tara_pacific"
        assert reference.tool_arguments["query"]["expeditions"] == ["tara_pacific"]

        stream = client.post("/api/v1/chat/stream", json={
            "question": "Compare the sample coverage of Tara Oceans, Tara Pacific and Tara Corals."
        }).raise_for_status()
        completed = next(
            json.loads(line[6:])["response"] for line in stream.text.splitlines()
            if line.startswith("data: ") and json.loads(line[6:])["event"] == "complete"
        )
        summaries = completed["result"]["summaries"]
        assert [(r["expedition"], r["matched_samples"]) for r in summaries] == [
            ("tara_oceans", 2), ("tara_pacific", 6), ("tara_coral", None),
        ]
        assert len(completed["result"]["items"]) == 1 and completed["result"]["page"]["total"] == 8
        assert "partially completed" in completed["answer"]
        assert "TARA-PACIFIC_samples-provenance_20220131d.tsv" in completed["sources"]

        oceans = client.post("/api/v1/chat", json={
            "question": "What is the relative abundance of Dinoflagellata in Oceans V9?"
        }).raise_for_status().json()
        assert oceans["tool"]["name"] == ToolName.TAXON_ABUNDANCE
        assert oceans["result"]["marker"] == "v9"
        assert oceans["result"]["observations"]

    if remote:
        with TestClient(service, headers={"Authorization": f"Bearer {token}"}) as data:
            status = data.get("/health").raise_for_status().json()
            assert status["expedition_snapshot_id"] == version
            request = {
                "tool_name": "query_expedition_samples", "arguments": {"query": {}},
                "expected_code_sha256": status["code_sha256"],
                "expected_generation": status["manifest"]["generation"],
                "expected_expedition_snapshot_id": "exp-" + "0" * 24,
            }
            assert data.post("/call", json=request).status_code == 409


def test_chat_does_not_substitute_oceans_when_expedition_data_not_configured(processed):
    settings = Settings(environment="test", processed_data_dir=processed.processed_dir,
                        _env_file=None)
    with TestClient(create_app(settings, agent_model=ExpeditionChatModel())) as client:
        result = client.post("/api/v1/chat", json={
            "question": "List samples from Tara Pacific."
        }).raise_for_status().json()
    assert result["route"]["kind"] == "unsupported"
    assert "not enabled" in result["answer"]
    assert "tool" not in result and result["result"] == {}


def test_multistep_chat_keeps_pacific_catalog_and_oceans_abundance_separate(dataset, processed):
    class MixedModel(ExpeditionChatModel):
        async def route(self, question, context, tools):
            return RouteDecision(
                kind="analysis", rationale="Two independent analyses.",
                capability_requirements=["expedition_sample_query", "taxon_abundance"],
            )

        async def select_workflow(self, question, context, tools):
            return WorkflowSelection(
                workflow="multi_step", rationale="Use each data source for its own task.",
                goals=["Pacific sample records", "Oceans V9 abundance"],
            )

        async def next_analysis_step(self, question, context, tools, steps, budget):
            if len(steps) < 2:
                name, query = [
                    ("query_expedition_samples", {"expeditions": ["tara_pacific"], "limit": 1}),
                    ("taxon_abundance", {"marker": "v9", "taxon": "Dinoflagellata"}),
                ][len(steps)]
                assert name in {tool.name for tool in tools}
                return AnalysisDecision(action="tool", rationale="Run the requested query.",
                                        call={"tool_name": name, "arguments": {"query": query}})
            return AnalysisDecision(
                action="finish", rationale="Both queries returned evidence.",
                final_result_steps=[1, 2],
                goal_checks=[
                    {"goal_id": i, "status": "completed", "evidence_steps": [i],
                     "reason": goal["description"]}
                    for i, goal in enumerate(budget["goals"], start=1)
                ],
            )

    root, version, _ = dataset
    activate(root, version)
    settings = Settings(environment="test", processed_data_dir=processed.processed_dir,
                        expeditions_data_dir=root, _env_file=None)
    with TestClient(create_app(settings, agent_model=MixedModel())) as client:
        result = client.post("/api/v1/chat", json={"question": (
            "List Tara Pacific sample records and report Dinoflagellata abundance in Oceans V9."
        )}).raise_for_status().json()["result"]
    assert result["status"] == "completed"
    pacific, oceans = result["analysis_steps"]
    assert pacific["result"]["summaries"][0]["expedition"] == "tara_pacific"
    assert pacific["result"]["snapshot_id"] == version
    assert oceans["result"]["marker"] == "v9"
    assert "TARA-PACIFIC_samples-provenance_20220131d.tsv" not in (
        oceans["result"]["metadata"]["provenance"]["source_datasets"]
    )
