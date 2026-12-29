"""CONTRÔLEUR Conversations : questions/réponses enregistrées et synchronisées.

POST /api/v1/conversations/{cid}/messages
    Accept: text/event-stream -> réponse en flux (SSE), sinon JSON quand elle est finie.
    Événements SSE :
      start  {conversation_id, question_id, reply}       tout de suite
      token  {text}            id: n (numéro du morceau)  au fil de la rédaction
      done   {reply}                                       réponse finale enregistrée
      error  {error, detail, reply}                        échec (renvoyer la question relance)
    Coupure réseau : renvoyer la MÊME requête (même id de question) avec l'en-tête
    Last-Event-ID = dernier numéro reçu ; le flux reprend où il s'était arrêté."""

import json
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response, status
from fastapi.responses import StreamingResponse

from app.core.dependencies import AppContainer, CurrentUser
from app.models.conversation import ChatEvent
from app.views.schemas import (
    ConversationPatch,
    ConversationView,
    MessageIn,
    MessageView,
    SyncView,
)

router = APIRouter(prefix="/api/v1", tags=["conversations"])


def _payload(event: ChatEvent) -> dict:
    reply = MessageView.render(event.message).model_dump(mode="json") if event.message else None
    if event.kind == "start":
        return {"conversation_id": event.detail, "question_id": event.text, "reply": reply}
    if event.kind == "token":
        return {"text": event.text}
    if event.kind == "error":
        return {"error": event.error, "detail": event.detail, "reply": reply}
    return {"reply": reply}


async def _sse(events: AsyncIterator[ChatEvent]) -> AsyncIterator[str]:
    async for event in events:
        if event.kind == "ping":
            yield ": ping\n\n"
            continue
        data = json.dumps(_payload(event), ensure_ascii=False)
        yield f"id: {event.seq}\nevent: {event.kind}\ndata: {data}\n\n"


@router.post("/conversations/{conversation_id}/messages", response_model=MessageView)
async def send(
    conversation_id: UUID,
    body: MessageIn,
    request: Request,
    container: AppContainer,
    user: CurrentUser,
    last_event_id: Annotated[str | None, Header()] = None,
):
    after = int(last_event_id) if last_event_id and last_event_id.isdigit() else 0
    events = await container.conversations.send(
        user,
        conversation_id,
        body.id,
        body.question,
        space_ids=frozenset(body.space_ids) if body.space_ids is not None else None,
        document_id=body.document_id,
        language=body.language,
        top_k=body.top_k,
        after=after,
    )
    if "text/event-stream" in request.headers.get("accept", ""):
        return StreamingResponse(
            _sse(events),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    final = None
    async for event in events:  # JSON : on attend la fin de la rédaction
        if event.kind in ("done", "error"):
            final = event
    if final.kind == "error":
        return Response(
            json.dumps({"error": final.error, "detail": final.detail}, ensure_ascii=False),
            status_code=503 if final.error == "LLMUnavailableError" else 500,
            media_type="application/json",
        )
    if final.message is None:  # conversation supprimée pendant la rédaction
        return Response(
            json.dumps({"error": "NotFoundError", "detail": "Conversation introuvable."}),
            status_code=404,
            media_type="application/json",
        )
    return MessageView.render(final.message)


@router.post("/messages/{message_id}/stop", status_code=status.HTTP_204_NO_CONTENT)
async def stop(message_id: UUID, container: AppContainer, user: CurrentUser) -> Response:
    """« Arrêter » : la réponse garde le texte déjà écrit (statut stopped)."""
    await container.conversations.stop(user, message_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/conversations", response_model=list[ConversationView])
async def index(
    container: AppContainer,
    user: CurrentUser,
    saved: Annotated[bool, Query(description="Seulement les ★ sauvegardées")] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ConversationView]:
    items = await container.conversations.list_for(
        user, saved_only=saved, limit=limit, offset=offset
    )
    return [ConversationView.render(c) for c in items]


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageView])
async def messages(
    conversation_id: UUID,
    container: AppContainer,
    user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[MessageView]:
    items = await container.conversations.messages(
        user, conversation_id, limit=limit, offset=offset
    )
    return [MessageView.render(m) for m in items]


@router.patch("/conversations/{conversation_id}", response_model=ConversationView)
async def update(
    conversation_id: UUID, body: ConversationPatch, container: AppContainer, user: CurrentUser
) -> ConversationView:
    """Renommer, ★ sauvegarder, ou « Réinitialiser le contexte »."""
    conversation = await container.conversations.update(
        user, conversation_id, title=body.title, saved=body.saved, reset_context=body.reset_context
    )
    return ConversationView.render(conversation)


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def destroy(conversation_id: UUID, container: AppContainer, user: CurrentUser) -> Response:
    await container.conversations.delete(user, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sync", response_model=SyncView)
async def sync(
    container: AppContainer,
    user: CurrentUser,
    since: Annotated[int, Query(ge=0, description="Curseur reçu à la synchro précédente")] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> SyncView:
    """Tout ce qui a changé depuis `since` : conversations (supprimées comprises) et messages."""
    return SyncView.render(await container.conversations.changes(user, since, limit))
