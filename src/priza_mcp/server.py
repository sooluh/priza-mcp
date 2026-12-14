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
def estimate_task_points(hours: float | None = None) -> dict:
    """Map effective effort in hours to PRiza points using the live Methodology modal.

    Fetches /resource_utilization on every call and reads the Effort Point table, so a rubric change is picked up without a code change.
    hours: effective effort in hours. Omit it to get only the current bands and rules.
    Estimate hours from how long the work takes, or from a list of what changed. Points measure effort, not priority, urgency, or business impact. An estimate above the top band must be split into subtasks; this does not assign a point value the table does not list.
    """
    return client().estimate_task_points(hours)


@server.tool()
def get_task(task_id: str) -> dict:
    """Task detail and its comments. task_id is the numeric id from list_tasks."""
    return client().get_task(task_id)


@server.tool()
def set_task_status(task_id: str, status: str, note: str) -> dict:
    """Move a task assigned to the signed-in account to another status.

    status is one name: To do, Pending, In Progress, Testing Development, Testing Staging, Ready D2P, Done, Re-Open, or Hold.
    note is required. It is the Issue/Note the status modal saves with the change, at most 5000 characters.
    """
    return client().set_task_status(task_id, status, note)


def main() -> None:
    server.run()
