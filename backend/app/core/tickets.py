"""
Short-lived, single-use tickets for WebSocket and EventSource connections.

Browsers cannot set headers on those handshakes, and an API key in a query
string ends up in access logs and browser history. The client exchanges its key
for a ticket over a normal authenticated request and puts only the ticket in
the URL. Access is checked again when the ticket is redeemed.
"""
from __future__ import annotations

import hashlib
import secrets
from typing import Optional

from app.config import settings
from app.core.authz import INSECURE_PRINCIPAL, Principal
from app.core.kv import get_kv

TICKET_TTL_SECONDS = 30
LOGIN_CODE_TTL_SECONDS = 60


def _key(ticket: str) -> str:
    return "spaider:ticket:" + hashlib.sha256(ticket.encode()).hexdigest()


async def _issue(prefix: str, principal: Principal, seconds: int) -> str:
    ticket = prefix + secrets.token_urlsafe(32)
    await get_kv().set(_key(ticket), principal.id, ex=seconds)
    return ticket


async def issue_ticket(principal: Principal) -> str:
    return await _issue("tk-", principal, TICKET_TTL_SECONDS)


async def issue_login_code(principal: Principal) -> str:
    """For ``spaider studio``: opens one session in a browser. Not accepted anywhere else."""
    return await _issue("lc-", principal, LOGIN_CODE_TTL_SECONDS)


async def redeem_ticket(ticket: Optional[str]) -> Optional[Principal]:
    """The ticket's principal, once only. None if unknown, expired, used or disabled."""
    return await _redeem("tk-", ticket)


async def redeem_login_code(code: Optional[str]) -> Optional[Principal]:
    return await _redeem("lc-", code)


async def _redeem(prefix: str, ticket: Optional[str]) -> Optional[Principal]:
    if settings.spaider_insecure_dev:
        return INSECURE_PRINCIPAL
    if not ticket or not ticket.startswith(prefix):
        return None
    principal_id = await get_kv().getdel(_key(ticket))
    if principal_id is None:
        return None
    from app.services.identity_service import get_identity_service

    return await get_identity_service().principal_by_id(principal_id)
