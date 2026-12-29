"""CONTRÔLEUR Documents : lit la requête HTTP, appelle un service, rend une vue.
Aucune logique métier ici, aucun accès direct à la base."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse

from app.core.dependencies import AppContainer, CurrentUser
from app.core.errors import FileTooLargeError, InvalidInputError
from app.models.principal import Principal
from app.views.schemas import MAX_PAGE_SIZE, DocumentView, JobView, mime_of

router = APIRouter(prefix="/api/v1", tags=["documents"])
public = APIRouter(prefix="/api/v1/public", tags=["documents publics (sans compte)"])

_MULTIPART_OVERHEAD = 64 * 1024


def _check_content_length(request: Request, max_bytes: int) -> None:
    """Refus AVANT que Starlette ne lise et n'écrive tout le corps sur disque.
    Les envois sans Content-Length (chunked) doivent être bornés par le proxy
    (nginx : client_max_body_size)."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes + _MULTIPART_OVERHEAD:
        raise FileTooLargeError(f"Fichier trop volumineux (maximum {max_bytes // 1048576} Mo).")


@router.post("/documents", status_code=status.HTTP_202_ACCEPTED, response_model=JobView)
async def upload(
    request: Request,
    response: Response,
    container: AppContainer,
    user: CurrentUser,
    file: Annotated[UploadFile, File(description="PDF, Word, Markdown, TXT, HTML ou image")],
    space_id: Annotated[
        int, Form(ge=0, description="idEspace SJDOC où déposer ; 0 = corpus commun (super admin)")
    ],
    replace: Annotated[bool, Form()] = False,
) -> JobView:
    """Dépose un fichier dans un espace SJDOC (il faut y avoir le droit de dépôt) :
    contrôles rapides immédiats, indexation par le worker.
    Suivre l'avancement avec GET /api/v1/jobs/{id} (en-tête Location)."""
    _check_content_length(request, container.max_upload_bytes)
    if not file.filename:
        raise InvalidInputError("Nom de fichier manquant.")
    content = await file.read(container.max_upload_bytes + 1)
    job = await container.jobs.submit(
        user, content, file.filename, space_id=space_id, replace=replace
    )
    response.headers["Location"] = f"/api/v1/jobs/{job.id}"
    return JobView.render(job)


@router.get("/documents", response_model=list[DocumentView])
async def index(
    container: AppContainer,
    user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DocumentView]:
    documents = await container.documents.list_visible(user, limit=limit, offset=offset)
    return [DocumentView.render(d) for d in documents]


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def destroy(document_id: UUID, container: AppContainer, user: CurrentUser) -> Response:
    await container.documents.delete(user, document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _send_file(
    container: AppContainer, principal: Principal, document_id: UUID, download: bool
) -> FileResponse:
    document, path = await container.documents.file_for(principal, document_id)
    return FileResponse(
        path,
        media_type=mime_of(document),
        filename=document.source.rsplit("/", 1)[-1],
        # inline : le visualiseur l'affiche ; attachment : « Télécharger sur le téléphone »
        content_disposition_type="attachment" if download else "inline",
        headers={
            "Cache-Control": "private, max-age=0, must-revalidate",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/documents/{document_id}/file", response_class=FileResponse)
async def file(
    document_id: UUID,
    container: AppContainer,
    user: CurrentUser,
    download: Annotated[bool, Query()] = False,
) -> FileResponse:
    """Fichier d'origine. Reprise d'un téléchargement interrompu : en-tête Range."""
    return await _send_file(container, user, document_id, download)


# --- Sans compte : corpus commun uniquement ----------------------------------------------
@public.get("/documents", response_model=list[DocumentView])
async def public_index(
    container: AppContainer,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DocumentView]:
    documents = await container.documents.list_visible(
        Principal.anonymous(), limit=limit, offset=offset
    )
    return [DocumentView.render(d) for d in documents]


@public.get("/documents/{document_id}/file", response_class=FileResponse)
async def public_file(
    request: Request,
    document_id: UUID,
    container: AppContainer,
    download: Annotated[bool, Query()] = False,
) -> FileResponse:
    # Un lecteur PDF demande le fichier par morceaux (Range) : on ne compte que le
    # début d'un téléchargement, pas chaque morceau ni chaque reprise.
    byte_range = request.headers.get("range", "")
    if not byte_range or byte_range.replace(" ", "").startswith("bytes=0-"):
        container.public_downloads.check(request.client.host if request.client else "inconnu")
    return await _send_file(container, Principal.anonymous(), document_id, download)
