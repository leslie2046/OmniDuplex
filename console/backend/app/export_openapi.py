"""Export the HTTP contract without a running server or deployment configuration.

SQLAlchemy's engine is lazy. Do not start the FastAPI lifespan or make DB/OIDC
requests here. model_construct intentionally bypasses BaseSettings env sources.
"""
import json

from pydantic import SecretStr

from .config import Settings
from .main import create_app


def schema():
    settings = Settings.model_construct(
        database_url=SecretStr("postgresql+psycopg://schema:schema@127.0.0.1:1/schema"),
        origin="https://console.invalid",
        oidc_issuer="https://issuer.invalid/",
        oidc_client_id="schema-export",
        oidc_client_secret=SecretStr("schema-export"),
    )
    return create_app(settings).openapi()


if __name__ == "__main__":
    print(json.dumps(schema(), sort_keys=True, ensure_ascii=True, allow_nan=False))
