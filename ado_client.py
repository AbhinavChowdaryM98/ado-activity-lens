"""
ado_client.py – Azure DevOps REST API wrappers.

All network calls live here. The rest of the app is pure data transformation.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Optional

import requests

from auth import UserIdentity

# ─── Base URL helpers ──────────────────────────────────────────────────────────

def _ado_url(org: str, path: str) -> str:
    return f"https://dev.azure.com/{org}/{path}"


def _vsrm_url(org: str, path: str) -> str:
    # For VSTS profile/account APIs
    return f"https://app.vssps.visualstudio.com/{path}"


def _headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


# ─── Generic request helper with retry/backoff ─────────────────────────────────

class ADOError(Exception):
    pass


def _get(url: str, token: str, params: Optional[dict] = None, retries: int = 3) -> dict:
    for attempt in range(retries):
        try:
            resp = requests.get(
                url,
                headers=_headers(token),
                params=params,
                timeout=20,
            )
        except requests.RequestException as exc:
            if attempt == retries - 1:
                raise ADOError(f"Network error: {exc}") from exc
            time.sleep(2 ** attempt)
            continue

        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", 5))
            time.sleep(retry_after)
            continue

        if not resp.ok:
            raise ADOError(
                f"ADO API {resp.status_code} at {url}\n{resp.text[:400]}"
            )

        return resp.json()
    raise ADOError(f"Request failed after {retries} retries: {url}")


def _post(url: str, token: str, payload: dict, retries: int = 3) -> dict:
    for attempt in range(retries):
        try:
            resp = requests.post(
                url,
                headers=_headers(token),
                json=payload,
                timeout=20,
            )
        except requests.RequestException as exc:
            if attempt == retries - 1:
                raise ADOError(f"Network error: {exc}") from exc
            time.sleep(2 ** attempt)
            continue

        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", 5))
            time.sleep(retry_after)
            continue

        if not resp.ok:
            raise ADOError(
                f"ADO API {resp.status_code} at {url}\n{resp.text[:400]}"
            )

        return resp.json()
    raise ADOError(f"Request failed after {retries} retries: {url}")


# ─── Projects ──────────────────────────────────────────────────────────────────

def fetch_projects(org: str, token: str) -> list[dict]:
    """
    Return list of well-formed projects: [{id, name, ...}]
    Handles pagination ($top=200, continuationToken).
    """
    projects = []
    url = _ado_url(org, "_apis/projects")
    params = {"api-version": "7.1", "$top": 200, "stateFilter": "wellFormed"}

    while url:
        data = _get(url, token, params=params)
        projects.extend(data.get("value", []))
        # ADO uses a continuationToken header, not a next-link in body
        # For projects list this is rarely needed but handle gracefully
        if len(data.get("value", [])) < 200:
            break
        # If more pages exist the response count equals $top; increment skip
        params["$skip"] = params.get("$skip", 0) + 200

    return sorted(projects, key=lambda p: p.get("name", "").lower())


# ─── WIQL ──────────────────────────────────────────────────────────────────────

_WIQL_BATCH = 200   # max IDs returnable per WIQL query

def wiql_changed_items(
    org: str,
    project: str,
    token: str,
    start_utc: datetime,
    end_utc: datetime,
) -> list[int]:
    """
    Return all work-item IDs whose System.ChangedDate falls within [start, end].
    This intentionally over-collects; per-user filtering happens later.
    """
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    start_str = start_utc.strftime(fmt)
    end_str = end_utc.strftime(fmt)

    wiql = {
        "query": (
            f"SELECT [System.Id] FROM WorkItems "
            f"WHERE [System.TeamProject] = @project "
            f"AND [System.ChangedDate] >= '{start_str}' "
            f"AND [System.ChangedDate] <= '{end_str}' "
            f"ORDER BY [System.ChangedDate] DESC"
        )
    }

    url = _ado_url(org, f"{project}/_apis/wit/wiql?timePrecision=true&api-version=7.1&$top={_WIQL_BATCH}")
    data = _post(url, token, wiql)
    items = data.get("workItems", [])
    return [item["id"] for item in items]


# ─── Work item metadata (batch) ────────────────────────────────────────────────

_FIELDS = [
    "System.Id",
    "System.Title",
    "System.WorkItemType",
    "System.State",
    "System.AssignedTo",
]
_BATCH_SIZE = 200


def fetch_work_items_metadata(org: str, token: str, ids: list[int]) -> dict[int, dict]:
    """
    Batch-fetch metadata for a list of work-item IDs.
    Returns {id: {id, title, type, state, assigned_to}}.
    """
    if not ids:
        return {}

    result = {}
    for i in range(0, len(ids), _BATCH_SIZE):
        batch = ids[i : i + _BATCH_SIZE]
        url = _ado_url(org, f"_apis/wit/workitemsbatch?api-version=7.1")
        data = _post(url, token, {"ids": batch, "fields": _FIELDS})
        for item in data.get("value", []):
            f = item.get("fields", {})
            assigned = f.get("System.AssignedTo")
            result[item["id"]] = {
                "id": item["id"],
                "title": f.get("System.Title", "(no title)"),
                "type": f.get("System.WorkItemType", ""),
                "state": f.get("System.State", ""),
                "assigned_to": (
                    assigned.get("displayName", "") if isinstance(assigned, dict) else (assigned or "")
                ),
            }
    return result


# ─── Work item updates (revisions) ────────────────────────────────────────────

def fetch_state_changes(
    org: str,
    project: str,
    token: str,
    work_item_id: int,
    user_identity: UserIdentity,
    start_utc: datetime,
    end_utc: datetime,
) -> list[dict]:
    """
    Return list of state-change events made by the current user within the date range.
    Each: {timestamp, old_state, new_state, revision}
    """
    url = _ado_url(
        org,
        f"{project}/_apis/wit/workItems/{work_item_id}/updates?api-version=7.1&$top=200",
    )
    data = _get(url, token)
    updates = data.get("value", [])

    result = []
    for rev in updates:
        changed_date_str = rev.get("fields", {}).get("System.ChangedDate", {})
        changed_by = rev.get("fields", {}).get("System.ChangedBy", {})

        # Parse changed date
        if isinstance(changed_date_str, dict):
            changed_date_str = changed_date_str.get("newValue", "")
        if not changed_date_str:
            continue

        try:
            ts = datetime.fromisoformat(changed_date_str.replace("Z", "+00:00"))
        except ValueError:
            continue

        # Date range check
        if not (start_utc.replace(tzinfo=timezone.utc) <= ts <= end_utc.replace(tzinfo=timezone.utc)):
            continue

        # Author check — match by display name or descriptor/uniqueName
        if not _is_current_user(changed_by, user_identity):
            continue

        # State change check
        state_field = rev.get("fields", {}).get("System.State")
        if not state_field or not isinstance(state_field, dict):
            continue
        old_val = state_field.get("oldValue")
        new_val = state_field.get("newValue")
        if not new_val or old_val == new_val:
            continue

        result.append({
            "timestamp": ts,
            "old_state": old_val or "—",
            "new_state": new_val,
            "revision": rev.get("rev"),
        })

    return result


def _is_current_user(changed_by_field: object, identity: UserIdentity) -> bool:
    """
    ADO returns changedBy as either a dict (with uniqueName/displayName)
    or a plain string. Match against the resolved identity.
    """
    if isinstance(changed_by_field, dict):
        unique_name = changed_by_field.get("uniqueName", "")
        display_name = changed_by_field.get("displayName", "")
        return (
            unique_name.lower() == identity.email.lower()
            or display_name.lower() == identity.display_name.lower()
            or unique_name.lower() == identity.descriptor.lower()
        )
    if isinstance(changed_by_field, str):
        return changed_by_field.lower() in (
            identity.email.lower(),
            identity.display_name.lower(),
        )
    return False


# ─── Work item comments ────────────────────────────────────────────────────────

def fetch_comments(
    org: str,
    project: str,
    token: str,
    work_item_id: int,
    user_identity: UserIdentity,
    start_utc: datetime,
    end_utc: datetime,
) -> list[dict]:
    """
    Return list of comments by current user within date range.
    Each: {timestamp, text, comment_id}
    """
    url = _ado_url(
        org,
        f"{project}/_apis/wit/workItems/{work_item_id}/comments?api-version=7.1-preview.3",
    )
    try:
        data = _get(url, token)
    except ADOError:
        # Comments API may 404 on some work item types; skip gracefully
        return []

    result = []
    for comment in data.get("comments", []):
        created_str = comment.get("createdDate", "")
        created_by = comment.get("createdBy", {})

        if not created_str:
            continue

        try:
            ts = datetime.fromisoformat(created_str.replace("Z", "+00:00"))
        except ValueError:
            continue

        if not (start_utc.replace(tzinfo=timezone.utc) <= ts <= end_utc.replace(tzinfo=timezone.utc)):
            continue

        if not _is_current_user(created_by, user_identity):
            continue

        # Strip HTML tags from comment text (ADO returns HTML)
        text = _strip_html(comment.get("text", ""))

        result.append({
            "timestamp": ts,
            "text": text,
            "comment_id": comment.get("id"),
        })

    return result


def _strip_html(html: str) -> str:
    """Minimal HTML stripping — removes tags, decodes common entities."""
    import re
    text = re.sub(r"<[^>]+>", "", html)
    text = (
        text.replace("&amp;", "&")
            .replace("&lt;", "<")
            .replace("&gt;", ">")
            .replace("&quot;", '"')
            .replace("&#39;", "'")
            .replace("&nbsp;", " ")
    )
    return text.strip()
