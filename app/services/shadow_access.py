"""Single-owner research beta access; not general patient authentication."""
from __future__ import annotations

import hashlib
import hmac
import os
import uuid
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.decision_session import DecisionSession

COOKIE = 'shadow_beta_session'
COOKIE_PATH = '/decision-sessions'


def _on_render() -> bool:
    return os.getenv('RENDER', '').lower() not in ('', '0', 'false')


def _local_only(request: Request) -> None:
    host = request.url.hostname
    client = request.client.host if request.client else ''
    if not ((host in ('localhost', '127.0.0.1', '::1') and client in ('127.0.0.1', '::1'))
            or (host == 'testserver' and client == 'testclient')):
        raise HTTPException(403, 'Shadow je lokálně dostupný jen z tohoto počítače.')
    _same_origin(request)


def _same_origin(request: Request) -> None:
    if request.headers.get('sec-fetch-site', '').lower() == 'cross-site':
        raise HTTPException(403, 'Nepovolený původ požadavku.')
    origin = request.headers.get('origin')
    if origin:
        try:
            parsed = urlsplit(origin)
            valid = (parsed.scheme in ('http', 'https') and parsed.netloc.lower() == request.headers.get('host', '').lower()
                     and (not _on_render() or parsed.scheme == 'https'))
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(403, 'Nepovolený původ požadavku.')


def _config(request: Request):
    # Reuse the current beta token and signature implementation. A distinct derived
    # key and cookie name prevent a Meal AI cookie from being replayed as Shadow.
    from app.routers import meal_ai_v8 as beta
    _same_origin(request)
    beta._access(request, private=False)
    token = beta._required_beta_token()
    try:
        owner = uuid.UUID(os.getenv('SHADOW_BETA_OWNER_USER_ID', ''))
    except (ValueError, AttributeError):
        raise HTTPException(503, 'Shadow beta nemá nakonfigurovaného vlastníka.') from None
    if owner.int == 0:
        raise HTTPException(503, 'Shadow beta nemá nakonfigurovaného vlastníka.')
    key = hmac.new(token.encode('ascii'), b'Shadow-beta-cookie-v1\0' + owner.bytes, hashlib.sha256).hexdigest()
    return beta, token, owner, key


def shadow_identity(request: Request, response: Response) -> uuid.UUID | None:
    response.headers['Cache-Control'] = 'no-store'
    if not _on_render():
        _local_only(request)
        return None
    beta, token, owner, key = _config(request)
    auth = request.headers.get('authorization', '')
    authorized = (beta._valid_bearer(request, token) if auth else
                  beta._valid_session_cookie(request.cookies.get(COOKIE), key))
    if not authorized:
        raise HTTPException(401, 'Nejprve se přihlas do soukromého Shadowu.',
                            headers={'WWW-Authenticate': 'Bearer', 'Cache-Control': 'no-store'})
    return owner


def shadow_login(request: Request, response: Response, remember: bool = False):
    response.headers['Cache-Control'] = 'no-store'
    if not _on_render():
        _local_only(request)
        return {'authenticated': True, 'remembered': False}
    beta, token, owner, key = _config(request)
    if not beta._valid_bearer(request, token):
        raise HTTPException(401, 'Nesprávný beta přístupový kód.',
                            headers={'WWW-Authenticate': 'Bearer', 'Cache-Control': 'no-store'})
    response.set_cookie(COOKIE, beta._session_cookie_value(key),
                        max_age=beta.SESSION_SECONDS if remember else None,
                        path=COOKIE_PATH, secure=True, httponly=True, samesite='strict')
    return {'authenticated': True, 'remembered': remember}


def shadow_logout(request: Request, response: Response):
    _same_origin(request)
    if not _on_render():
        _local_only(request)
    response.headers['Cache-Control'] = 'no-store'
    response.delete_cookie(COOKIE, path=COOKIE_PATH, secure=True, httponly=True, samesite='strict')
    return {'authenticated': False}


def check_owner_id(requested: uuid.UUID, owner: uuid.UUID | None) -> None:
    if owner is not None and requested != owner:
        raise HTTPException(404, 'Situace nebo uživatel nebyli nalezeni.')


def check_session_owner(db: Session, session_id: uuid.UUID, owner: uuid.UUID | None) -> None:
    if owner is None:  # loopback/test client only
        return
    # Read only the owner column: do not populate the ORM identity map with
    # a possibly stale session before the service acquires its row lock.
    actual_owner = db.scalar(select(DecisionSession.user_id).where(DecisionSession.id == session_id))
    if actual_owner != owner:
        raise HTTPException(404, 'Situace nebo uživatel nebyli nalezeni.')
