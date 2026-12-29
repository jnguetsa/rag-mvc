"""Construit l'application FastAPI à partir des contrôleurs. Ne sait PAS d'où vient le
Container : `lifespan` le place dans `app.state.container` (vrai ou faux en test)."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.controllers import (
    conversation_controller,
    document_controller,
    health_controller,
    job_controller,
    question_controller,
)
from app.controllers.error_handlers import install_error_handlers

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


def create_app(lifespan: Lifespan, *, cors_origins: list[str] | None = None) -> FastAPI:
    app = FastAPI(title="RAG API", version="2.0.0", lifespan=lifespan)
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Last-Event-ID", "Range", "If-Range"],
            expose_headers=[
                "Location",
                "Content-Range",
                "Accept-Ranges",
                "Content-Disposition",
                "Retry-After",
            ],
        )
    install_error_handlers(app)
    for controller in (
        health_controller,
        document_controller,
        job_controller,
        question_controller,
        conversation_controller,
    ):
        app.include_router(controller.router)
    app.include_router(document_controller.public)
    return app
