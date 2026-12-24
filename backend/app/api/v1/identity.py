"""
Identity API: bootstrap, callers, keys, members, service accounts and groups.

Two routes need no key: ``/auth/bootstrap`` works once, and only with the operator's
``SPAIDER_BOOTSTRAP_TOKEN``. ``/auth/session`` exchanges a key or a login code for a browser's session.
"""
from __future__ import annotations

import hmac
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.config import settings
from app.core.authz import (
    SESSION_COOKIE,
    Action,
    KBRole,
    OrgAction,
    OrgRole,
    Principal,
    accessible_kbs,
    authorize,
    get_principal,
    has_org_wide_access,
    org_actions,
    require_org,
    resolve_token,
    session_of,
)
from app.core.tickets import (
    LOGIN_CODE_TTL_SECONDS,
    TICKET_TTL_SECONDS,
    issue_login_code,
    issue_ticket,
    redeem_login_code,
)
from app.services.identity_service import (
    AlreadyBootstrapped,
    UnknownPrincipal,
    get_identity_service,
)

public_router = APIRouter()
router = APIRouter()


class BootstrapRequest(BaseModel):
    org_name: str = Field(min_length=1, max_length=200)
    owner_name: str = Field(min_length=1, max_length=200)
    email: Optional[str] = None


class UserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: Optional[str] = None
    org_role: OrgRole = OrgRole.MEMBER
    clearance_level: int = Field(default=1, ge=1, le=5)


class ServiceAccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    role: KBRole = KBRole.EDITOR
    clearance_level: int = Field(default=1, ge=1, le=5)


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class RoleAssignment(BaseModel):
    role: KBRole


def _check_clearance(auth: Principal, requested: int) -> None:
    if requested > auth.clearance_level:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Cannot exceed your own clearance level.")


def _not_found(exc: UnknownPrincipal) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, detail="Principal not found in this organization.")


@public_router.post("/auth/bootstrap", status_code=201)
async def bootstrap(
    body: BootstrapRequest,
    x_bootstrap_token: Optional[str] = Header(default=None, alias="X-Bootstrap-Token"),
):
    """Create the first organization and its owner. Works exactly once."""
    expected = settings.spaider_bootstrap_token
    if not expected or not x_bootstrap_token or not hmac.compare_digest(expected, x_bootstrap_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Bootstrap is not available.")
    try:
        return await get_identity_service().bootstrap(body.org_name, body.owner_name, body.email)
    except AlreadyBootstrapped as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc


class SignIn(BaseModel):
    """One of the two: an API key, or the code from ``spaider studio``."""

    api_key: Optional[str] = Field(default=None, max_length=200)
    code: Optional[str] = Field(default=None, max_length=200)


_REFUSED = {
    "unknown": (status.HTTP_401_UNAUTHORIZED, "This server does not know that key."),
    "replaced": (status.HTTP_401_UNAUTHORIZED, "That key was replaced or withdrawn. Use the new one."),
    "disabled": (
        status.HTTP_403_FORBIDDEN, "This account is disabled. An administrator can enable it again, under Members.",
    ),
}


def _cookie_options(request: Request) -> dict:
    # Behind a proxy the API itself is reached without TLS.
    secure = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto", ""))
    return {"path": "/api", "httponly": True, "samesite": "strict", "secure": secure}


@public_router.post("/auth/session", status_code=201)
async def sign_in(body: SignIn, request: Request, response: Response):
    """Sign a browser in to the Studio.

    The answer sets a cookie that scripts cannot read. It ends after `STUDIO_SESSION_DAYS`, when the person
    signs out, and when their keys are replaced or their account is disabled.
    """
    service = get_identity_service()
    if body.code:
        principal = await redeem_login_code(body.code)
        if principal is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                detail="This link was used already or is too old. Run `spaider studio` again.",
            )
    else:
        key = (body.api_key or "").strip()
        principal = await resolve_token(key)
        if principal is None:
            code, reason = _REFUSED[await service.why_refused(key)]
            raise HTTPException(code, detail=reason)
    if not principal.insecure:
        days = settings.studio_session_days
        token = await service.start_session(principal.id, days)
        response.set_cookie(SESSION_COOKIE, token, max_age=days * 86400, **_cookie_options(request))
    return _about(principal)


@public_router.delete("/auth/session", status_code=204)
async def sign_out(request: Request, response: Response):
    """End this browser's session."""
    token = session_of(request)
    if token:
        await get_identity_service().end_session(token)
    response.delete_cookie(SESSION_COOKIE, **_cookie_options(request))


@router.post("/auth/login-code", status_code=201)
async def create_login_code(auth: Principal = Depends(get_principal)):
    """A code that signs one browser in, once, within a minute. `spaider studio` puts it into the address it opens."""
    return {"code": await issue_login_code(auth), "expires_in": LOGIN_CODE_TTL_SECONDS}


@router.get("/auth/whoami")
async def whoami(auth: Principal = Depends(get_principal)):
    """Who is calling, and what they may do in the organization."""
    audits = has_org_wide_access(auth, Action.AUDIT) or auth.insecure or bool(await accessible_kbs(auth, Action.AUDIT))
    return {**_about(auth), "may_audit": audits}


def _about(auth: Principal) -> dict:
    return {
        "id": auth.id,
        "kind": auth.kind,
        "name": auth.name,
        "org_id": auth.org_id,
        "org_role": auth.org_role,
        "clearance_level": auth.clearance_level,
        "default_kb": auth.default_kb,
        "org_actions": org_actions(auth),
    }


@router.post("/auth/ticket", status_code=201)
async def create_ticket(auth: Principal = Depends(get_principal)):
    """A single-use ticket for one WebSocket or event-stream connection."""
    return {"ticket": await issue_ticket(auth), "expires_in": TICKET_TTL_SECONDS}


@router.post("/auth/rotate")
async def rotate_own_key(auth: Principal = Depends(get_principal)):
    """Replace every key the caller holds with a new one, shown once."""
    if auth.insecure:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="No key exists in insecure dev mode.")
    return {"api_key": await get_identity_service().rotate_key(auth.id)}


@router.get("/principals")
async def list_principals(auth: Principal = Depends(get_principal)):
    await require_org(auth, OrgAction.MANAGE_PRINCIPALS)
    return {"principals": await get_identity_service().list_principals(auth.org_id)}


@router.post("/users", status_code=201)
async def create_user(body: UserCreate, auth: Principal = Depends(get_principal)):
    await require_org(auth, OrgAction.MANAGE_PRINCIPALS)
    _check_clearance(auth, body.clearance_level)
    if body.org_role == OrgRole.SERVICE:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Users cannot hold the service role.")
    if body.org_role == OrgRole.OWNER and auth.org_role != OrgRole.OWNER and not auth.insecure:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an owner can create an owner.")
    return await get_identity_service().create_user(
        auth.org_id,
        body.name,
        email=body.email,
        org_role=body.org_role.value,
        clearance_level=body.clearance_level,
        created_by=auth.id,
    )


async def _someone_else(auth: Principal, principal_id: str) -> None:
    """Whether the caller may change this account at all."""
    await require_org(auth, OrgAction.MANAGE_PRINCIPALS)
    target_role = await get_identity_service().org_role_of(auth.org_id, principal_id)
    if target_role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Principal not found in this organization.")
    if auth.insecure:
        return
    if principal_id == auth.id:
        # Nobody locks themselves out, and an organization keeps an owner.
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Someone else has to change your own account.")
    if target_role == OrgRole.OWNER and auth.org_role != OrgRole.OWNER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an owner can change the account of an owner.")


class Clearance(BaseModel):
    clearance_level: int = Field(ge=1, le=5)


@router.put("/principals/{principal_id}/clearance")
async def set_clearance(principal_id: str, body: Clearance, auth: Principal = Depends(get_principal)):
    """How sensitive a piece of knowledge someone can see, in every knowledge base. Applies at once."""
    await _someone_else(auth, principal_id)
    _check_clearance(auth, body.clearance_level)
    known = {item["id"]: item for item in await get_identity_service().list_principals(auth.org_id)}
    _check_clearance(auth, known[principal_id]["clearance_level"])
    try:
        await get_identity_service().set_clearance(auth.org_id, principal_id, body.clearance_level)
    except UnknownPrincipal as exc:
        raise _not_found(exc) from exc
    return {"success": True}


@router.delete("/principals/{principal_id}")
async def disable_principal(principal_id: str, auth: Principal = Depends(get_principal)):
    """Disable a user or service account and revoke all of its keys. Its roles are kept, and it can be enabled again."""
    await _someone_else(auth, principal_id)
    await get_identity_service().disable_principal(auth.org_id, principal_id)
    return {"success": True}


@router.post("/principals/{principal_id}/enable")
async def enable_principal(principal_id: str, auth: Principal = Depends(get_principal)):
    """Let a disabled account in again, with the roles it had. Its old keys stay revoked: the new one is shown once."""
    await _someone_else(auth, principal_id)
    try:
        return {"api_key": await get_identity_service().enable_principal(auth.org_id, principal_id)}
    except UnknownPrincipal as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This account is not disabled.") from exc


@router.get("/groups")
async def list_groups(auth: Principal = Depends(get_principal)):
    """Groups with their members, and on how many knowledge bases each has a role."""
    await require_org(auth, OrgAction.MANAGE_PRINCIPALS)
    return {"groups": await get_identity_service().list_groups(auth.org_id)}


@router.delete("/groups/{group_id}")
async def delete_group(group_id: str, auth: Principal = Depends(get_principal)):
    """Delete a group and the roles it had. Its members stay, with the roles of their own."""
    await require_org(auth, OrgAction.MANAGE_PRINCIPALS)
    try:
        await get_identity_service().delete_group(auth.org_id, group_id)
    except UnknownPrincipal as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Group not found in this organization.") from exc
    return {"success": True}


@router.post("/groups", status_code=201)
async def create_group(body: GroupCreate, auth: Principal = Depends(get_principal)):
    await require_org(auth, OrgAction.MANAGE_PRINCIPALS)
    return await get_identity_service().create_group(auth.org_id, body.name, created_by=auth.id)


@router.put("/groups/{group_id}/members/{principal_id}")
async def add_group_member(group_id: str, principal_id: str, auth: Principal = Depends(get_principal)):
    await require_org(auth, OrgAction.MANAGE_PRINCIPALS)
    try:
        await get_identity_service().add_to_group(auth.org_id, group_id, principal_id)
    except UnknownPrincipal as exc:
        raise _not_found(exc) from exc
    return {"success": True}


@router.delete("/groups/{group_id}/members/{principal_id}")
async def remove_group_member(group_id: str, principal_id: str, auth: Principal = Depends(get_principal)):
    await require_org(auth, OrgAction.MANAGE_PRINCIPALS)
    await get_identity_service().remove_from_group(auth.org_id, group_id, principal_id)
    return {"success": True}


@router.get("/agents/{agent_id}/members")
async def list_members(agent_id: str, auth: Principal = Depends(get_principal)):
    await authorize(auth, agent_id, Action.MANAGE)
    return {"members": await get_identity_service().list_members(agent_id)}


@router.put("/agents/{agent_id}/members/{principal_id}")
async def set_member_role(
    agent_id: str,
    principal_id: str,
    body: RoleAssignment,
    auth: Principal = Depends(get_principal),
):
    await authorize(auth, agent_id, Action.MANAGE)
    try:
        await get_identity_service().grant_role(
            auth.org_id, agent_id, principal_id, body.role.value, granted_by=auth.id
        )
    except UnknownPrincipal as exc:
        raise _not_found(exc) from exc
    return {"success": True}


@router.delete("/agents/{agent_id}/members/{principal_id}")
async def remove_member(agent_id: str, principal_id: str, auth: Principal = Depends(get_principal)):
    await authorize(auth, agent_id, Action.MANAGE)
    await get_identity_service().revoke_role(agent_id, principal_id)
    return {"success": True}


@router.post("/agents/{agent_id}/service-accounts", status_code=201)
async def create_service_account(
    agent_id: str,
    body: ServiceAccountCreate,
    auth: Principal = Depends(get_principal),
):
    """Create a service account bound to this KB. Its key is shown once."""
    await authorize(auth, agent_id, Action.MANAGE)
    _check_clearance(auth, body.clearance_level)
    return await get_identity_service().create_service_account(
        auth.org_id,
        agent_id,
        body.name,
        role=body.role.value,
        clearance_level=body.clearance_level,
        created_by=auth.id,
    )
