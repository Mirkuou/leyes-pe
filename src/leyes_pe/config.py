"""Configuración, leída de `.env`."""

from decimal import Decimal
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# `repr=False` evita que una clave acabe en el log.
SECRET = Field(default="", repr=False)


class Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str
    test_database_url: str = ""

    ingestion_rate_limit_sec: float = 2.0
    ingestion_user_agent: str = "chat-legal-pe/0.1"
    ingestion_cache_dir: Path = Path("data/cache")

    # Cambiar el modelo obliga a volver a embeber todo.
    embeddings_model: str = "BAAI/bge-m3"
    # Fijado a un commit: dos revisiones dan vectores que no se pueden comparar.
    embeddings_revision: str = "5617a9f61b028005a4858fdac845db406aefb181"
    embeddings_max_tokens: int = 1024
    # Medido en CPU: un lote de 4 es más rápido que uno de 16.
    embeddings_batch: int = 4
    embeddings_round: int = 256
    embeddings_threads: int = 12

    llm_provider: str = "openai"
    llm_model: str = ""
    llm_fast_model: str = ""
    openai_api_key: str = SECRET
    anthropic_api_key: str = SECRET
    # Los modelos que razonan gastan de este límite: súbelo si usas uno.
    llm_judge_max_tokens: int = 16
    llm_writer_max_tokens: int = 1500
    llm_writer_effort: str = ""
    llm_judge_effort: str = ""
    llm_max_article_characters: int = 6000
    llm_timeout_sec: float = 60.0
    llm_sdk_retries: int = 2

    google_client_id: str = ""
    google_client_secret: str = SECRET
    # Debe ser idéntica a la registrada en Google.
    google_redirect_uri: str = "http://127.0.0.1:8000/auth/callback"
    session_days: int = 14
    session_secret: str = SECRET
    # Actívala con HTTPS. En http://127.0.0.1 el navegador no la enviaría.
    secure_cookie: bool = False

    # Dólares por millón de tokens.
    price_writer_input_usd_million: Decimal = Field(
        default=Decimal("0.20"), gt=0, multiple_of=Decimal("0.000001")
    )
    price_writer_output_usd_million: Decimal = Field(
        default=Decimal("1.20"), gt=0, multiple_of=Decimal("0.000001")
    )
    price_judge_input_usd_million: Decimal = Field(
        default=Decimal("0.40"), gt=0, multiple_of=Decimal("0.000001")
    )
    price_judge_output_usd_million: Decimal = Field(
        default=Decimal("1.60"), gt=0, multiple_of=Decimal("0.000001")
    )
    margin_over_llm: Decimal = Field(default=Decimal("3.5"), gt=0, multiple_of=Decimal("0.001"))
