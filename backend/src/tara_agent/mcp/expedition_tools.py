"""跨航次样本查询的只读 MCP 契约。"""

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from tara_agent.analysis.expedition_samples import (
    ExpeditionQuery,
    ExpeditionResult,
    ExpeditionSnapshotChanged,
    query_expedition_samples,
)
from tara_agent.data.expeditions import ExpeditionSnapshot
from tara_agent.mcp.tools import READ_ONLY


def register_expedition_tools(server: MCPServer, snapshot: ExpeditionSnapshot) -> None:
    @server.tool(
        name="query_expedition_samples",
        annotations=READ_ONLY,
        description=(
            "Filter expedition sample metadata and compare counts of records and known stations "
            "by expedition. Scope: sample and station metadata. "
            "Discovery and sources: tara://data/catalog. Read summaries before using page totals. "
            "With a depth filter, the entire documented depth range must be inside the bounds. "
            "Pass the returned snapshot_id with subsequent pages."
        ),
    )
    def query_expedition_samples_tool(query: ExpeditionQuery) -> ExpeditionResult:
        try:
            return query_expedition_samples(snapshot, query)
        except ExpeditionSnapshotChanged as error:
            raise ToolError(str(error)) from error
