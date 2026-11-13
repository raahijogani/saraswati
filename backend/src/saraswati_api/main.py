import json
import os
from typing import Sequence

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

DEFAULT_ALLOWED_ORIGINS: list[str] = ["http://localhost:5173"]


def parse_allowed_origins(env_val: str | None) -> list[str]:
    """Parse and validate CORS allowed origins from JSON string or return defaults.

    Wildcard origins ('*') are rejected to ensure credentials safety.
    """
    if env_val is None or env_val.strip() == "":
        return list(DEFAULT_ALLOWED_ORIGINS)

    try:
        parsed = json.loads(env_val)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON format for SARASWATI_ALLOWED_ORIGINS: {exc.msg}"
        ) from exc

    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise ValueError(
            "SARASWATI_ALLOWED_ORIGINS must be a JSON array of origin strings"
        )

    if "*" in parsed:
        raise ValueError(
            "Wildcard origin '*' is not allowed when credentials support is enabled"
        )

    return parsed


def create_app(allowed_origins: Sequence[str] | None = None) -> FastAPI:
    """Application factory initializing FastAPI with configured CORS and routes."""
    if allowed_origins is None:
        origins = parse_allowed_origins(os.getenv("SARASWATI_ALLOWED_ORIGINS"))
    else:
        origins = list(allowed_origins)
        if "*" in origins:
            raise ValueError(
                "Wildcard origin '*' is not allowed when credentials support is enabled"
            )

    application = FastAPI(
        title="Saraswati API",
        version="0.1.0",
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
