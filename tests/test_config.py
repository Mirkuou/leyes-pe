from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from leyes_pe.config import Config

MONEY = (
    ("PRICE_WRITER_INPUT_USD_MILLION", "price_writer_input_usd_million"),
    ("PRICE_WRITER_OUTPUT_USD_MILLION", "price_writer_output_usd_million"),
    ("PRICE_JUDGE_INPUT_USD_MILLION", "price_judge_input_usd_million"),
    ("PRICE_JUDGE_OUTPUT_USD_MILLION", "price_judge_output_usd_million"),
    ("MARGIN_OVER_LLM", "margin_over_llm"),
)


def _without_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/db")
    for variable, _ in MONEY:
        monkeypatch.delenv(variable, raising=False)


def test_config_reads_environment_variables(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/db")
    monkeypatch.setenv("INGESTION_RATE_LIMIT_SEC", "0.5")

    config = Config()

    assert config.database_url == "postgresql+psycopg://u:p@localhost/db"
    assert config.ingestion_rate_limit_sec == 0.5


def test_config_applies_default_values(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/db")
    monkeypatch.delenv("INGESTION_RATE_LIMIT_SEC", raising=False)
    monkeypatch.delenv("INGESTION_CACHE_DIR", raising=False)

    config = Config()

    assert config.ingestion_rate_limit_sec == 2.0
    assert config.ingestion_cache_dir == Path("data/cache")


def test_without_google_credentials_the_config_does_not_blow_up(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/db")
    for variable in (
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "SESSION_SECRET",
        "SESSION_DAYS",
        "SECURE_COOKIE",
        "GOOGLE_REDIRECT_URI",
    ):
        monkeypatch.delenv(variable, raising=False)

    config = Config()

    assert config.google_client_id == ""
    assert config.google_client_secret == ""
    assert config.session_secret == ""
    assert config.session_days == 14
    assert config.secure_cookie is False
    assert config.google_redirect_uri == "http://127.0.0.1:8000/auth/callback"


def test_the_config_repr_publishes_no_secret(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config = Config(
        database_url="postgresql+psycopg://u:p@localhost/db",
        openai_api_key="sk-CLAVE-DE-OPENAI",
        anthropic_api_key="sk-ant-CLAVE-DE-ANTHROPIC",
        google_client_id="123-publico.apps.googleusercontent.com",
        google_client_secret="GOCSPX-SECRETO-DE-GOOGLE",
        session_secret="FIRMA-DE-LAS-SESIONES",
    )

    text = repr(config)

    for secret in (
        "sk-CLAVE-DE-OPENAI",
        "sk-ant-CLAVE-DE-ANTHROPIC",
        "GOCSPX-SECRETO-DE-GOOGLE",
        "FIRMA-DE-LAS-SESIONES",
    ):
        assert secret not in text
    assert "123-publico.apps.googleusercontent.com" in text


def test_the_secrets_still_reach_those_who_ask_for_them(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    config = Config(
        database_url="postgresql+psycopg://u:p@localhost/db",
        google_client_secret="GOCSPX-SECRETO-DE-GOOGLE",
    )

    assert config.google_client_secret == "GOCSPX-SECRETO-DE-GOOGLE"


def test_the_startup_prices_are_those_measured_on_2026_08_19(monkeypatch, tmp_path):
    _without_environment(monkeypatch, tmp_path)

    config = Config()

    assert config.price_writer_input_usd_million == Decimal("0.20")
    assert config.price_writer_output_usd_million == Decimal("1.20")
    assert config.price_judge_input_usd_million == Decimal("0.40")
    assert config.price_judge_output_usd_million == Decimal("1.60")
    assert config.margin_over_llm == Decimal("3.5")


@pytest.mark.parametrize(("variable", "field_name"), MONEY)
def test_the_money_arrives_from_the_environment_as_an_exact_decimal(
    monkeypatch, tmp_path, variable, field_name
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/db")
    monkeypatch.setenv(variable, "2.01")

    value = getattr(Config(), field_name)

    assert value == Decimal("2.01")
    assert int(value * 1_000_000) == 2_010_000
    assert int(float("2.01") * 1e6) == 2_009_999


@pytest.mark.parametrize(("variable", "field_name"), MONEY)
@pytest.mark.parametrize("value", ["0", "-0.20", "gratis"])
def test_a_price_that_is_not_a_price_is_rejected_at_startup(
    monkeypatch, tmp_path, variable, field_name, value
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/db")
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValidationError) as error:
        Config()

    assert field_name in str(error.value)


@pytest.mark.parametrize(("variable", "field_name"), MONEY)
def test_a_price_with_more_resolution_than_can_be_sealed_does_not_get_in(
    monkeypatch, tmp_path, variable, field_name
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/db")
    monkeypatch.setenv(variable, "0.0000001")

    with pytest.raises(ValidationError) as error:
        Config()

    assert field_name in str(error.value)


def test_the_margin_is_sealed_in_thousandths_and_the_prices_in_micros(monkeypatch, tmp_path):
    _without_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("PRICE_WRITER_INPUT_USD_MILLION", "0.123456")
    monkeypatch.setenv("MARGIN_OVER_LLM", "3.501")

    config = Config()

    assert config.price_writer_input_usd_million == Decimal("0.123456")
    assert config.margin_over_llm == Decimal("3.501")

    monkeypatch.setenv("MARGIN_OVER_LLM", "3.5001")
    with pytest.raises(ValidationError) as error:
        Config()
    assert "margin_over_llm" in str(error.value)
