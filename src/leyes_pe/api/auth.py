"""Acceso con Google, sesión propia y su cookie."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlencode

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from leyes_pe.config import Config
from leyes_pe.db.models import User, WebSession

record = logging.getLogger(__name__)

AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
URL_TOKEN = "https://oauth2.googleapis.com/token"

SCOPE = "openid email profile"

GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})

STATE_WINDOW_SEC = 600

COOKIE_NAME = "leyes_pe_sesion"

TOKEN_BYTES = 32

SECONDS_PER_DAY = 24 * 3600

EXCHANGE_TIMEOUT_SEC = 10.0

MAXIMUM_SUB_LENGTH: int = User.__table__.c.google_sub.type.length

# Google solo emite dígitos, así que este prefijo nunca choca con una cuenta suya.
LOCAL_SUB_PREFIX = "local:"

GENERIC_REASON = "No se pudo completar la entrada con Google."

NOTICE_WITHOUT_SECRET = (
    "SESSION_SECRET no está puesto: se genera uno para este proceso. "
    "Las sesiones OAuth en vuelo no sobreviven un reinicio."
)

_PROCESS_SECRET: str | None = None


def _now() -> datetime:
    return datetime.now(UTC)


class InputError(Exception):
    public = GENERIC_REASON


class SubTooLong(InputError):
    pass


def check_that_the_sub_fits(sub: str) -> None:
    if len(sub) > MAXIMUM_SUB_LENGTH:
        raise SubTooLong(
            f"la identidad mide {len(sub)} caracteres y `usuario.google_sub` admite "
            f"{MAXIMUM_SUB_LENGTH}. Ensanchar la columna es una migración de una línea "
            "(ver `models.py::User`)."
        )


def no_credentials_reason(config: Config) -> str | None:
    missing = [
        name
        for name, value in (
            ("GOOGLE_CLIENT_ID", config.google_client_id),
            ("GOOGLE_CLIENT_SECRET", config.google_client_secret),
        )
        if not value.strip()
    ]
    if not missing:
        return None
    return (
        f"El acceso con Google todavía no está configurado: falta {' y '.join(missing)} "
        "en el archivo .env. El paso a paso de la consola de Google está en "
        "docs/GOOGLE-LOGIN.md."
    )


def signing_secret(config: Config) -> str:
    global _PROCESS_SECRET
    if config.session_secret:
        return config.session_secret
    if _PROCESS_SECRET is None:
        _PROCESS_SECRET = secrets.token_urlsafe(TOKEN_BYTES)
        record.warning(NOTICE_WITHOUT_SECRET)
    return _PROCESS_SECRET


def _sign(secret: str, body: str) -> str:
    return hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()


def create_state(config: Config) -> str:
    mark = str(int(_now().timestamp()))
    nonce = secrets.token_urlsafe(16)
    return f"{mark}.{nonce}.{_sign(signing_secret(config), f'{mark}.{nonce}')}"


def validate_state(config: Config, state: str) -> bool:
    parts = state.split(".")
    if len(parts) != 3:
        return False
    mark, nonce, signature = parts
    try:
        issued = int(mark)
    except ValueError:
        return False
    if not hmac.compare_digest(signature, _sign(signing_secret(config), f"{mark}.{nonce}")):
        return False
    age = int(_now().timestamp()) - issued
    return 0 <= age <= STATE_WINDOW_SEC


def sign_in_url(config: Config, state: str) -> str:
    return f"{AUTHORIZATION_URL}?" + urlencode(
        {
            "client_id": config.google_client_id,
            "redirect_uri": config.google_redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "prompt": "select_account",
        }
    )


class HttpResponse(Protocol):
    status_code: int

    def json(self) -> Any: ...


class HttpClient(Protocol):
    def post(self, url: str, *, data: dict, timeout: float) -> HttpResponse: ...


@dataclass(frozen=True)
class IdTokenClaims:
    sub: str
    email: str
    name: str
    photo_url: str | None


def _text(payload: dict, key: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) else ""


def _id_token_payload(id_token: str) -> dict:
    parts = id_token.split(".")
    if len(parts) != 3:
        raise InputError(f"el `id_token` no tiene tres trozos, tiene {len(parts)}")
    raw = parts[1]
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except ValueError as error:
        raise InputError(f"el payload del `id_token` no se puede leer: {error}") from error
    if not isinstance(payload, dict):
        raise InputError(f"el payload del `id_token` no es un objeto: {type(payload).__name__}")
    return payload


def _validated_claims(config: Config, payload: dict) -> IdTokenClaims:
    iss = payload.get("iss")
    if iss not in GOOGLE_ISSUERS:
        raise InputError(f"`iss` no es de Google: {iss!r}")

    aud = payload.get("aud")
    # Un token emitido para otra aplicación no sirve aquí.
    if aud != config.google_client_id:
        raise InputError(f"`aud` es {aud!r} y este cliente es {config.google_client_id!r}")

    try:
        expires = int(payload["exp"])
    except (KeyError, TypeError, ValueError) as error:
        raise InputError(f"`exp` ilegible: {payload.get('exp')!r}") from error
    if expires <= _now().timestamp():
        raise InputError(f"el `id_token` caducó en {expires}")

    sub = _text(payload, "sub")
    if not sub:
        raise InputError("el `id_token` no trae `sub`, que es LA identidad (OIDC Core §2)")
    check_that_the_sub_fits(sub)

    email = _text(payload, "email")
    if not email:
        raise InputError("el `id_token` no trae `email` y la columna es NOT NULL")

    name = _text(payload, "name") or email.split("@", 1)[0].strip()
    if not name:
        raise InputError(f"ni `name` ni parte local del correo: {email!r}")

    return IdTokenClaims(
        sub=sub, email=email, name=name, photo_url=_text(payload, "picture") or None
    )


def exchange_code(config: Config, code: str, http: HttpClient) -> IdTokenClaims:
    answer = http.post(
        URL_TOKEN,
        data={
            "code": code,
            "client_id": config.google_client_id,
            "client_secret": config.google_client_secret,
            "redirect_uri": config.google_redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=EXCHANGE_TIMEOUT_SEC,
    )

    try:
        body = answer.json()
    except ValueError as error:
        raise InputError(
            f"el endpoint de tokens contestó {answer.status_code} y no era JSON"
        ) from error

    if answer.status_code != 200:
        detail = body if isinstance(body, dict) else {}
        raise InputError(
            f"el endpoint de tokens contestó {answer.status_code}: "
            f"{detail.get('error')!r} ({detail.get('error_description')!r})"
        )
    if not isinstance(body, dict):
        raise InputError(f"la respuesta del canje no es un objeto: {type(body).__name__}")

    id_token = body.get("id_token")
    if not isinstance(id_token, str) or not id_token:
        raise InputError("la respuesta del canje no trae `id_token`")

    return _validated_claims(config, _id_token_payload(id_token))


def sign_in_or_register(session: Session, claims: IdTokenClaims) -> User:
    user = session.scalars(select(User).where(User.google_sub == claims.sub)).first()

    if user is None:
        user = User(
            google_sub=claims.sub,
            email=claims.email,
            name=claims.name,
            photo_url=claims.photo_url,
        )
        session.add(user)
    else:
        user.email = claims.email
        user.name = claims.name
        user.photo_url = claims.photo_url
        user.last_access_at = _now()

    session.flush()
    return user


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def open_session(session: Session, user: User, config: Config) -> str:
    if user.id is None:
        session.flush()

    token = secrets.token_urlsafe(TOKEN_BYTES)
    session.add(
        WebSession(
            token_hash=_fingerprint(token),
            user_id=user.id,
            expires_at=_now() + timedelta(days=config.session_days),
        )
    )
    session.flush()
    return token


def validate_session(session: Session, token: str, config: Config) -> User | None:
    if not token:
        return None

    row = session.scalars(
        select(WebSession).where(WebSession.token_hash == _fingerprint(token))
    ).first()
    if row is None or row.revoked_at is not None:
        return None

    now = _now()
    if row.expires_at <= now:
        return None

    row.expires_at = now + timedelta(days=config.session_days)
    session.flush()
    return session.get(User, row.user_id)


def revoke_session(session: Session, token: str) -> bool:
    result = session.execute(
        update(WebSession)
        .where(WebSession.token_hash == _fingerprint(token), WebSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    return result.rowcount > 0


def cookie_attributes(config: Config) -> dict[str, Any]:
    return {
        "key": COOKIE_NAME,
        "max_age": config.session_days * SECONDS_PER_DAY,
        "path": "/",
        "httponly": True,
        "samesite": "lax",
        "secure": config.secure_cookie,
    }


def deletion_attributes(config: Config) -> dict[str, Any]:
    attributes = cookie_attributes(config)
    del attributes["max_age"]
    return attributes
