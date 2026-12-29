from uuid import UUID

from fastapi import APIRouter

from app.core.dependencies import AppContainer, CurrentUser
from app.views.schemas import JobView

router = APIRouter(prefix="/api/v1", tags=["documents"])


@router.get("/jobs/{job_id}", response_model=JobView)
async def show(job_id: UUID, container: AppContainer, user: CurrentUser) -> JobView:
    return JobView.render(await container.jobs.get(user, job_id))
