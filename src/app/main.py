"""Point d'entrée : `uvicorn app.main:app`."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.app_factory import create_app
from app.core.config import Settings
from app.core.container import build_container

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

settings = Settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    container = await build_container(settings)
    if settings.run_worker_in_api:
        container.start_worker()
    app.state.container = container
    try:
        yield
    finally:
        await container.close()


app = create_app(lifespan, cors_origins=settings.cors_origins)
