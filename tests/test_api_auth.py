from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select, text
from typer.testing import CliRunner

from leyes_pe.api.auth import (
    AUTHORIZATION_URL,
    COOKIE_NAME,
    GOOGLE_ISSUERS,
    LOCAL_SUB_PREFIX,
    MAXIMUM_SUB_LENGTH,
    STATE_WINDOW_SEC,
    URL_TOKEN,
    IdTokenClaims,
    InputError,
    SubTooLong,
    cookie_attributes,
    create_state,
    deletion_attributes,
    exchange_code,
    no_credentials_reason,
    open_session,
    revoke_session,
    sign_in_or_register,
    sign_in_url,
    signing_secret,
    validate_session,
    validate_state,
)
from leyes_pe.cli import app as cli
from leyes_pe.config import Config
from leyes_pe.db.models import User, WebSession
from tests.doubles import FakeGoogle, fake_id_token

runner = CliRunner()

CLIENT_ID = "1234567890-abcdefghijklmnop.apps.googleusercontent.com"

SUB = "110169484474386276334"

MOMENT = datetime(2026, 8, 18, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = MOMENT

    def advance(self, **how_much) -> None:
        self.now += timedelta(**how_much)


@pytest.fixture
def clock(monkeypatch) -> Clock:
    dial = Clock()
    monkeypatch.setattr("leyes_pe.api.auth._now", lambda: dial.now)
    return dial


def _config(**extra) -> Config:
    values = {
        "database_url": "postgresql+psycopg://nadie:nada@localhost/ninguna",
        "google_client_id": CLIENT_ID,
        "google_client_secret": "GOOGLE-SECRETO-DE-PRUEBA",
        "google_redirect_uri": "http://127.0.0.1:8000/auth/callback",
        "session_secret": "FIRMA-DE-PRUEBA",
        "session_days": 14,
        "secure_cookie": False,
    }
    values.update(extra)
    return Config(**values)


def _claims(clock: Clock, **extra) -> dict:
    now = int(clock.now.timestamp())
    base = {
        "iss": "https://accounts.google.com",
        "azp": CLIENT_ID,
        "aud": CLIENT_ID,
        "sub": SUB,
        "email": "ada@example.com",
        "email_verified": True,
        "at_hash": "HK6E_P6Dh8Y93mRNtsDB1Q",
        "name": "Ada Lovelace",
        "picture": "https://lh3.googleusercontent.com/a/falsa",
        "given_name": "Ada",
        "family_name": "Lovelace",
        "iat": now,
        "exp": now + 3600,
    }
    base.update(extra)
    return {key: value for key, value in base.items() if value is not None}


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _user(session, **extra) -> User:
    field_names = {"google_sub": SUB, "email": "ada@example.com", "name": "Ada Lovelace"}
    field_names.update(extra)
    user = User(**field_names)
    session.add(user)
    session.flush()
    return user


def test_the_state_goes_and_comes_back(clock):
    config = _config()

    assert validate_state(config, create_state(config)) is True


def test_two_consecutive_states_are_not_the_same(clock):
    config = _config()

    assert create_state(config) != create_state(config)


def test_a_state_with_the_signature_changed_is_not_valid(clock):
    config = _config()
    mark, nonce, signature = create_state(config).split(".")

    altered = ("0" if signature[0] != "0" else "1") + signature[1:]

    assert validate_state(config, f"{mark}.{nonce}.{altered}") is False


def test_a_state_with_the_nonce_changed_is_not_valid(clock):
    config = _config()
    mark, nonce, signature = create_state(config).split(".")

    assert validate_state(config, f"{mark}.{nonce}X.{signature}") is False


def test_a_state_with_the_timestamp_moved_forward_is_not_valid(clock):
    config = _config()
    _, nonce, signature = create_state(config).split(".")
    future = int(clock.now.timestamp()) + 10_000

    assert validate_state(config, f"{future}.{nonce}.{signature}") is False


def test_a_state_signed_with_another_secret_is_not_valid(clock):
    foreign_one = create_state(_config(session_secret="OTRA-FIRMA"))

    assert validate_state(_config(), foreign_one) is False


def test_the_state_expires_after_ten_minutes(clock):
    config = _config()
    state = create_state(config)

    clock.advance(seconds=STATE_WINDOW_SEC)
    assert validate_state(config, state) is True

    clock.advance(seconds=1)
    assert validate_state(config, state) is False


def test_a_state_from_the_future_is_not_valid(clock):
    config = _config()
    state = create_state(config)

    clock.advance(seconds=-1)

    assert validate_state(config, state) is False


@pytest.mark.parametrize(
    "garbage",
    ["", "sinpuntos", "a.b", "no-es-un-numero.nonce.firma", "1.2.3.4", "  .  .  "],
)
def test_an_unreadable_state_is_not_valid_and_does_not_blow_up(clock, garbage):
    assert validate_state(_config(), garbage) is False


def test_the_generated_secret_is_the_same_across_the_process(monkeypatch, caplog):
    monkeypatch.setattr("leyes_pe.api.auth._PROCESS_SECRET", None)
    config = _config(session_secret="")

    with caplog.at_level(logging.WARNING, logger="leyes_pe.api.auth"):
        first = signing_secret(config)
        second = signing_secret(config)

    assert first == second
    assert first != ""
    notices = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(notices) == 1, "el aviso es de arranque, no de cada firma"
    assert "no sobreviven un reinicio" in notices[0].getMessage()
    assert first not in caplog.text


def test_the_configured_secret_wins_and_nothing_is_generated(monkeypatch, caplog):
    monkeypatch.setattr("leyes_pe.api.auth._PROCESS_SECRET", None)

    with caplog.at_level(logging.WARNING, logger="leyes_pe.api.auth"):
        assert signing_secret(_config()) == "FIRMA-DE-PRUEBA"

    assert caplog.records == []


def test_the_sign_in_url_carries_what_google_asks_for(clock):
    config = _config()
    state = create_state(config)

    parts = urlparse(sign_in_url(config, state))
    parameter_values = parse_qs(parts.query)

    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == AUTHORIZATION_URL
    assert parameter_values["client_id"] == [CLIENT_ID]
    assert parameter_values["redirect_uri"] == ["http://127.0.0.1:8000/auth/callback"]
    assert parameter_values["response_type"] == ["code"]
    assert parameter_values["scope"] == ["openid email profile"]
    assert parameter_values["state"] == [state]
    assert parameter_values["prompt"] == ["select_account"]


def test_the_sign_in_url_does_not_carry_the_secret(clock):
    url = sign_in_url(_config(), create_state(_config()))

    assert "GOOGLE-SECRETO-DE-PRUEBA" not in url
    assert "client_secret" not in url


def test_without_credentials_the_reason_names_both_variables_and_the_document():
    reason = no_credentials_reason(_config(google_client_id="", google_client_secret=""))

    assert reason is not None
    assert "GOOGLE_CLIENT_ID" in reason
    assert "GOOGLE_CLIENT_SECRET" in reason
    assert "docs/GOOGLE-LOGIN.md" in reason


def test_the_reason_names_only_what_is_really_missing():
    reason = no_credentials_reason(_config(google_client_secret="   "))

    assert reason is not None
    assert "GOOGLE_CLIENT_SECRET" in reason
    assert "GOOGLE_CLIENT_ID" not in reason


def test_with_both_credentials_there_is_no_reason():
    assert no_credentials_reason(_config()) is None


def test_the_reason_never_carries_a_value():
    reason = no_credentials_reason(_config(google_client_secret=""))

    assert reason is not None
    assert CLIENT_ID not in reason


def test_the_reason_has_no_markdown_because_it_is_shown_verbatim():
    reason = no_credentials_reason(_config(google_client_id=""))

    assert reason is not None
    assert "`" not in reason
    assert "en el archivo .env" in reason


def test_the_exchange_sends_what_the_token_endpoint_asks_for(clock):
    config = _config()
    google = FakeGoogle(claims=_claims(clock))

    exchange_code(config, "4/0AeanS0-CODIGO", google)

    assert len(google.calls) == 1
    call_made = google.calls[0]
    assert call_made["url"] == URL_TOKEN
    assert call_made["data"] == {
        "code": "4/0AeanS0-CODIGO",
        "client_id": CLIENT_ID,
        "client_secret": "GOOGLE-SECRETO-DE-PRUEBA",
        "redirect_uri": "http://127.0.0.1:8000/auth/callback",
        "grant_type": "authorization_code",
    }


def test_the_exchange_cannot_hang_forever(clock):
    google = FakeGoogle(claims=_claims(clock))

    exchange_code(_config(), "CODIGO", google)

    deadline = google.calls[0]["timeout"]
    assert deadline is not None and 0 < deadline <= 30


def test_the_exchange_returns_the_four_stored_claims(clock):
    google = FakeGoogle(claims=_claims(clock))

    claims = exchange_code(_config(), "CODIGO", google)

    assert claims == IdTokenClaims(
        sub=SUB,
        email="ada@example.com",
        name="Ada Lovelace",
        photo_url="https://lh3.googleusercontent.com/a/falsa",
    )


@pytest.mark.parametrize("issuer", sorted(GOOGLE_ISSUERS))
def test_both_google_issuers_are_valid(clock, issuer):
    google = FakeGoogle(claims=_claims(clock, iss=issuer))

    assert exchange_code(_config(), "CODIGO", google).sub == SUB


def test_a_foreign_issuer_is_rejected(clock):
    google = FakeGoogle(claims=_claims(clock, iss="https://accounts.evil.example"))

    with pytest.raises(InputError):
        exchange_code(_config(), "CODIGO", google)


def test_an_aud_from_another_application_is_rejected(clock):
    google = FakeGoogle(claims=_claims(clock, aud="999-otra.apps.googleusercontent.com"))

    with pytest.raises(InputError):
        exchange_code(_config(), "CODIGO", google)


def test_an_expired_id_token_is_rejected(clock):
    google = FakeGoogle(claims=_claims(clock))
    clock.advance(hours=2)

    with pytest.raises(InputError):
        exchange_code(_config(), "CODIGO", google)


def test_without_name_the_name_is_the_local_part_of_the_mail(clock):
    google = FakeGoogle(claims=_claims(clock, name=None))

    assert exchange_code(_config(), "CODIGO", google).name == "ada"


def test_a_blank_name_counts_as_absent(clock):
    google = FakeGoogle(claims=_claims(clock, name="   "))

    assert exchange_code(_config(), "CODIGO", google).name == "ada"


def test_without_picture_the_photo_is_none(clock):
    google = FakeGoogle(claims=_claims(clock, picture=None))

    assert exchange_code(_config(), "CODIGO", google).photo_url is None


def test_without_email_there_is_no_sign_up(clock):
    google = FakeGoogle(claims=_claims(clock, email=None))

    with pytest.raises(InputError):
        exchange_code(_config(), "CODIGO", google)


def test_without_sub_there_is_no_sign_up(clock):
    google = FakeGoogle(claims=_claims(clock, sub=None))

    with pytest.raises(InputError):
        exchange_code(_config(), "CODIGO", google)


def test_a_sub_that_does_not_fit_the_column_is_reported_with_its_ceiling(clock):
    long = "9" * (MAXIMUM_SUB_LENGTH + 1)
    google = FakeGoogle(claims=_claims(clock, sub=long))

    with pytest.raises(SubTooLong) as is_down:
        exchange_code(_config(), "CODIGO", google)

    message = str(is_down.value)
    assert str(MAXIMUM_SUB_LENGTH) in message
    assert "google_sub" in message
    assert isinstance(is_down.value, InputError), "tiene que ser un error de entrada como los demás"


def test_a_sub_that_just_fits_gets_in(clock):
    exact_fit = "9" * MAXIMUM_SUB_LENGTH
    google = FakeGoogle(claims=_claims(clock, sub=exact_fit))

    assert exchange_code(_config(), "CODIGO", google).sub == exact_fit


def test_an_error_from_the_token_endpoint_is_not_a_traceback(clock):
    google = FakeGoogle(claims=_claims(clock), status=400)

    with pytest.raises(InputError) as is_down:
        exchange_code(_config(), "CODIGO", google)

    assert "400" in str(is_down.value)
    assert "invalid_grant" in str(is_down.value)


def test_what_the_user_is_told_is_generic(clock):
    google = FakeGoogle(claims=_claims(clock), status=400)

    with pytest.raises(InputError) as is_down:
        exchange_code(_config(), "CODIGO", google)

    assert is_down.value.public != str(is_down.value)
    assert "invalid_grant" not in is_down.value.public


def test_no_exchange_error_carries_the_secret_inside(clock):
    for google in (
        FakeGoogle(claims=_claims(clock), status=500),
        FakeGoogle(claims=_claims(clock), without_id_token=True),
        FakeGoogle(claims=_claims(clock), raw_id_token="no-es-un-jwt"),
        FakeGoogle(claims=_claims(clock, aud="otra")),
    ):
        with pytest.raises(InputError) as is_down:
            exchange_code(_config(), "CODIGO", google)
        assert "GOOGLE-SECRETO-DE-PRUEBA" not in repr(is_down.value)
        assert "GOOGLE-SECRETO-DE-PRUEBA" not in is_down.value.public


def test_a_response_without_id_token_is_rejected(clock):
    google = FakeGoogle(claims=_claims(clock), without_id_token=True)

    with pytest.raises(InputError):
        exchange_code(_config(), "CODIGO", google)


@pytest.mark.parametrize("raw", ["no-es-un-jwt", "a.b", "cab.###.firma", "a.e30.f.g"])
def test_an_unreadable_id_token_is_rejected(clock, raw):
    google = FakeGoogle(claims=_claims(clock), raw_id_token=raw)

    with pytest.raises(InputError):
        exchange_code(_config(), "CODIGO", google)


def test_a_payload_that_is_not_an_object_is_rejected(clock):
    google = FakeGoogle(claims=_claims(clock), raw_id_token=fake_id_token([1, 2, 3]))

    with pytest.raises(InputError):
        exchange_code(_config(), "CODIGO", google)


def _claims_of(clock, **extra) -> IdTokenClaims:
    data = {
        "sub": SUB,
        "email": "ada@example.com",
        "name": "Ada Lovelace",
        "photo_url": "https://lh3.googleusercontent.com/a/falsa",
    }
    data.update(extra)
    return IdTokenClaims(**data)


def test_the_first_login_creates_the_account(session, clock):
    user = sign_in_or_register(session, _claims_of(clock))

    assert user.id is not None
    assert user.google_sub == SUB
    assert user.email == "ada@example.com"
    assert user.name == "Ada Lovelace"
    assert user.photo_url == "https://lh3.googleusercontent.com/a/falsa"


def test_the_first_login_leaves_last_access_null(session, clock):
    assert sign_in_or_register(session, _claims_of(clock)).last_access_at is None


def test_signing_in_again_does_not_create_a_second_account(session, clock):
    first = sign_in_or_register(session, _claims_of(clock))
    second = sign_in_or_register(session, _claims_of(clock))

    assert first.id == second.id
    assert session.scalar(select(func.count()).select_from(User)) == 1


def test_signing_in_again_updates_what_changes(session, clock):
    sign_in_or_register(session, _claims_of(clock))
    clock.advance(days=3)

    user = sign_in_or_register(
        session,
        _claims_of(
            clock,
            email="ada.byron@example.com",
            name="Ada Byron",
            photo_url="https://lh3.googleusercontent.com/a/nueva",
        ),
    )

    assert user.email == "ada.byron@example.com"
    assert user.name == "Ada Byron"
    assert user.photo_url == "https://lh3.googleusercontent.com/a/nueva"
    assert user.last_access_at == clock.now


def test_removing_the_photo_leaves_the_column_null(session, clock):
    sign_in_or_register(session, _claims_of(clock))

    assert sign_in_or_register(session, _claims_of(clock, photo_url=None)).photo_url is None


def test_two_different_subs_are_two_accounts_even_if_they_share_mail(session, clock):
    sign_in_or_register(session, _claims_of(clock))
    sign_in_or_register(session, _claims_of(clock, sub="222"))

    assert session.scalar(select(func.count()).select_from(User)) == 2


def test_signing_up_does_not_commit(session, clock):
    sign_in_or_register(session, _claims_of(clock))

    assert session.in_transaction()
    assert not session.new and not session.dirty, "el flush sí, el commit no"


def test_opening_a_session_returns_the_raw_token_once(session, clock):
    user = _user(session)
    config = _config()

    token = open_session(session, user, config)

    row = session.scalars(select(WebSession)).one()
    assert row.user_id == user.id
    assert row.token_hash == _fingerprint(token)
    assert row.expires_at == clock.now + timedelta(days=14)
    assert row.revoked_at is None


def test_the_raw_token_does_not_reach_the_database(session, clock):
    token = open_session(session, _user(session), _config())

    rows = session.execute(text("SELECT * FROM sesion_web")).mappings().all()
    assert rows != []
    for row in rows:
        for column, value in row.items():
            assert token not in str(value), f"el token crudo está en {column}"


def test_the_token_cannot_be_guessed(session, clock):
    tokens = {open_session(session, _user(session, google_sub=str(i)), _config()) for i in range(5)}

    assert len(tokens) == 5
    assert all(len(token) >= 32 for token in tokens)


def test_two_sessions_of_the_same_account_coexist(session, clock):
    user = _user(session)
    config = _config()

    first = open_session(session, user, config)
    second = open_session(session, user, config)

    assert first != second
    assert validate_session(session, first, config) is not None
    assert validate_session(session, second, config) is not None


def test_the_session_lasts_as_configured(session, clock):
    open_session(session, _user(session), _config(session_days=3))

    assert session.scalars(select(WebSession)).one().expires_at == clock.now + timedelta(days=3)


def test_validating_a_live_session_returns_its_owner(session, clock):
    user = _user(session)
    config = _config()
    token = open_session(session, user, config)

    assert validate_session(session, token, config).id == user.id


def test_each_use_pushes_the_expiry_forward(session, clock):
    config = _config()
    token = open_session(session, _user(session), config)
    before = session.scalars(select(WebSession)).one().expires_at

    clock.advance(days=13)
    assert validate_session(session, token, config) is not None

    after = session.scalars(select(WebSession)).one().expires_at
    assert after == clock.now + timedelta(days=14)
    assert after - before == timedelta(days=13)


def test_an_expired_session_is_not_valid(session, clock):
    config = _config()
    token = open_session(session, _user(session), config)

    clock.advance(days=14, seconds=1)

    assert validate_session(session, token, config) is None


def test_an_expired_session_is_not_renewed_by_trying(session, clock):
    config = _config()
    token = open_session(session, _user(session), config)
    expiry = session.scalars(select(WebSession)).one().expires_at

    clock.advance(days=20)
    validate_session(session, token, config)

    assert session.scalars(select(WebSession)).one().expires_at == expiry


def test_a_revoked_session_is_not_valid(session, clock):
    config = _config()
    token = open_session(session, _user(session), config)

    assert revoke_session(session, token) is True
    assert validate_session(session, token, config) is None


def test_revoking_dates_it_and_does_not_delete(session, clock):
    token = open_session(session, _user(session), _config())

    revoke_session(session, token)

    row = session.scalars(select(WebSession)).one()
    assert row.revoked_at == clock.now


def test_revoking_twice_does_not_move_the_date(session, clock):
    token = open_session(session, _user(session), _config())
    revoke_session(session, token)
    closed = session.scalars(select(WebSession)).one().revoked_at

    clock.advance(days=1)

    assert revoke_session(session, token) is False
    assert session.scalars(select(WebSession)).one().revoked_at == closed


def test_revoking_something_nonexistent_says_no(session, clock):
    assert revoke_session(session, "un-token-que-nadie-emitio") is False


@pytest.mark.parametrize("attempt", ["", "otro-token", "  ", "'; DROP TABLE sesion_web; --"])
def test_a_wrong_token_returns_none(session, clock, attempt):
    config = _config()
    open_session(session, _user(session), config)

    assert validate_session(session, attempt, config) is None


def test_all_the_ways_of_failing_answer_the_same(session, clock):
    config = _config()
    user = _user(session)
    expired = open_session(session, user, config)
    revoked = open_session(session, user, config)
    revoke_session(session, revoked)
    clock.advance(days=15)

    answers = {
        "inexistente": validate_session(session, "no-emitido", config),
        "vacio": validate_session(session, "", config),
        "caducada": validate_session(session, expired, config),
        "revocada": validate_session(session, revoked, config),
    }

    assert answers == dict.fromkeys(answers, None)


def test_the_session_dies_with_its_account(session, clock):
    user = _user(session)
    config = _config()
    token = open_session(session, user, config)

    session.delete(user)
    session.flush()

    assert session.scalar(select(func.count()).select_from(WebSession)) == 0
    assert validate_session(session, token, config) is None


def test_the_cookie_has_its_defenses_on():
    attributes = cookie_attributes(_config())

    assert attributes["key"] == COOKIE_NAME
    assert attributes["httponly"] is True
    assert attributes["samesite"] == "lax"
    assert attributes["path"] == "/"
    assert attributes["max_age"] == 14 * 24 * 3600
    assert attributes["secure"] is False


def test_secure_only_with_tls():
    assert cookie_attributes(_config(secure_cookie=True))["secure"] is True


def test_the_cookie_lasts_as_long_as_the_session():
    assert cookie_attributes(_config(session_days=3))["max_age"] == 3 * 24 * 3600


def test_the_deletion_matches_what_was_set():
    setting = cookie_attributes(_config(secure_cookie=True))
    deleted = deletion_attributes(_config(secure_cookie=True))

    assert set(deleted) == set(setting) - {"max_age"}
    assert all(deleted[key] == setting[key] for key in deleted)


def test_local_session_prints_only_the_cookie(session, clock, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(cli, ["sesion-local", "--email", "ada@example.com"])

    assert result.exit_code == 0
    line = result.stdout.strip()
    assert line.startswith(f"{COOKIE_NAME}=")
    assert "\n" not in line


def test_local_session_opens_a_valid_session(session, clock, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(cli, ["sesion-local", "--email", "ada@example.com"])

    token = result.stdout.strip().split("=", 1)[1]
    user = validate_session(session, token, _config())
    assert user is not None
    assert user.email == "ada@example.com"


def test_local_session_marks_the_identity_as_local(session, clock, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    runner.invoke(cli, ["sesion-local", "--email", "ada@example.com"])

    user = session.scalars(select(User)).one()
    assert user.google_sub == f"{LOCAL_SUB_PREFIX}ada@example.com"


def test_local_session_without_name_uses_the_local_part(session, clock, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    runner.invoke(cli, ["sesion-local", "--email", "ada@example.com"])

    assert session.scalars(select(User)).one().name == "ada"


def test_local_session_respects_the_given_name(session, clock, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    runner.invoke(cli, ["sesion-local", "--email", "ada@example.com", "--nombre", "Ada L."])

    assert session.scalars(select(User)).one().name == "Ada L."


def test_local_session_twice_does_not_duplicate_the_account(session, clock, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    first = runner.invoke(cli, ["sesion-local", "--email", "ada@example.com"])
    second = runner.invoke(cli, ["sesion-local", "--email", "ada@example.com"])

    assert session.scalar(select(func.count()).select_from(User)) == 1
    assert session.scalar(select(func.count()).select_from(WebSession)) == 2
    assert first.stdout != second.stdout


def test_local_session_commits_what_it_writes(session, clock, monkeypatch):
    committed: list[int] = []
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    original = session.commit
    monkeypatch.setattr(session, "commit", lambda: (committed.append(1), original())[1])

    runner.invoke(cli, ["sesion-local", "--email", "ada@example.com"])

    assert committed == [1]


def test_local_session_with_a_mail_that_does_not_fit_says_the_ceiling(session, clock, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    long = "a" * MAXIMUM_SUB_LENGTH + "@example.com"

    result = runner.invoke(cli, ["sesion-local", "--email", long])

    assert result.exit_code == 2
    assert str(MAXIMUM_SUB_LENGTH) in result.stdout
    assert session.scalar(select(func.count()).select_from(User)) == 0
