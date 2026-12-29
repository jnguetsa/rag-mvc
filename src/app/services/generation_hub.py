"""Réponses en cours de rédaction, partagées entre les connexions.

La rédaction tourne dans une tâche À PART de la requête HTTP : si le réseau du
téléphone coupe, la réponse continue d'être écrite et enregistrée. Quand le client
renvoie la même question (même id), il se rebranche sur la rédaction en cours
(morceaux déjà produits rejoués à partir de Last-Event-ID), ou reçoit la réponse finie.

Limite assumée : en mémoire, donc propre à UN processus. Lancer l'API avec un seul
processus (uvicorn --workers 1) ; au-delà, il faudrait Redis (pub/sub)."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any
from uuid import UUID

from app.models.conversation import ChatEvent, Message

PING_SECONDS = 15.0  # commentaire SSE régulier : les proxys coupent les flux muets


class Generation:
    def __init__(self) -> None:
        self.tokens: list[str] = []
        self.final: Message | None = None
        self.error: tuple[str, str] | None = None  # (type, message)
        self.done = False
        self.task: asyncio.Task | None = None
        self._changed = asyncio.Condition()

    async def push(self, text: str) -> None:
        async with self._changed:
            self.tokens.append(text)
            self._changed.notify_all()

    async def finish(self, final: Message | None, error: tuple[str, str] | None = None) -> None:
        async with self._changed:
            self.final, self.error, self.done = final, error, True
            self._changed.notify_all()

    @property
    def text(self) -> str:
        return "".join(self.tokens)

    async def follow(self, after: int = 0, ping: float = PING_SECONDS) -> AsyncIterator[ChatEvent]:
        """Morceaux numérotés à partir de 1 ; `after` = dernier numéro déjà reçu."""
        index = max(0, after)
        while True:
            async with self._changed:
                try:
                    await asyncio.wait_for(
                        self._changed.wait_for(lambda i=index: len(self.tokens) > i or self.done),
                        ping,
                    )
                except TimeoutError:
                    pass
                fresh, done = self.tokens[index:], self.done
            if not fresh and not done:
                yield ChatEvent("ping")
                continue
            for text in fresh:
                index += 1
                yield ChatEvent("token", seq=index, text=text)
            if done:
                if self.error is not None:
                    yield ChatEvent(
                        "error",
                        seq=index + 1,
                        message=self.final,
                        error=self.error[0],
                        detail=self.error[1],
                    )
                else:
                    yield ChatEvent("done", seq=index + 1, message=self.final)
                return


class GenerationHub:
    def __init__(self) -> None:
        self._active: dict[UUID, Generation] = {}

    def get(self, reply_id: UUID) -> Generation | None:
        return self._active.get(reply_id)

    def start(
        self, reply_id: UUID, work: Callable[[Generation], Coroutine[Any, Any, None]]
    ) -> Generation:
        generation = Generation()
        self._active[reply_id] = generation

        async def run() -> None:
            try:
                await work(generation)
            finally:
                self._active.pop(reply_id, None)

        generation.task = asyncio.create_task(run(), name=f"reponse-{reply_id}")
        return generation

    def cancel(self, reply_id: UUID) -> bool:
        generation = self._active.get(reply_id)
        if generation is None or generation.task is None or generation.task.done():
            return False
        generation.task.cancel()
        return True

    async def shutdown(self) -> None:
        for generation in list(self._active.values()):
            if generation.task:
                generation.task.cancel()
        await asyncio.gather(
            *(g.task for g in self._active.values() if g.task), return_exceptions=True
        )
