from typing import Annotated

from fastapi import APIRouter, Query

from app.core.dependencies import AppContainer, CurrentUser
from app.views.schemas import AnswerView, PassageView, QuestionIn

router = APIRouter(prefix="/api/v1", tags=["questions"])


def _spaces(body: QuestionIn) -> frozenset | None:
    return frozenset(body.space_ids) if body.space_ids is not None else None


@router.post("/search", response_model=list[PassageView])
async def search(body: QuestionIn, container: AppContainer, user: CurrentUser) -> list[PassageView]:
    """Passages pertinents, sans LLM (diagnostic de la recherche)."""
    if body.document_id is not None:
        await container.documents.readable_document(user, body.document_id)
    hits = await container.search.search(
        user, body.question, top_k=body.top_k, space_ids=_spaces(body), document_id=body.document_id
    )
    return [PassageView.render(h) for h in hits]


@router.post("/ask", response_model=AnswerView, response_model_exclude_none=True)
async def ask(
    body: QuestionIn,
    container: AppContainer,
    user: CurrentUser,
    include_passages: Annotated[bool, Query()] = False,
) -> AnswerView:
    """Réponse en une fois, sans mémoire. Pour le chat, utiliser les conversations."""
    if body.document_id is not None:
        await container.documents.readable_document(user, body.document_id)
    answer = await container.answers.ask(
        user,
        body.question,
        top_k=body.top_k,
        space_ids=_spaces(body),
        document_id=body.document_id,
        language=body.language,
    )
    return AnswerView.render(answer, include_passages=include_passages)
