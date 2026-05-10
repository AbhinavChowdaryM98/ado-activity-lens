# ADO My Ticket Activity Viewer

A Streamlit app to view your own Azure DevOps comment and status-change activity,
scoped to a project and date range. Authentication uses `az login` — no PAT required.

---

## Prerequisites

| Requirement | Notes |
|---|---|
| Python 3.11+ | Tested on 3.11/3.12 |
| Azure CLI | `az` must be on PATH |
| `az login` done | Run once before starting the app |
| ADO access | At least one org/project membership |

Install Azure CLI: https://learn.microsoft.com/cli/azure/install-azure-cli

---

## Setup

```bash
# 1. Clone / copy files into a directory
cd ado-activity-lens

# 2. Create virtual environment
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Authenticate (once per session / token expiry)
az login
```

---

## Run

```bash
streamlit run app.py
```

The app opens at http://localhost:8501 by default.

---

## File Structure

```
ado-activity-lens/
├── app.py           # Streamlit UI and layout
├── auth.py          # Token acquisition + identity resolution
├── ado_client.py    # All Azure DevOps REST API calls
├── pipeline.py      # Orchestration + data normalization
├── requirements.txt
└── README.md
```

---

## How it works

1. **auth.py** uses `AzureCliCredential` from `azure-identity` to
   silently obtain a Bearer token. No PAT is stored or needed.
2. **ado_client.py** uses that token to call ADO REST APIs:
   - Profile API → who am I
   - Accounts API → which orgs
   - Projects API → which projects (wellFormed only)
   - WIQL → work items changed in the date window
   - Work Item Updates → revisions where *you* changed State
   - Work Item Comments → comments *you* posted
3. **pipeline.py** joins all of the above into a list of `TicketActivity` objects,
   discarding tickets where you had no activity.
4. **app.py** renders the results in an expandable-per-ticket timeline.

---

## Limitations / Known Gaps

- WIQL caps at 200 results by default. Extend `_WIQL_BATCH` in `ado_client.py` and
  add pagination if your orgs have very high change volume.
- Comments API (`7.1-preview.3`) may 404 on work items in some process templates;
  these are silently skipped.
- Token TTL matches the az CLI token (~1 hour). Re-run `az login` if you see 401s.