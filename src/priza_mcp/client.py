"""PRiza client. Login once in a browser (reCAPTCHA), then call the task endpoints over HTTP."""

import base64
import hashlib
import hmac
import json
import os
import re
import struct
import time
from datetime import date
from html import unescape
from pathlib import Path
from urllib.parse import urlencode

from scrapling.fetchers import Fetcher, StealthySession

# Names match the All Tasks status filter. Done is left out of the default.
STATUSES = {
    "to do": "1",
    "todo": "1",
    "pending": "7",
    "in progress": "2",
    "testing development": "4",
    "testing staging": "5",
    "ready d2p": "6",
    "done": "3",
    "re-open": "8",
    "reopen": "8",
    "hold": "10",
}
OPEN_STATUSES = ("1", "7", "2", "4", "5", "6", "8", "10")
STATUS_LABELS = {
    "1": "To do",
    "7": "Pending",
    "2": "In Progress",
    "4": "Testing Development",
    "5": "Testing Staging",
    "6": "Ready D2P",
    "3": "Done",
    "8": "Re-Open",
    "10": "Hold",
}


def project_dir() -> Path:
    """Folder that contains this project's pyproject.toml.

    uvx installs the package into its own environment, so __file__ is not the checkout.
    uvx --directory points the process cwd at the checkout, which is where .env lives.
    """
    for origin in (Path.cwd(), *Path(__file__).resolve().parents):
        manifest = origin / "pyproject.toml"
        if manifest.is_file() and 'name = "priza-mcp"' in manifest.read_text(encoding="utf-8"):
            return origin
    return Path.cwd()


ROOT = project_dir()
SESSION_PATH = ROOT / ".session.json"

_TAG = re.compile(r"<[^>]+>", re.S)
_SCRIPT = re.compile(r"<script[\s\S]*?</script>", re.I)
_STYLE = re.compile(r"<style[\s\S]*?</style>", re.I)
_SPACE = re.compile(r"\s+")
_COMMENT = re.compile(r'<div id="comment-(\d+)" class="comment-highlight-section">')
_CSRF = re.compile(r'AppHelper\.csrfHash = "([^"]+)"')
_USER = re.compile(r'AppHelper\.userId = "(\d+)"')


def load_env() -> None:
    """Read .env in-process. zsh keeps USERNAME as the local account, so `source` drops it."""
    for path in (Path.cwd() / ".env", ROOT / ".env"):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ[key.strip()] = value.strip().strip('"').strip("'")
        return


def plain(html: str) -> str:
    text = _STYLE.sub(" ", _SCRIPT.sub(" ", html))
    text = unescape(_TAG.sub(" ", text)).replace("<!---->", " ")
    return _SPACE.sub(" ", text).strip()


def totp(secret: str) -> str:
    key = base64.b32decode(secret.strip().upper().replace(" ", ""), casefold=True)
    counter = int(time.time()) // 30
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def _blank(value: str) -> str:
    value = value.strip()
    return "" if value in {"", "-"} else value


def resolve_statuses(status: str) -> list[str]:
    text = status.strip()
    if not text:
        return list(OPEN_STATUSES)
    if text.lower() == "all":
        return list(dict.fromkeys(STATUSES.values()))
    ids: list[str] = []
    for part in re.split(r"[,|]", text):
        key = part.strip().lower()
        if not key:
            continue
        status_id = STATUSES.get(key) or (key if key in STATUSES.values() else "")
        if not status_id:
            names = "To do, Pending, In Progress, Testing Development, Testing Staging, Ready D2P, Done, Re-Open, Hold"
            raise ValueError(f"unknown status {part.strip()}. Use {names}, or all")
        if status_id not in ids:
            ids.append(status_id)
    return ids


def one_status(status: str) -> str:
    text = status.strip()
    if not text or text.lower() == "all" or re.search(r"[,|]", text):
        raise ValueError("status must be a single name")
    found = resolve_statuses(text)
    if len(found) != 1:
        raise ValueError("status must be a single name")
    return found[0]


def clean_note(note: str) -> str:
    text = note.strip()
    if not text:
        raise ValueError("note is required")
    if len(text) > 5000:
        raise ValueError("note must be at most 5000 characters")
    return text


def assignee_id(html: str) -> str:
    tag = re.search(r'<a\b[^>]*data-act-type="assigned_to"[^>]*>', html, re.S)
    if not tag:
        return ""
    found = re.search(r'\bdata-value="([^"]*)"', tag.group(0))
    return found.group(1) if found else ""


def parse_row(cells: list[str]) -> dict:
    id_html = cells[1] if len(cells) > 1 else ""
    found = re.search(r'data-id="(\d+)"', id_html)
    title = cells[3].strip() if len(cells) > 3 and cells[3].strip() else plain(cells[2] if len(cells) > 2 else "")
    return {
        "id": found.group(1) if found else plain(id_html),
        "title": title,
        "start_date": _blank(cells[8] if len(cells) > 8 else ""),
        "end_date": _blank(cells[10] if len(cells) > 10 else ""),
    }


def parse_comments(html: str) -> list[dict]:
    parts = _COMMENT.split(html)
    comments = []
    for comment_id, chunk in zip(parts[1::2], parts[2::2]):
        author = re.search(r'class="dark strong"[^>]*>([^<]+)', chunk)
        created = re.search(r'class="text-off">([^<]+)', chunk)
        body = re.search(r"<div class='rich-text-container'>([\s\S]*?)<div class=\"comment-image-box", chunk)
        comments.append(
            {
                "id": comment_id,
                "author": plain(author.group(1)) if author else "",
                "created_at": created.group(1).strip() if created else "",
                "body": plain(body.group(1)) if body else "",
            }
        )
    return comments


def _act(html: str, kind: str) -> str:
    match = re.search(rf'data-act-type="{kind}"[^>]*>(.*?)</a>', html, re.S)
    return plain(match.group(1)) if match else ""


def _when(html: str, date_kind: str, time_kind: str) -> str:
    return _SPACE.sub(" ", f"{_act(html, date_kind)} {_act(html, time_kind)}").strip()


def _labeled(html: str, label: str) -> str:
    match = re.search(rf"<strong>\s*{re.escape(label)}\s*</strong>(.*?)</div>", html, re.S)
    return plain(match.group(1)) if match else ""


def shape_utilization(data: dict) -> dict:
    user = data.get("user") or {}
    cap = data.get("capacity") or {}
    load = data.get("workload") or {}
    tasks = []
    for task in load.get("tasks") or []:
        tasks.append(
            {
                "id": str(task.get("id") or ""),
                "title": task.get("title") or "",
                "project": task.get("project") or "",
                "status": task.get("status_name") or "",
                "start_date": _blank(str(task.get("start_date") or "")),
                "end_date": _blank(str(task.get("deadline") or "")),
                "points": task.get("points"),
                "current_state_points": task.get("current_state_dist_pts"),
                "utilization_points": task.get("utilization_dist_pts"),
                "performance_points": task.get("performance_dist_pts"),
                "overdue": bool(task.get("is_overdue")),
                "note": task.get("quality_note") or "",
            }
        )
    return {
        "period": data.get("period") or {},
        "name": user.get("full_name") or "",
        "role": user.get("role_title") or "",
        "workload_role": user.get("workload_role") or "",
        "departments": user.get("departments") or [],
        "projects": [
            {"id": str(item.get("id") or ""), "title": item.get("title") or "", "status": item.get("status") or ""}
            for item in user.get("active_projects") or []
        ],
        "capacity": {
            "working_days": cap.get("working_days"),
            "nominal_hours": cap.get("nominal_hours"),
            "leave_hours": cap.get("leave_hours"),
            "training_hours": cap.get("training_hours"),
            "non_project_hours": cap.get("non_project_hours"),
            "bau_hours": cap.get("bau_hours"),
            "unavailable_hours": cap.get("unavailable_hours"),
            "effective_hours": cap.get("effective_hours"),
            "max_points": cap.get("max_capacity_pts"),
            "safe_points": cap.get("safe_capacity_pts"),
        },
        "utilization_pct": load.get("util_pct"),
        "utilization_status": load.get("utilization_status") or "",
        "current_state": load.get("current_state") or "",
        "current_state_pct": load.get("current_state_pct"),
        "performance_pct": load.get("performance_pct"),
        "active_tasks": load.get("active_task_count"),
        "total_tasks": load.get("total_task_count"),
        "overdue_tasks": load.get("overdue_task_count"),
        "points": {
            "current_state": load.get("total_points"),
            "utilization": load.get("utilization_points"),
            "performance": load.get("performance_points"),
        },
        "risks": [item.get("msg") or "" for item in data.get("risks") or []],
        "tasks": tasks,
    }


def methodology_body(html: str) -> str:
    start = html.find('id="methodology-modal"')
    if start < 0:
        raise RuntimeError("methodology modal was not found")
    mark = re.search(r'<div\b[^>]*class="[^"]*\bmodal-body\b[^"]*"[^>]*>', html[start:])
    if not mark:
        raise RuntimeError("methodology modal was not found")
    return _inner_div(html, start + mark.end())


def _inner_div(html: str, start: int) -> str:
    depth = 1
    for match in re.finditer(r"<div\b|</div>", html[start:], re.I):
        depth += -1 if match.group(0).startswith("</") else 1
        if depth == 0:
            return html[start : start + match.start()]
    raise RuntimeError("methodology modal was not found")


def _band_range(label: str) -> dict:
    text = label.lower().replace("–", "-").replace("—", "-").replace("−", "-")
    text = text.replace("≤", "<=").replace("≥", ">=")
    pair = re.search(r"(>=|<=|>|<)?\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)", text)
    if pair:
        return {
            "min_hours": float(pair.group(2)),
            "max_hours": float(pair.group(3)),
            "min_exclusive": pair.group(1) == ">",
            "max_exclusive": False,
        }
    one = re.search(r"(<=|>=|<|>)\s*(\d+(?:\.\d+)?)", text)
    if not one:
        return {"min_hours": None, "max_hours": None, "min_exclusive": False, "max_exclusive": False}
    op, hours = one.group(1), float(one.group(2))
    if op == "<=":
        return {"min_hours": 0.0, "max_hours": hours, "min_exclusive": False, "max_exclusive": False}
    if op == "<":
        return {"min_hours": 0.0, "max_hours": hours, "min_exclusive": False, "max_exclusive": True}
    if op == ">=":
        return {"min_hours": hours, "max_hours": None, "min_exclusive": False, "max_exclusive": False}
    return {"min_hours": hours, "max_hours": None, "min_exclusive": True, "max_exclusive": False}


def _fits(hours: float, band: dict) -> bool:
    low, high = band["min_hours"], band["max_hours"]
    if low is None and high is None:
        return False
    if low is not None and (hours <= low if band["min_exclusive"] else hours < low):
        return False
    if high is not None and (hours >= high if band["max_exclusive"] else hours > high):
        return False
    return True


def parse_effort_rubric(html: str) -> dict:
    """Effort-point table and the note under it, from the Methodology modal."""
    body = methodology_body(html)
    section = ""
    for part in re.split(r"<h6\b[^>]*>", body, flags=re.I)[1:]:
        title, _, rest = part.partition("</h6>")
        title = plain(title).lower()
        if "point" in title and ("effort" in title or section == ""):
            section = rest
            if "effort" in title:
                break
    table = re.search(r"<table\b[^>]*>([\s\S]*?)</table>", section, re.I)
    if not table:
        raise RuntimeError("effort point table was not found")
    rows = []
    for row in re.findall(r"<tr\b[^>]*>([\s\S]*?)</tr>", table.group(1), re.I):
        cells = [plain(cell) for cell in re.findall(r"<t[dh]\b[^>]*>([\s\S]*?)</t[dh]>", row, re.I)]
        if cells:
            rows.append(cells)
    if len(rows) < 2 or not any("point" in cell.lower() for cell in rows[0]):
        raise RuntimeError("effort point table was not found")
    header = [cell.lower() for cell in rows[0]]
    point_at = next(i for i, cell in enumerate(header) if "point" in cell)
    effort_at = next(i for i, _cell in enumerate(header) if i != point_at)
    bands = []
    for row in rows[1:]:
        if max(point_at, effort_at) >= len(row):
            continue
        found = re.search(r"\d+", row[point_at])
        if not found:
            continue
        effort = row[effort_at]
        bands.append({"points": int(found.group(0)), "effort": effort, **_band_range(effort)})
    if not bands:
        raise RuntimeError("effort point table was not found")
    rules = " ".join(plain(part) for part in re.findall(r"<p\b[^>]*>([\s\S]*?)</p>", section, re.I))
    return {"bands": bands, "rules": rules}


def score_hours(hours: float, bands: list[dict]) -> dict:
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours < 0:
        raise ValueError("hours must be zero or greater")
    hours = round(float(hours), 2)
    parsed = all(band["min_hours"] is not None or band["max_hours"] is not None for band in bands)
    if not parsed:
        return {"hours": hours, "points": None, "band": None, "split": False}
    for band in bands:
        if _fits(hours, band):
            return {"hours": hours, "points": band["points"], "band": band["effort"], "split": False}
    ceilings = [band["max_hours"] for band in bands if band["max_hours"] is not None]
    return {"hours": hours, "points": None, "band": None, "split": bool(ceilings) and hours > max(ceilings)}


def parse_task(task_id: str, html: str) -> dict:
    title = re.search(r'class="col-md-12 mb15 task-title-left">\s*<strong>(.*?)</strong>', html, re.S)
    if not title:
        raise RuntimeError(f"task {task_id} was not found")
    return {
        "id": task_id,
        "title": plain(title.group(1)),
        "project": _labeled(html, "Project:"),
        "assignee": _act(html, "assigned_to"),
        "status": _act(html, "status_id"),
        "priority": _act(html, "priority_id"),
        "start_date": _when(html, "start_date", "start_time"),
        "end_date": _when(html, "deadline", "end_time"),
        "support_pic": _labeled(html, "Support PIC:"),
        "issue_note": _labeled(html, "Issue/Note:"),
        "comments": parse_comments(html),
    }


class Priza:
    def __init__(self) -> None:
        load_env()
        base = os.environ.get("BASE_URL", "").rstrip("/")
        if not base:
            raise RuntimeError("BASE_URL is missing from .env")
        self.base = base
        self.cookies: dict[str, str] = {}
        self.csrf = ""
        self.user_id = ""

    def list_tasks(self, status: str = "", include_collaborator: bool = False) -> list[dict]:
        self._ensure()
        status_ids = resolve_statuses(status)
        tasks: list[dict] = []
        skip = 0
        limit = 100
        total = None
        while total is None or skip < total:
            payload = self._post(
                "/tasks/all_tasks_list_data/0/0",
                [
                    ("order_by", "id"),
                    ("order_dir", "DESC"),
                    ("search_by", ""),
                    ("skip", str(skip)),
                    ("limit", str(limit)),
                    ("draw", "1"),
                    ("server_side", "1"),
                    ("datatable", "true"),
                    ("specific_user_id", self.user_id),
                    ("member_match", "assigned_or_collab" if include_collaborator else "assigned"),
                    ("task_type_filter", "tasks_only"),
                    *[("status_id[]", status_id) for status_id in status_ids],
                ],
            )
            rows = payload.get("data") or []
            total = int(payload.get("recordsFiltered") or 0)
            tasks.extend(parse_row(row) for row in rows)
            skip += limit
            if not rows:
                break
        return tasks

    def get_my_utilization(self, period: str = "") -> dict:
        self._ensure()
        period = (period or date.today().strftime("%Y-%m")).strip()
        if not re.fullmatch(r"\d{4}-\d{2}", period):
            raise ValueError("period must be YYYY-MM")
        data = self._post(
            "/resource_utilization/get_resource_detail",
            [("user_id", self.user_id), ("period", period)],
        )
        if data.get("error"):
            raise RuntimeError(str(data["error"]))
        return shape_utilization(data)

    def estimate_task_points(self, hours: float | None = None) -> dict:
        # ponytail: refetch every call. One GET, and a rubric edit shows up without a release.
        self._ensure()
        response = self._send("GET", "/resource_utilization")
        if response.status != 200 or "signin" in response.url:
            raise RuntimeError("resource utilization page was not accepted")
        rubric = parse_effort_rubric(response.body.decode("utf-8", "replace"))
        rubric["estimate"] = None if hours is None else score_hours(hours, rubric["bands"])
        return rubric

    def get_task(self, task_id: str) -> dict:
        self._ensure()
        task_id = self._task_id(task_id)
        response = self._send("POST", "/tasks/view", {"id": task_id})
        return parse_task(task_id, response.body.decode("utf-8", "replace"))

    def set_task_status(self, task_id: str, status: str, note: str) -> dict:
        self._ensure()
        task_id = self._task_id(task_id)
        status_id = one_status(status)
        note = clean_note(note)
        html = self._send("POST", "/tasks/view", {"id": task_id}).body.decode("utf-8", "replace")
        parse_task(task_id, html)
        if assignee_id(html) != self.user_id:
            raise ValueError("task is not assigned to the signed-in account")
        data = self._post(
            f"/tasks/update_task_info/{task_id}/status_id",
            [("value", status_id), ("issue_note", note)],
        )
        if not data.get("success"):
            raise RuntimeError(str(data.get("message") or "status update failed"))
        return {"id": task_id, "status": STATUS_LABELS[status_id], "issue_note": note}

    def _task_id(self, task_id: str) -> str:
        task_id = str(task_id).strip()
        if not task_id.isdigit():
            raise ValueError("task_id must be numeric")
        return task_id

    def _ensure(self) -> None:
        if self.user_id and self.csrf and self.cookies:
            return
        if self._load() and self._refresh():
            return
        self._login()
        if not self._refresh():
            raise RuntimeError("PRiza session was not accepted after login")

    def _load(self) -> bool:
        if not SESSION_PATH.is_file():
            return False
        data = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
        self.cookies = data.get("cookies") or {}
        self.csrf = data.get("csrf") or ""
        self.user_id = data.get("user_id") or ""
        return bool(self.cookies)

    def _save(self) -> None:
        SESSION_PATH.write_text(
            json.dumps({"cookies": self.cookies, "csrf": self.csrf, "user_id": self.user_id}),
            encoding="utf-8",
        )

    def _refresh(self) -> bool:
        response = self._send("GET", "/tasks/all_tasks/", retry=False)
        if response.status != 200 or "signin" in response.url:
            return False
        html = response.body.decode("utf-8", "replace")
        user = _USER.search(html)
        token = _CSRF.search(html)
        if not user or not token:
            return False
        self.user_id = user.group(1)
        self.csrf = token.group(1)
        self._save()
        return True

    def _login(self) -> None:
        state: dict = {}
        base = self.base

        def action(page) -> None:
            page.fill("#email", os.environ["USERNAME"])
            page.fill("#password", os.environ["PASSWORD"])
            page.wait_for_function(
                "() => (document.querySelector('#re_captcha_token') || {}).value.length > 20",
                timeout=25000,
            )
            csrf = page.input_value("[name=rise_csrf_token]")
            auth = page.request.post(
                f"{base}/signin/authenticate",
                form={
                    "email": os.environ["USERNAME"],
                    "password": os.environ["PASSWORD"],
                    "redirect": f"{base}/tasks/all_tasks/",
                    "rise_csrf_token": csrf,
                    "re_captcha_token": page.input_value("#re_captcha_token"),
                },
                max_redirects=0,
            )
            page.goto(auth.headers.get("location") or f"{base}/", wait_until="domcontentloaded")
            page.wait_for_timeout(1000)
            if "twofactor" in page.url or page.locator("#twofactor_code").count():
                token = page.input_value("[name=rise_csrf_token]")
                check = page.request.post(
                    f"{base}/twofactor/authenticate",
                    form={"twofactor_code": totp(os.environ["TOTP_KEY"]), "rise_csrf_token": token},
                    max_redirects=0,
                )
                page.goto(check.headers.get("location") or f"{base}/tasks/all_tasks/", wait_until="domcontentloaded")
            if "signin" in page.url or "twofactor" in page.url:
                state["error"] = f"stopped on {page.url}"
                return
            html = page.content()
            token = _CSRF.search(html)
            user = _USER.search(html)
            state["csrf"] = token.group(1) if token else ""
            state["user_id"] = user.group(1) if user else ""
            state["cookies"] = {
                item["name"]: item["value"]
                for item in page.context.cookies()
                if item.get("name") and item["name"] != "Path" and "priza" in (item.get("domain") or "")
            }
            state["ok"] = bool(state["cookies"])

        with StealthySession(
            headless=True,
            real_chrome=True,
            google_search=False,
            network_idle=True,
            timeout=90000,
            locale="en-US",
            timezone_id="Asia/Jakarta",
        ) as session:
            session.fetch(
                f"{base}/signin",
                page_action=action,
                google_search=False,
                network_idle=True,
                timeout=90000,
            )
        if not state.get("ok"):
            raise RuntimeError(state.get("error") or "PRiza login failed")
        self.cookies = state["cookies"]
        self.csrf = state["csrf"]
        self.user_id = state["user_id"]
        self._save()

    def _post(self, path: str, fields: list[tuple[str, str]]) -> dict:
        response = self._send("POST", path, fields)
        return json.loads(response.body.decode("utf-8", "replace"))

    def _send(self, method: str, path: str, fields: list[tuple[str, str]] | dict | None = None, retry: bool = True):
        headers = {"X-Requested-With": "XMLHttpRequest"}
        data = None
        if method == "POST":
            pairs = list(fields.items()) if isinstance(fields, dict) else list(fields or [])
            pairs.append(("rise_csrf_token", self.csrf))
            data = urlencode(pairs)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["X-CSRF-TOKEN"] = self.csrf
        response = Fetcher.post(
            self.base + path,
            data=data,
            cookies=self.cookies,
            headers=headers,
            stealthy_headers=False,
            timeout=60,
            follow_redirects=True,
        ) if method == "POST" else Fetcher.get(
            self.base + path,
            cookies=self.cookies,
            headers=headers,
            stealthy_headers=False,
            timeout=60,
            follow_redirects=True,
        )
        if isinstance(response.cookies, dict):
            self.cookies.update({key: value for key, value in response.cookies.items() if value})
        if response.status == 403 and retry:
            if self._refresh():
                return self._send(method, path, fields, retry=False)
        return response


def _demo() -> None:
    cells = [""] * 11
    cells[1] = '<a data-id="9"></a>'
    cells[3] = "Hello"
    cells[8] = "01-01-2026 08:00"
    cells[10] = "-"
    assert parse_row(cells) == {
        "id": "9",
        "title": "Hello",
        "start_date": "01-01-2026 08:00",
        "end_date": "",
    }
    html = """
    <div class="col-md-12 mb15 task-title-left"><strong>Hello</strong></div>
    <div class="col-md-12"><strong>Project:  </strong> <a href="/projects/view/1">Alpha</a></div>
    <a data-id="9" data-value="98" data-act-type="assigned_to">Ada</a>
    <a data-act-type="status_id">To do</a>
    <a data-act-type="priority_id"><span class="badge"><i></i></span> High</a>
    <a data-act-type="start_date">01-01-2026</a><a data-act-type="start_time">08:00</a>
    <a data-act-type="deadline">02-01-2026</a><a data-act-type="end_time">18:00</a>
    <div class="col-md-12"><strong>Support PIC:  </strong> PM</div>
    <div class="col-md-12"><strong>Issue/Note:  </strong> <p>noted</p></div>
    <div id="comment-5" class="comment-highlight-section">
      <a class="dark strong">Ada</a><span class="text-off">01-01-2026 09:00</span>
      <div class='rich-text-container'><p>Hi</p></div><div class="comment-image-box"></div>
    </div>
    """
    task = parse_task("9", html)
    assert task["title"] == "Hello"
    assert task["project"] == "Alpha"
    assert task["priority"] == "High"
    assert task["start_date"] == "01-01-2026 08:00"
    assert task["end_date"] == "02-01-2026 18:00"
    assert task["support_pic"] == "PM"
    assert task["issue_note"] == "noted"
    assert task["comments"] == [{"id": "5", "author": "Ada", "created_at": "01-01-2026 09:00", "body": "Hi"}]
    shaped = shape_utilization(
        {
            "user": {
                "full_name": "Ada",
                "role_title": "Dev",
                "workload_role": "DEVELOPER",
                "departments": ["IT"],
                "active_projects": [{"id": 1, "title": "Alpha", "status": "open"}],
            },
            "capacity": {
                "working_days": 20,
                "nominal_hours": 160,
                "leave_hours": 0,
                "training_hours": 0,
                "non_project_hours": 0,
                "bau_hours": 0,
                "unavailable_hours": 0,
                "effective_hours": 160,
                "max_capacity_pts": 80,
                "safe_capacity_pts": 64,
            },
            "workload": {
                "util_pct": 10,
                "utilization_status": "low",
                "current_state": "low",
                "current_state_pct": 5,
                "performance_pct": 5,
                "active_task_count": 1,
                "total_task_count": 1,
                "overdue_task_count": 0,
                "total_points": 4,
                "utilization_points": 8,
                "performance_points": 4,
                "tasks": [
                    {
                        "id": 3,
                        "title": "Hi",
                        "project": "Alpha",
                        "status_name": "To do",
                        "start_date": "01-12-2026",
                        "deadline": "-",
                        "points": 4,
                        "current_state_dist_pts": 4,
                        "utilization_dist_pts": 4,
                        "performance_dist_pts": 0,
                        "is_overdue": 0,
                        "quality_note": "",
                    }
                ],
            },
            "risks": [{"msg": "none"}],
            "period": {"start": "2026-12-01", "end": "2026-12-31"},
        }
    )
    assert shaped["name"] == "Ada"
    assert shaped["projects"][0]["title"] == "Alpha"
    assert shaped["tasks"][0]["end_date"] == ""
    assert shaped["capacity"]["safe_points"] == 64
    assert shaped["risks"] == ["none"]
    assert resolve_statuses("") == list(OPEN_STATUSES)
    assert resolve_statuses("Done, To do") == ["3", "1"]
    assert resolve_statuses("all") == list(dict.fromkeys(STATUSES.values()))
    assert one_status("todo") == "1"
    assert assignee_id(html) == "98"
    assert clean_note("  moved  ") == "moved"
    rubric = parse_effort_rubric(
        """
        <div id="methodology-modal">
          <div class="modal-body">
            <h6>Effort Point Definition</h6>
            <table>
              <tr><th>Points</th><th>Effective Effort Estimate</th></tr>
              <tr><td>1</td><td>≤ 2 jam</td></tr>
              <tr><td>2</td><td>&gt; 2 – 4 jam</td></tr>
              <tr><td>5</td><td>&gt; 8 – 10 jam</td></tr>
            </table>
            <p>Harus dipecah. Bukan priority.</p>
            <h6>Capacity Calculation</h6>
            <table><tr><th>Formula</th></tr><tr><td>Hours / 2</td></tr></table>
          </div>
        </div>
        """
    )
    assert [band["points"] for band in rubric["bands"]] == [1, 2, 5]
    assert rubric["bands"][1]["min_exclusive"] is True
    assert "priority" in rubric["rules"]
    assert "Hours / 2" not in rubric["rules"]
    assert score_hours(2, rubric["bands"])["points"] == 1
    assert score_hours(2.01, rubric["bands"])["points"] == 2
    assert score_hours(10, rubric["bands"]) == {"hours": 10.0, "points": 5, "band": "> 8 – 10 jam", "split": False}
    assert score_hours(10.01, rubric["bands"])["split"] is True
    assert score_hours(0, rubric["bands"])["points"] == 1
    try:
        parse_effort_rubric("<div>nope</div>")
    except RuntimeError:
        pass
    else:
        raise AssertionError("missing modal was accepted")
    try:
        one_status("all")
    except ValueError:
        pass
    else:
        raise AssertionError("all is not one status")
    try:
        clean_note("   ")
    except ValueError:
        pass
    else:
        raise AssertionError("blank note was accepted")


if __name__ == "__main__":
    _demo()
