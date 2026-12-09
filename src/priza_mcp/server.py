"""MCP tools for the PRiza All Tasks page."""

from mcp.server.mcpserver import MCPServer

from priza_mcp.client import Priza

server = MCPServer("priza")
_client: Priza | None = None


def client() -> Priza:
    global _client
    if _client is None:
        _client = Priza()
    return _client


@server.tool()
def list_tasks(status: str = "", include_collaborator: bool = False) -> list[dict]:
    """List tasks assigned to the signed-in account. Each item is id, title, start_date, end_date.

    status: comma-separated names (To do, Pending, In Progress, Testing Development, Testing Staging, Ready D2P, Done, Re-Open, Hold). Empty skips Done. "all" includes every status.
    include_collaborator: also include tasks where the account is a collaborator. Default is assigned only.
    """
    return client().list_tasks(status, include_collaborator)


@server.tool()
def get_my_utilization(period: str = "") -> dict:
    """Resource utilization for the signed-in account, the same detail as the name modal. period is YYYY-MM; empty uses the current month."""
    return client().get_my_utilization(period)


@server.tool()
def get_task(task_id: str) -> dict:
    """Task detail and its comments. task_id is the numeric id from list_tasks."""
    return client().get_task(task_id)


def main() -> None:
    server.run()
