"""
auth.py – AAD token acquisition and user identity resolution.

Uses `az` CLI (already authenticated via `az login`) to obtain a Bearer token
for the Azure DevOps resource, then resolves the caller's profile.
"""

from azure.identity import AzureCliCredential
import requests
from dataclasses import dataclass
from typing import Optional

ADO_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
PROFILE_URL = "https://app.vssps.visualstudio.com/_apis/profile/profiles/me?api-version=7.1"
ACCOUNTS_URL_TMPL = "https://app.vssps.visualstudio.com/_apis/accounts?memberId={member_id}&api-version=7.1"


@dataclass
class UserIdentity:
    display_name: str
    email: str
    member_id: str          # publicAlias / subjectDescriptor used for filtering
    descriptor: str         # full descriptor string
    token: str              # Bearer token (not shown in UI)


class AuthError(Exception):
    pass


def _get_az_token() -> str:
    """
    Use azure.identity.AzureCliCredential to obtain a Bearer token for ADO.
    Raises AuthError if az CLI is unavailable or not logged in.
    """
    try:
        credential = AzureCliCredential()
        # ADO requires the scope format "resource_id/.default"
        token_obj = credential.get_token(f"{ADO_RESOURCE}/.default")
        return token_obj.token
    except Exception as exc:
        raise AuthError(
            f"Failed to get Azure CLI token.\n\n"
            f"Run `az login` and try again.\n\nDetails: {exc}"
        )


def _headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def resolve_identity(token: Optional[str] = None) -> UserIdentity:
    """
    Obtain a token (if not provided) and resolve the caller's identity.
    Returns a UserIdentity dataclass.
    """
    if token is None:
        token = _get_az_token()

    resp = requests.get(PROFILE_URL, headers=_headers(token), timeout=15)
    if resp.status_code == 401:
        raise AuthError(
            "Access token was rejected by Azure DevOps (401). "
            "Run `az login` to refresh credentials."
        )
    if not resp.ok:
        raise AuthError(
            f"Profile API returned {resp.status_code}: {resp.text[:300]}"
        )

    profile = resp.json()
    display_name = profile.get("displayName", "Unknown")
    email = profile.get("emailAddress", "")
    member_id = profile.get("id", "")         # GUID used for accounts lookup
    descriptor = profile.get("descriptor", member_id)

    return UserIdentity(
        display_name=display_name,
        email=email,
        member_id=member_id,
        descriptor=descriptor,
        token=token,
    )


def fetch_organizations(identity: UserIdentity) -> list[dict]:
    """
    Return list of dicts: [{accountName, accountId, ...}, ...]
    Sorted by accountName.
    """
    url = ACCOUNTS_URL_TMPL.format(member_id=identity.member_id)
    resp = requests.get(url, headers=_headers(identity.token), timeout=15)
    if not resp.ok:
        raise AuthError(
            f"Accounts API returned {resp.status_code}: {resp.text[:300]}"
        )
    orgs = resp.json().get("value", [])
    return sorted(orgs, key=lambda o: o.get("accountName", "").lower())
