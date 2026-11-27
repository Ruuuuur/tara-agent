"""跨航次样本查询的只读 MCP 契约。"""

from mcp.server import MCPServer

from tara_agent.analysis.expedition_samples import (
    ExpeditionQuery,
    ExpeditionResult,
    query_expedition_samples,
)
from tara_agent.data.expeditions import ExpeditionSnapshot
from tara_agent.mcp.tools import READ_ONLY, _call


def register_expedition_tools(server: MCPServer, snapshot: ExpeditionSnapshot) -> None:
    @server.tool(
        name="query_expedition_samples",
        annotations=READ_ONLY,
        description=(
            "Filter expedition sample metadata and compare counts of records and known stations "
            "by expedition. For an Oceans-only filter by named ocean region, size fraction, "
            "or temperature, use find_samples instead. "
            "Scope: sample and station metadata only, not 18S reads, abundance, diversity, "
            "functional signals, or seawater chemistry. sample_ids are exact source identifiers. "
            "Discovery and sources: tara://data/catalog. Read summaries before using page totals. "
            "With a depth filter, the entire documented depth range must be inside the bounds. "
            "Pass the returned snapshot_id with subsequent pages."
        ),
    )
    def query_expedition_samples_tool(query: ExpeditionQuery) -> ExpeditionResult:
        return _call(
            "query_expedition_samples",
            {"query": query.model_dump(mode="json"), "snapshot_id": snapshot.snapshot_id},
            lambda: query_expedition_samples(snapshot, query),
        )
