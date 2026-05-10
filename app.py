"""
app.py – Streamlit entry point.

Run with:
    streamlit run app.py
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

import streamlit as st

from auth import AuthError, fetch_organizations, resolve_identity
from ado_client import ADOError, fetch_projects
from pipeline import TicketActivity, ActivityItem, build_ticket_activity

# ─── Page config ──────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="ADO · My Ticket Activity",
    page_icon="🎫",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ─── Custom CSS ───────────────────────────────────────────────────────────────

st.markdown(
    """
    <style>
        /* Tighten main padding */
        .block-container { padding-top: 2rem; padding-bottom: 2rem; max-width: 960px; }

        /* Section headers */
        .section-label {
            font-size: 0.72rem;
            font-weight: 700;
            letter-spacing: 0.12em;
            text-transform: uppercase;
            color: #888;
            margin-bottom: 0.25rem;
        }

        /* Auth badge */
        .auth-badge {
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            background: #1a2e1a;
            border: 1px solid #2e5c2e;
            border-radius: 999px;
            padding: 0.3rem 0.85rem;
            font-size: 0.82rem;
            color: #6fcf6f;
            font-weight: 500;
        }

        /* Activity timeline entries */
        .activity-entry {
            border-left: 2px solid #333;
            padding: 0.55rem 0 0.55rem 1rem;
            margin: 0.3rem 0;
        }
        .activity-ts {
            font-size: 0.74rem;
            color: #888;
            margin-bottom: 0.2rem;
        }
        .activity-state-change {
            font-size: 0.88rem;
            color: #e0e0e0;
        }
        .activity-comment {
            font-size: 0.88rem;
            color: #c8d8f0;
            white-space: pre-wrap;
        }
        .state-pill {
            display: inline-block;
            padding: 0.1rem 0.5rem;
            border-radius: 4px;
            font-size: 0.78rem;
            font-weight: 600;
            background: #2a2a2a;
            color: #aaa;
        }
        .state-pill.new {
            background: #1a2e1a;
            color: #6fcf6f;
        }
        .ticket-meta {
            font-size: 0.78rem;
            color: #777;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

# ─── Session state defaults ───────────────────────────────────────────────────

def _init_state():
    defaults = {
        "identity": None,
        "auth_error": None,
        "organizations": [],
        "selected_org": None,
        "projects": [],
        "selected_project": None,
        "selected_project_id": None,
        "results": None,
        "fetch_error": None,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v

_init_state()


# ─── Helpers ──────────────────────────────────────────────────────────────────

@st.cache_data(ttl=300, show_spinner=False)
def _cached_orgs(member_id: str, token: str) -> list[dict]:
    from auth import UserIdentity
    # Reconstruct a minimal identity for the call
    identity = resolve_identity(token)
    return fetch_organizations(identity)


@st.cache_data(ttl=300, show_spinner=False)
def _cached_projects(org: str, token: str) -> list[dict]:
    return fetch_projects(org, token)


def _fmt_ts(ts: datetime) -> str:
    local = ts.astimezone()  # system local time
    return local.strftime(f"{local.day} %b %Y  %H:%M")


# ─── Authentication section ───────────────────────────────────────────────────

def render_auth():
    st.markdown('<div class="section-label">Authentication</div>', unsafe_allow_html=True)

    if st.session_state.identity is None:
        with st.spinner("Resolving identity via az CLI…"):
            try:
                identity = resolve_identity()
                st.session_state.identity = identity
                st.session_state.auth_error = None
            except AuthError as exc:
                st.session_state.auth_error = str(exc)

    if st.session_state.auth_error:
        st.error(f"**Authentication failed**\n\n{st.session_state.auth_error}")
        if st.button("Retry"):
            st.session_state.identity = None
            st.session_state.auth_error = None
            st.rerun()
        st.stop()

    identity = st.session_state.identity
    st.markdown(
        f'<div class="auth-badge">✅ &nbsp;{identity.display_name} &nbsp;·&nbsp; {identity.email}</div>',
        unsafe_allow_html=True,
    )


# ─── Organization section ─────────────────────────────────────────────────────

def render_org_selector():
    st.markdown("")
    st.markdown('<div class="section-label">Organization</div>', unsafe_allow_html=True)

    identity = st.session_state.identity

    if not st.session_state.organizations:
        with st.spinner("Fetching organizations…"):
            try:
                orgs = _cached_orgs(identity.member_id, identity.token)
                st.session_state.organizations = orgs
            except (AuthError, ADOError) as exc:
                st.error(f"Could not fetch organizations: {exc}")
                st.stop()

    orgs = st.session_state.organizations

    if len(orgs) == 0:
        st.error("Your account has no accessible Azure DevOps organizations.")
        st.stop()
    elif len(orgs) == 1:
        org_name = orgs[0]["accountName"]
        st.session_state.selected_org = org_name
        st.info(f"Organization: **{org_name}** (auto-selected)")
    else:
        org_names = [o["accountName"] for o in orgs]
        current = st.session_state.selected_org
        idx = org_names.index(current) if current in org_names else 0
        selected = st.selectbox("Select Organization", org_names, index=idx)
        if selected != st.session_state.selected_org:
            st.session_state.selected_org = selected
            st.session_state.selected_project = None
            st.session_state.selected_project_id = None
            st.session_state.projects = []
            st.session_state.results = None
            st.rerun()


# ─── Project section ──────────────────────────────────────────────────────────

def render_project_selector():
    st.markdown('<div class="section-label">Project</div>', unsafe_allow_html=True)

    identity = st.session_state.identity
    org = st.session_state.selected_org

    if not st.session_state.projects:
        with st.spinner(f"Fetching projects for {org}…"):
            try:
                projects = _cached_projects(org, identity.token)
                st.session_state.projects = projects
            except ADOError as exc:
                st.error(f"Could not fetch projects: {exc}")
                st.stop()

    projects = st.session_state.projects
    if not projects:
        st.warning("No well-formed projects found in this organization.")
        st.stop()

    project_names = [p["name"] for p in projects]
    current = st.session_state.selected_project
    idx = project_names.index(current) if current in project_names else 0

    selected_name = st.selectbox("Select Project", project_names, index=idx)
    selected_proj = next((p for p in projects if p["name"] == selected_name), None)

    if selected_proj:
        st.session_state.selected_project = selected_proj["name"]
        st.session_state.selected_project_id = selected_proj["id"]


# ─── Date range section ───────────────────────────────────────────────────────

def render_date_range() -> tuple[datetime, datetime, bool]:
    """Returns (start_utc, end_utc, is_valid)."""
    st.markdown('<div class="section-label">Date Range</div>', unsafe_allow_html=True)

    today = date.today()
    default_start = today - timedelta(days=7)

    col1, col2 = st.columns(2)
    with col1:
        start = st.date_input("Start Date", value=default_start, max_value=today)
    with col2:
        end = st.date_input("End Date", value=today, max_value=today)

    errors = []
    if start > end:
        errors.append("Start date must be on or before end date.")
    if end > today:
        errors.append("End date cannot be in the future.")

    if errors:
        for e in errors:
            st.error(e)
        return None, None, False

    start_utc = datetime(start.year, start.month, start.day, 0, 0, 0, tzinfo=timezone.utc)
    end_utc = datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=timezone.utc)
    return start_utc, end_utc, True


# ─── Results rendering ────────────────────────────────────────────────────────

_TYPE_ICON = {
    "Bug": "🐛",
    "Task": "✅",
    "User Story": "📖",
    "Feature": "✨",
    "Epic": "🏔",
    "Issue": "⚠️",
    "Test Case": "🧪",
    "Impediment": "🚧",
}


def _type_icon(wi_type: str) -> str:
    return _TYPE_ICON.get(wi_type, "🎫")


def render_results(tickets: list[TicketActivity]):
    st.markdown("---")
    n = len(tickets)
    if n == 0:
        st.info("No ticket activity by you in the selected date range.")
        return

    st.markdown(f"### {n} ticket{'s' if n != 1 else ''} with your activity")

    for ticket in tickets:
        icon = _type_icon(ticket.work_item_type)
        n_activities = len(ticket.activities)
        header = f"{icon} **#{ticket.id}** &nbsp; {ticket.title}"
        sub = f"{ticket.work_item_type} · {ticket.current_state} · {n_activities} update{'s' if n_activities != 1 else ''}"

        with st.expander(f"{icon} #{ticket.id} — {ticket.title}", expanded=False):
            st.markdown(
                f'<div class="ticket-meta">{ticket.work_item_type} &nbsp;·&nbsp; '
                f'State: <strong>{ticket.current_state}</strong>'
                + (f" &nbsp;·&nbsp; Assigned: {ticket.assigned_to}" if ticket.assigned_to else "")
                + "</div>",
                unsafe_allow_html=True,
            )
            st.markdown("")

            for act in ticket.activities:
                ts_str = _fmt_ts(act.timestamp)
                if act.kind == "status_change":
                    st.markdown(
                        f'<div class="activity-entry">'
                        f'<div class="activity-ts">📌 {ts_str}</div>'
                        f'<div class="activity-state-change">'
                        f'State changed: '
                        f'<span class="state-pill">{act.old_state}</span>'
                        f' → '
                        f'<span class="state-pill new">{act.new_state}</span>'
                        f'</div>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )
                else:
                    # Escape any HTML in comment text
                    safe_text = (act.text or "").replace("<", "&lt;").replace(">", "&gt;")
                    st.markdown(
                        f'<div class="activity-entry">'
                        f'<div class="activity-ts">💬 {ts_str}</div>'
                        f'<div class="activity-comment">{safe_text}</div>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )


# ─── Main layout ──────────────────────────────────────────────────────────────

def main():
    st.title("🎫 Azure DevOps — My Ticket Activity")
    st.markdown(
        "View your comments and status changes across work items in a selected date range.",
        help="Read-only. Only shows activity by the authenticated user.",
    )
    st.markdown("---")

    # Auth
    render_auth()
    if not st.session_state.identity:
        return

    st.markdown("---")

    # Org / Project selectors
    col_org, col_proj = st.columns([1, 2])
    with col_org:
        render_org_selector()
    with col_proj:
        if st.session_state.selected_org:
            render_project_selector()

    if not st.session_state.selected_org or not st.session_state.selected_project:
        return

    st.markdown("---")

    # Date range
    start_utc, end_utc, date_valid = render_date_range()

    st.markdown("")

    # Fetch button
    fetch_clicked = st.button("🔍 Fetch My Ticket Updates", type="primary", use_container_width=False)

    if fetch_clicked:
        if not date_valid:
            st.error("Fix date range errors before fetching.")
            return

        st.session_state.results = None
        st.session_state.fetch_error = None

        progress_bar = st.progress(0, text="Starting…")
        status_text = st.empty()

        def _cb(msg: str, frac: float):
            progress_bar.progress(min(frac, 1.0), text=msg)
            status_text.markdown(f"<small style='color:#888'>{msg}</small>", unsafe_allow_html=True)

        try:
            tickets = build_ticket_activity(
                org=st.session_state.selected_org,
                project=st.session_state.selected_project,
                project_id=st.session_state.selected_project_id,
                identity=st.session_state.identity,
                start_utc=start_utc,
                end_utc=end_utc,
                progress_cb=_cb,
            )
            st.session_state.results = tickets
        except (RuntimeError, ADOError) as exc:
            st.session_state.fetch_error = str(exc)
        finally:
            progress_bar.empty()
            status_text.empty()

    if st.session_state.fetch_error:
        st.error(f"**Fetch failed**\n\n{st.session_state.fetch_error}")

    if st.session_state.results is not None:
        render_results(st.session_state.results)


if __name__ == "__main__":
    main()
