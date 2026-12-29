"""Service Conversations : questions et réponses enregistrées côté serveur.

- Idempotent : l'id de la question vient du client. La renvoyer (coupure réseau,
  file d'attente hors ligne) ne crée ni doublon ni seconde réponse.
- Mémoire : les `memory_exchanges` derniers échanges de la conversation (depuis
  « Réinitialiser le contexte ») aident à comprendre « Et en L3 ? ».
- Synchronisation : `changes(since)` renvoie tout ce qui a bougé depuis le curseur."""

import asyncio
import logging
from collections.abc import AsyncIterator, Collection
from typing import Any
from uuid import UUID

from app.core.errors import AuthenticationError, DomainError, NotFoundError
from app.models.answer import Answer
from app.models.conversation import (
    Changes,
    ChatEvent,
    Conversation,
    Message,
    MessageStatus,
    Role,
)
from app.models.principal import Principal
from app.services.answer_service import LANGUAGES, AnswerService
from app.services.document_service import DocumentService
from app.services.generation_hub import Generation, GenerationHub
from app.services.search_service import validate_question

logger = logging.getLogger(__name__)
MAX_TITLE = 80
MAX_PAGE = 200


def citations_of(answer: Answer) -> list[dict[str, Any]]:
    return [
        {
            "source": c.source,
            "location": c.locator.label(),
            "label": c.label,
            "page": c.locator.page,
            "section": c.locator.section,
            "document_id": str(c.document_id) if c.document_id else None,
            "space_id": c.space_id,
        }
        for c in answer.citations
    ]


class ConversationService:
    def __init__(
        self,
        store: Any,  # ConversationRepository (ou faux en mémoire dans les tests)
        answers: AnswerService,
        documents: DocumentService,
        hub: GenerationHub,
        *,
        memory_exchanges: int = 3,
    ) -> None:
        self._store = store
        self._answers = answers
        self._documents = documents
        self._hub = hub
        self._memory = memory_exchanges

    # --- Poser une question ------------------------------------------------------
    async def send(
        self,
        principal: Principal,
        conversation_id: UUID,
        message_id: UUID,
        question: str,
        *,
        space_ids: Collection[int] | None = None,
        document_id: UUID | None = None,
        language: str = "fr",
        top_k: int | None = None,
        after: int = 0,
    ) -> AsyncIterator[ChatEvent]:
        """Contrôles TOUT DE SUITE (404, 422...), puis renvoie le flux d'événements.
        `after` : numéro du dernier morceau déjà reçu (en-tête Last-Event-ID)."""
        if principal.is_anonymous:
            raise AuthenticationError("Le chat est réservé aux comptes de l'école.")
        question = validate_question(question)
        if document_id is not None:
            await self._documents.readable_document(principal, document_id)

        conversation = await self._store.ensure(
            conversation_id, principal.user_id, question[:MAX_TITLE]
        )
        if conversation.owner_id != principal.user_id or conversation.deleted:
            raise NotFoundError("Conversation introuvable.")

        options = {
            "space_ids": sorted(space_ids) if space_ids is not None else None,
            "document_id": str(document_id) if document_id else None,
            "language": language if language in LANGUAGES else "fr",
            "top_k": top_k,
        }
        stored = await self._store.add_question(
            Message(
                id=message_id,
                conversation_id=conversation.id,
                owner_id=principal.user_id,
                role=Role.USER,
                content=question,
                options=options,
            )
        )
        if (
            stored.owner_id != principal.user_id
            or stored.conversation_id != conversation.id
            or stored.role is not Role.USER
        ):
            raise NotFoundError("Message introuvable.")

        reply, created = await self._store.claim_reply(stored)
        generation = self._hub.get(reply.id)
        if generation is None:
            if not created and reply.status in (MessageStatus.COMPLETE, MessageStatus.STOPPED):
                return self._already_done(conversation, stored, reply)
            if not created:  # échec précédent, ou rédaction perdue (redémarrage du serveur)
                reply = await self._store.restart_reply(reply.id) or reply
            generation = self._hub.start(
                reply.id, lambda g: self._write(principal, conversation, stored, reply, g)
            )
        return self._events(conversation, stored, reply, generation, after)

    async def _already_done(
        self, conversation: Conversation, question: Message, reply: Message
    ) -> AsyncIterator[ChatEvent]:
        yield self._start(conversation, question, reply)
        yield ChatEvent("done", seq=1, message=reply)

    async def _events(
        self,
        conversation: Conversation,
        question: Message,
        reply: Message,
        generation: Generation,
        after: int,
    ) -> AsyncIterator[ChatEvent]:
        yield self._start(conversation, question, reply)
        async for event in generation.follow(after):
            yield event

    @staticmethod
    def _start(conversation: Conversation, question: Message, reply: Message) -> ChatEvent:
        return ChatEvent(
            "start", seq=0, message=reply, text=str(question.id), detail=str(conversation.id)
        )

    async def _write(
        self,
        principal: Principal,
        conversation: Conversation,
        question: Message,
        reply: Message,
        generation: Generation,
    ) -> None:
        """Rédige la réponse (tâche indépendante de la connexion HTTP)."""
        opts = question.options
        try:
            history = await self._store.history(
                conversation.id,
                before=question.created_at,
                since=conversation.context_from,
                exchanges=self._memory,
            )
            prepared = await self._answers.prepare(
                principal,
                question.content,
                top_k=opts.get("top_k"),
                space_ids=opts.get("space_ids"),
                document_id=UUID(opts["document_id"]) if opts.get("document_id") else None,
                history=history,
                language=opts.get("language", "fr"),
            )
            if not prepared.empty:
                async for piece in self._answers.stream(prepared):
                    await generation.push(piece)
            answer = self._answers.finalize(generation.text, prepared)
            final = await self._store.finish_reply(
                reply.id,
                content=answer.text,
                status=MessageStatus.COMPLETE,
                refused=answer.refused,
                citations=citations_of(answer),
            )
            await generation.finish(final)
        except asyncio.CancelledError:
            # « Arrêter » : on garde le texte déjà écrit, sans citations (non vérifiées).
            final = await self._store.finish_reply(
                reply.id,
                content=generation.text,
                status=MessageStatus.STOPPED,
                refused=False,
                citations=[],
            )
            await generation.finish(final)
        except DomainError as exc:
            final = await self._store.finish_reply(
                reply.id, content="", status=MessageStatus.FAILED, refused=False, citations=[]
            )
            await generation.finish(final, (type(exc).__name__, str(exc)))
        except Exception:
            logger.exception("Échec de la rédaction de la réponse %s", reply.id)
            final = await self._store.finish_reply(
                reply.id, content="", status=MessageStatus.FAILED, refused=False, citations=[]
            )
            await generation.finish(final, ("InternalError", "Erreur interne."))

    async def stop(self, principal: Principal, message_id: UUID) -> None:
        """« Arrêter » la réponse à la question `message_id` (sans effet si elle est finie)."""
        question = await self._owned_message(principal, message_id)
        reply = await self._store.reply_to(question.id)
        if reply is not None:
            generation = self._hub.get(reply.id)
            if self._hub.cancel(reply.id) and generation and generation.task:
                await asyncio.wait([generation.task], timeout=5)

    # --- Consultation et gestion ---------------------------------------------------
    async def list_for(
        self, principal: Principal, *, saved_only: bool = False, limit: int = 50, offset: int = 0
    ) -> list[Conversation]:
        return await self._store.list_for(
            principal.user_id,
            saved_only=saved_only,
            limit=max(1, min(limit, MAX_PAGE)),
            offset=max(0, offset),
        )

    async def messages(
        self, principal: Principal, conversation_id: UUID, *, limit: int = 200, offset: int = 0
    ) -> list[Message]:
        await self._owned(principal, conversation_id)
        return await self._store.messages(
            conversation_id, limit=max(1, min(limit, MAX_PAGE)), offset=max(0, offset)
        )

    async def update(
        self,
        principal: Principal,
        conversation_id: UUID,
        *,
        title: str | None = None,
        saved: bool | None = None,
        reset_context: bool = False,
    ) -> Conversation:
        await self._owned(principal, conversation_id)
        if title is not None:
            title = title.strip()[:MAX_TITLE]
        updated = await self._store.update(
            conversation_id, title=title, saved=saved, reset_context=reset_context
        )
        if updated is None:
            raise NotFoundError("Conversation introuvable.")
        return updated

    async def delete(self, principal: Principal, conversation_id: UUID) -> None:
        await self._owned(principal, conversation_id)
        await self._store.delete(conversation_id)

    async def changes(self, principal: Principal, since: int, limit: int = 500) -> Changes:
        return await self._store.changes(principal.user_id, max(0, since), max(1, min(limit, 1000)))

    async def _owned(self, principal: Principal, conversation_id: UUID) -> Conversation:
        conversation = await self._store.get(conversation_id)
        # Celle d'un autre = introuvable (on ne révèle pas son existence).
        if (
            conversation is None
            or conversation.deleted
            or conversation.owner_id != principal.user_id
        ):
            raise NotFoundError("Conversation introuvable.")
        return conversation

    async def _owned_message(self, principal: Principal, message_id: UUID) -> Message:
        message = await self._store.get_message(message_id)
        if message is None or message.owner_id != principal.user_id:
            raise NotFoundError("Message introuvable.")
        return message
