from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.core.dependencies import AppContainer

router = APIRouter(tags=["santé"])


@router.get("/health")
async def liveness() -> dict[str, str]:
    """Le processus répond (sonde de vivacité : ne dépend de rien d'externe)."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness(container: AppContainer) -> JSONResponse:
    """Prêt à servir (sonde de disponibilité) : la base répond."""
    ok = await container.check_database()
    return JSONResponse({"status": "ok" if ok else "unavailable"}, status_code=200 if ok else 503)
