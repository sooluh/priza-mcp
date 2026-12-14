# priza-mcp

stdio MCP server for PRiza (RISE CRM). Five tools:

| Tool                 | What it returns                                                                    |
| -------------------- | ---------------------------------------------------------------------------------- |
| `list_tasks`         | Tasks assigned to the signed-in account: `id`, `title`, `start_date`, `end_date`   |
| `get_task`           | One task, plus its comments                                                        |
| `set_task_status`    | Moves an assigned task to one status and saves the required Issue/Note             |
| `get_my_utilization` | Resource utilization for the signed-in account (the `/resource_utilization` modal) |
| `estimate_task_points` | Points for an effort-hour estimate, from the live Methodology modal |

Credentials and `BASE_URL` are read from `.env` inside the process. Do not `source .env` in zsh: `USERNAME` is a zsh special parameter, so the shell value wins and the file value is dropped.

## Requirements

- [uv](https://docs.astral.sh/uv/) from Astral, on macOS, Linux, or Windows. The server is started with `uvx`, which ships with that install.
- Python 3.13. `uv` installs it when the project asks for it.
- Google Chrome installed. Login uses Scrapling `StealthySession` (`real_chrome=True`) because the sign-in form uses reCAPTCHA v3.
- A PRiza account with TOTP (Google Authenticator or equivalent). `TOTP_KEY` is the Base32 secret, not the 6-digit code.

Install uv if `uvx` is not on `PATH`:

```bash
# macOS
brew install uv
```

```bash
# Linux (Debian/Ubuntu)
apt-get install uv
```

```bash
# Linux (Arch)
pacman -S uv
```

```powershell
# Windows
winget install astral-sh.uv
```

Other systems: follow https://docs.astral.sh/uv/getting-started/installation/. Open a new shell afterward so `uvx` is on `PATH`.

## Setup

`<project-dir>` below means the checkout that contains `pyproject.toml`. Commands use that token so this file does not record a machine path.

```bash
cd <project-dir>
uv sync
```

`uv sync` creates `.venv` and installs `mcp` plus `scrapling[fetchers]`. The plain `scrapling` package does not include `curl_cffi` or Playwright.

Copy the block below to `.env` in the project root. `.env` and `.session.json` are gitignored. Do not commit them.

```dotenv
BASE_URL=
USERNAME=name@example.com
PASSWORD=replace-me
TOTP_KEY=BASE32SECRETWITHOUTSPACES
```

| Key        | Meaning                                                                                          |
| ---------- | ------------------------------------------------------------------------------------------------ |
| `BASE_URL` | Application origin, no trailing path. The value lives only in `.env` and is not written in docs. |
| `USERNAME` | Login email. The Python loader overwrites the process env, so the file value is the one used.    |
| `PASSWORD` | Account password                                                                                 |
| `TOTP_KEY` | Base32 secret for HMAC-SHA1 (stdlib, no `pyotp`)                                                 |

The process reads `.env` from the current directory, then from the repo root. File values overwrite existing environment variables.

## Run

The server speaks JSON-RPC on stdin/stdout. It stays quiet until an MCP host connects.

From the checkout:

```bash
uvx --directory . --from . priza-mcp
```

`<project-dir>` is required when the process is not already there (MCP hosts start in their own cwd):

```bash
uvx --directory <project-dir> --from <project-dir> priza-mcp
```

`--directory` is the checkout, so `.env` and `.session.json` resolve there. `--from` is the same checkout, because `priza-mcp` is this project, not a package on an index. On Windows the command is still `uvx` when the Astral install is on `PATH` (`uvx.exe`).

The entry point is `priza-mcp = "priza_mcp:main"` in `pyproject.toml`. `main()` calls `server.run()`.

The first tool call that needs a new session opens headless Chrome, solves reCAPTCHA, then POSTs `/signin/authenticate` and, when asked, `/twofactor/authenticate`. That can take 30–40 seconds. Cookies, CSRF, and the user id are stored in `.session.json` (PRiza sessions last about 8 hours). Later calls reuse that file and log in again only when the session is rejected.

## Tools

### `list_tasks`

```text
list_tasks(status: str = "", include_collaborator: bool = False) -> list[dict]
```

The default is tasks **assigned** to the signed-in account (`member_match=assigned`). `include_collaborator=true` uses `assigned_or_collab` (assigned or collaborator). PRiza has no collaborator-only filter.

An empty `status` means open statuses, excluding Done. `"all"` means every status. Otherwise pass names separated by commas or `|`, case-insensitive. Numeric ids are accepted. An unknown name raises an error.

| Name                | ID  |
| ------------------- | --- |
| To do (`todo`)      | 1   |
| Pending             | 7   |
| In Progress         | 2   |
| Testing Development | 4   |
| Testing Staging     | 5   |
| Ready D2P           | 6   |
| Done                | 3   |
| Re-Open (`reopen`)  | 8   |
| Hold                | 10  |

Each item is `id`, `title`, `start_date`, `end_date`. Display dates use `dd-mm-YYYY HH:MM`. `-` means empty.

Example: `status="To do, In Progress"`, `include_collaborator=false`.

### `get_task`

```text
get_task(task_id: str) -> dict
```

`task_id` is the numeric id from `list_tasks`. The result includes title, project, assignee, status, priority, start, deadline, support PIC, issue/note, and comments (author, time, body).

### `set_task_status`

```text
set_task_status(task_id: str, status: str, note: str) -> dict
```

Moves a task that is assigned to the signed-in account. `status` is one name from the table above (`todo` and `reopen` are accepted). `all`, an empty string, and a list of names are rejected.

`note` is required. The status control does not save until the Issue/Note modal has text, so this tool sends that note with the new status. A blank note is rejected. The maximum length is 5000 characters.

The result is `id`, `status`, and `issue_note`. A task assigned to someone else is rejected before the update is sent. Setting the status again, with a new note, is how a change is reversed.

### `get_my_utilization`

```text
get_my_utilization(period: str = "") -> dict
```

`period` is `YYYY-MM`. Empty means the current month. The call uses the signed-in account (`user_id` from the session), not the whole team. Figures match the detail modal on `/resource_utilization`: capacity, workload, risks, and tasks in that period. Any other shape is rejected.

### `estimate_task_points`

```text
estimate_task_points(hours: float | None = None) -> dict
```

Reads the Methodology modal on `/resource_utilization` on every call. The point bands are whatever that modal shows at that moment. They are not stored in this repo.

`hours` is effective effort in hours. Omit it to get only `bands` and `rules`. Pass it after estimating how long the work takes. A list of code changes, or a judgment that the work is hard, is only useful once it has been turned into hours. The modal scores effort, not priority, urgency, or business impact.

Each band is `points`, `effort` (the label from the table), and the parsed hour bounds. `rules` is the note under that table.

`estimate` is `null` when `hours` is omitted. Otherwise it is `hours`, `points`, `band`, and `split`. `split` is true when the hours sit above every band. `points` is then `null`: the task has to be split into subtasks, and this tool does not invent a point value the table does not list.

## Global registration

Use `uvx` on `PATH`. Replace `<project-dir>` with the absolute path of the checkout on that machine. If a GUI host starts with a short `PATH` and cannot see `uvx`, set `command` to the absolute path of `uvx` (`uvx.exe` on Windows). Find it with `which uvx` or `where.exe uvx`.

### Claude Code (user scope)

Writes `~/.claude.json`. This is Claude Code, not the Claude Desktop app.

```bash
claude mcp add --scope user priza -- \
  uvx --directory <project-dir> --from <project-dir> priza-mcp
```

Check:

```bash
claude mcp get priza
```

Expect scope **User**, command `uvx`, args `--directory <project-dir> --from <project-dir> priza-mcp`. A status of "folder not trusted" is the folder the CLI ran in. Open Claude Code in a trusted folder, or run `/mcp` and connect `priza`.

Remove: `claude mcp remove priza --scope user`.

### Grok Build (user scope)

Writes `[mcp_servers.priza]` in `~/.grok/config.toml`. Grok also reads `~/.cursor/mcp.json`, so the Cursor entry below shows up there too.

```bash
grok mcp add --scope user priza -- \
  uvx --directory <project-dir> --from <project-dir> priza-mcp
```

Recorded config:

```toml
[mcp_servers.priza]
command = "uvx"
args = ["--directory", "<project-dir>", "--from", "<project-dir>", "priza-mcp"]
enabled = true
```

Grok's default startup timeout is 30 seconds. The first `uvx` launch builds a tool environment and can take longer than that. Chrome login happens inside the tool call, and the default tool timeout is well above 40 seconds. Raise the startup timeout when the first launch still has to download packages:

```toml
startup_timeout_sec = 120
```

or set `GROK_MCP_STARTUP_TIMEOUT_SECS=120`.

Check (this spawns the server):

```bash
grok mcp list
grok mcp list-tools priza
```

The five tools must be `list_tasks`, `get_task`, `set_task_status`, `get_my_utilization`, and `estimate_task_points`. Restart a Grok session that is already running so it picks up the server.

Remove: `grok mcp remove priza`.

### Cursor (global)

File: `~/.cursor/mcp.json`, key `mcpServers.priza`. Leave the other servers in that file alone.

```json
"priza": {
  "command": "uvx",
  "args": ["--directory", "<project-dir>", "--from", "<project-dir>", "priza-mcp"]
}
```

In Cursor: Command Palette → **MCP: Restart Servers**, or reload the window. The server appears under Settings → MCP. The first call still waits on the Chrome login.

## Handshake without a host

From the checkout, after `uv sync`:

```bash
uv run python -c "
import asyncio
from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters

async def main():
    params = StdioServerParameters(
        command='uvx',
        args=['--directory', '.', '--from', '.', 'priza-mcp'],
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            print(init.server_info.name)
            print([t.name for t in tools.tools])

asyncio.run(main())
"
```

`InitializeResult` uses the field `server_info`. Expected output: `priza`, then `list_tasks`, `get_my_utilization`, `estimate_task_points`, `get_task`, and `set_task_status`. This handshake does not log in. Login runs when a tool is called.

## Troubleshooting

- **Login returns to `/signin`.** `USERNAME` in `.env` must be the PRiza account email. Do not rely on `export` or `source` in zsh.
- **reCAPTCHA or Chrome does not start.** Chrome must be installed. `real_chrome=True` uses the local Chrome, not Playwright's downloaded Chromium.
- **403 or an empty body.** The CSRF token (`AppHelper.csrfHash`) or the `ci_session` cookie is stale. Delete `.session.json` and call the tool again. Do not commit that file.
- **Unknown status.** Use a name from the table above, `all`, or a numeric id. Done is excluded when `status` is empty.
- **`period` rejected.** Only `YYYY-MM`, or an empty string for the current month.
- **Methodology modal was not found.** The Effort Point table is read from `/resource_utilization` on each call. A page change that removes that modal fails the call instead of reusing an old rubric.
- **The host cannot find `uvx`.** Install uv and open a new shell. If the host still misses it, set `command` to the absolute path of `uvx` (`uvx.exe` on Windows).
- **`scrapling.fetchers` import fails (`curl_cffi`).** Run `uv sync` in this repo. A global Scrapling install without the `[fetchers]` extra will not work.
