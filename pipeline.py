"""
pipeline.py – Orchestrates fetching and normalization into the ticket-centric model.

Returns a list of TicketActivity objects, sorted by most-recent activity.
Designed to be called from the Streamlit app under a spinner.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

from auth import UserIdentity
from ado_client import (
    ADOError,
    fetch_comments,
    fetch_state_changes,
    fetch_work_items_metadata,
    wiql_changed_items,
)


# ─── Data model ───────────────────────────────────────────────────────────────

@dataclass
class ActivityItem:
    kind: str           # "status_change" | "comment"
    timestamp: datetime
    # status_change fields
    old_state: Optional[str] = None
    new_state: Optional[str] = None
    revision: Optional[int] = None
    # comment fields
    text: Optional[str] = None
    comment_id: Optional[int] = None


@dataclass
class TicketActivity:
    id: int
    title: str
    work_item_type: str
    current_state: str
    assigned_to: str
    project: str
    activities: list[ActivityItem] = field(default_factory=list)

    @property
    def latest_activity(self) -> Optional[datetime]:
        if not self.activities:
            return None
        return max(a.timestamp for a in self.activities)


# ─── Pipeline entry point ─────────────────────────────────────────────────────

def build_ticket_activity(
    org: str,
    project: str,
    project_id: str,
    identity: UserIdentity,
    start_utc: datetime,
    end_utc: datetime,
    progress_cb: Optional[Callable[[str, float], None]] = None,
) -> list[TicketActivity]:
    """
    Main pipeline.

    progress_cb(message, fraction) is called with status updates (0.0–1.0).
    Returns TicketActivity list sorted by most-recent activity descending.
    """

    def _prog(msg: str, frac: float):
        if progress_cb:
            progress_cb(msg, frac)

    token = identity.token

    # Ensure datetimes are UTC-aware
    if start_utc.tzinfo is None:
        start_utc = start_utc.replace(tzinfo=timezone.utc)
    if end_utc.tzinfo is None:
        end_utc = end_utc.replace(tzinfo=timezone.utc)

    # 1. WIQL – collect candidate IDs
    _prog("Running WIQL query to find changed work items…", 0.05)
    try:
        ids = wiql_changed_items(org, project, token, start_utc, end_utc)
    except ADOError as exc:
        raise RuntimeError(f"WIQL query failed: {exc}") from exc

    if not ids:
        return []

    # 2. Batch-fetch metadata
    _prog(f"Fetching metadata for {len(ids)} work items…", 0.15)
    try:
        metadata = fetch_work_items_metadata(org, token, ids)
    except ADOError as exc:
        raise RuntimeError(f"Metadata fetch failed: {exc}") from exc

    # 3. Per-ticket expansion
    results: list[TicketActivity] = []
    total = len(ids)

    for idx, wi_id in enumerate(ids):
        frac = 0.15 + 0.80 * (idx / total)
        _prog(f"Analysing work item {wi_id} ({idx + 1}/{total})…", frac)

        meta = metadata.get(wi_id)
        if not meta:
            continue

        # 3a. State changes
        try:
            state_changes = fetch_state_changes(
                org, project, token, wi_id, identity, start_utc, end_utc
            )
        except ADOError:
            state_changes = []

        # 3b. Comments
        try:
            comments = fetch_comments(
                org, project, token, wi_id, identity, start_utc, end_utc
            )
        except ADOError:
            comments = []

        # 3c. Relevance gate
        if not state_changes and not comments:
            continue

        # 3d. Build activity list
        activities: list[ActivityItem] = []
        for sc in state_changes:
            activities.append(
                ActivityItem(
                    kind="status_change",
                    timestamp=sc["timestamp"],
                    old_state=sc["old_state"],
                    new_state=sc["new_state"],
                    revision=sc.get("revision"),
                )
            )
        for c in comments:
            activities.append(
                ActivityItem(
                    kind="comment",
                    timestamp=c["timestamp"],
                    text=c["text"],
                    comment_id=c.get("comment_id"),
                )
            )

        activities.sort(key=lambda a: a.timestamp)

        results.append(
            TicketActivity(
                id=wi_id,
                title=meta["title"],
                work_item_type=meta["type"],
                current_state=meta["state"],
                assigned_to=meta["assigned_to"],
                project=project,
                activities=activities,
            )
        )

    _prog("Done.", 1.0)

    # Sort tickets: most-recent activity first
    results.sort(key=lambda t: t.latest_activity or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return results
