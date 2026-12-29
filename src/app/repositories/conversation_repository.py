"""Conversations et messages (PostgreSQL). Chaque modification reçoit une nouvelle
`version` (séquence commune) : la synchronisation demande « tout ce qui a changé
depuis la version N »."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid4

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.models.conversation import Changes, Conversation, Message, MessageStatus, Role

_CONV = "id, owner_id, title, saved, context_from, deleted, created_at, updated_at, version"
_MSG = (
    "id, conversation_id, owner_id, role, reply_to, content, status, refused, citations, "
    "options, created_at, version"
)
_BUMP = "version = nextval('rag_sync_version')"


def _conv(row: dict) -> Conversation:
    return Conversation(**row)


def _msg(row: dict) -> Message:
    return Message(
        id=row["id"],
        conversation_id=row["conversation_id"],
        owner_id=row["owner_id"],
        role=Role(row["role"]),
        reply_to=row["reply_to"],
        content=row["content"],
        status=MessageStatus(row["status"]),
        refused=row["refused"],
        citations=tuple(row["citations"] or ()),
        options=dict(row["options"] or {}),
        created_at=row["created_at"],
        version=row["version"],
    )


class ConversationRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def _one(self, sql: str, params: Sequence) -> dict | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            return await cur.fetchone()

    async def _all(self, sql: str, params: Sequence) -> list[dict]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            return await cur.fetchall()

    # --- Conversations -------------------------------------------------------------
    async def ensure(self, conversation_id: UUID, owner_id: str, title: str) -> Conversation:
        """Crée la conversation si elle n'existe pas encore, puis la renvoie (telle
        qu'en base : elle peut appartenir à quelqu'un d'autre, à vérifier)."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "INSERT INTO rag_conversations (id, owner_id, title) VALUES (%s, %s, %s) "
                "ON CONFLICT (id) DO NOTHING",
                (conversation_id, owner_id, title),
            )
            await cur.execute(
                f"SELECT {_CONV} FROM rag_conversations WHERE id = %s", (conversation_id,)
            )
            return _conv(await cur.fetchone())

    async def get(self, conversation_id: UUID) -> Conversation | None:
        row = await self._one(
            f"SELECT {_CONV} FROM rag_conversations WHERE id = %s", (conversation_id,)
        )
        return _conv(row) if row else None

    async def list_for(
        self, owner_id: str, *, saved_only: bool, limit: int, offset: int
    ) -> list[Conversation]:
        rows = await self._all(
            f"SELECT {_CONV} FROM rag_conversations "
            "WHERE owner_id = %s AND NOT deleted AND (NOT %s OR saved) "
            "ORDER BY updated_at DESC, id LIMIT %s OFFSET %s",
            (owner_id, saved_only, limit, offset),
        )
        return [_conv(r) for r in rows]

    async def update(
        self,
        conversation_id: UUID,
        *,
        title: str | None = None,
        saved: bool | None = None,
        reset_context: bool = False,
    ) -> Conversation | None:
        row = await self._one(
            f"UPDATE rag_conversations SET title = COALESCE(%s, title), "
            f"saved = COALESCE(%s, saved), "
            f"context_from = CASE WHEN %s THEN now() ELSE context_from END, "
            f"updated_at = now(), {_BUMP} WHERE id = %s AND NOT deleted RETURNING {_CONV}",
            (title, saved, reset_context, conversation_id),
        )
        return _conv(row) if row else None

    async def delete(self, conversation_id: UUID) -> None:
        """Les messages sont effacés ; la conversation devient une « pierre tombale »
        (deleted = true) pour que les autres appareils l'effacent à la synchronisation."""
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM rag_messages WHERE conversation_id = %s", (conversation_id,)
            )
            await conn.execute(
                f"UPDATE rag_conversations SET deleted = true, title = '', saved = false, "
                f"updated_at = now(), {_BUMP} WHERE id = %s",
                (conversation_id,),
            )

    async def _touch(self, cur, conversation_id: UUID) -> None:
        await cur.execute(
            f"UPDATE rag_conversations SET updated_at = now(), {_BUMP} WHERE id = %s",
            (conversation_id,),
        )

    # --- Messages ----------------------------------------------------------------------
    async def add_question(self, message: Message) -> Message:
        """Idempotent : la même question renvoyée (même id) n'est enregistrée qu'une fois.
        Renvoie le message tel qu'en base."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "INSERT INTO rag_messages "
                "(id, conversation_id, owner_id, role, content, status, options) "
                "VALUES (%s, %s, %s, 'user', %s, 'complete', %s) ON CONFLICT (id) DO NOTHING",
                (
                    message.id,
                    message.conversation_id,
                    message.owner_id,
                    message.content,
                    Jsonb(message.options),
                ),
            )
            if cur.rowcount:
                await self._touch(cur, message.conversation_id)
            await cur.execute(f"SELECT {_MSG} FROM rag_messages WHERE id = %s", (message.id,))
            return _msg(await cur.fetchone())

    async def get_message(self, message_id: UUID) -> Message | None:
        row = await self._one(f"SELECT {_MSG} FROM rag_messages WHERE id = %s", (message_id,))
        return _msg(row) if row else None

    async def reply_to(self, question_id: UUID) -> Message | None:
        row = await self._one(
            f"SELECT {_MSG} FROM rag_messages WHERE reply_to = %s", (question_id,)
        )
        return _msg(row) if row else None

    async def claim_reply(self, question: Message) -> tuple[Message, bool]:
        """Réserve LA réponse de cette question. (réponse, True) si elle vient d'être
        créée (il faut la générer), (réponse existante, False) sinon."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"INSERT INTO rag_messages "
                f"(id, conversation_id, owner_id, role, reply_to, content, status) "
                f"VALUES (%s, %s, %s, 'assistant', %s, '', 'generating') "
                f"ON CONFLICT (reply_to) WHERE reply_to IS NOT NULL DO NOTHING RETURNING {_MSG}",
                (uuid4(), question.conversation_id, question.owner_id, question.id),
            )
            row = await cur.fetchone()
            if row:
                await self._touch(cur, question.conversation_id)
                return _msg(row), True
            await cur.execute(
                f"SELECT {_MSG} FROM rag_messages WHERE reply_to = %s", (question.id,)
            )
            return _msg(await cur.fetchone()), False

    async def restart_reply(self, reply_id: UUID) -> Message | None:
        row = await self._one(
            f"UPDATE rag_messages SET status = 'generating', content = '', refused = false, "
            f"citations = '[]', {_BUMP} WHERE id = %s RETURNING {_MSG}",
            (reply_id,),
        )
        return _msg(row) if row else None

    async def finish_reply(
        self,
        reply_id: UUID,
        *,
        content: str,
        status: MessageStatus,
        refused: bool,
        citations: Sequence[dict],
    ) -> Message | None:
        """None si la conversation a été supprimée entre-temps."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"UPDATE rag_messages SET content = %s, status = %s, refused = %s, citations = %s, "
                f"{_BUMP} WHERE id = %s RETURNING {_MSG}",
                (content, status.value, refused, Jsonb(list(citations)), reply_id),
            )
            row = await cur.fetchone()
            if row:
                await self._touch(cur, row["conversation_id"])
            return _msg(row) if row else None

    async def history(
        self, conversation_id: UUID, *, before: datetime, since: datetime | None, exchanges: int
    ) -> list[tuple[str, str]]:
        """Les `exchanges` derniers échanges terminés (question, réponse), du plus ancien
        au plus récent. Les refus sont exclus : ils n'apportent aucun contexte utile."""
        if exchanges <= 0:
            return []
        rows = await self._all(
            "SELECT q.content AS question, a.content AS answer FROM rag_messages q "
            "JOIN rag_messages a ON a.reply_to = q.id "
            "WHERE q.conversation_id = %s AND q.role = 'user' AND a.status = 'complete' "
            "AND NOT a.refused AND q.created_at < %s "
            "AND (%s::timestamptz IS NULL OR q.created_at >= %s::timestamptz) "
            "ORDER BY q.created_at DESC, q.id DESC LIMIT %s",
            (conversation_id, before, since, since, exchanges),
        )
        return [(r["question"], r["answer"]) for r in reversed(rows)]

    async def messages(self, conversation_id: UUID, *, limit: int, offset: int) -> list[Message]:
        rows = await self._all(
            f"SELECT {_MSG} FROM rag_messages WHERE conversation_id = %s "
            "ORDER BY created_at, (role = 'assistant'), id LIMIT %s OFFSET %s",
            (conversation_id, limit, offset),
        )
        return [_msg(r) for r in rows]

    # --- Synchronisation ---------------------------------------------------------------
    async def changes(self, owner_id: str, since: int, limit: int) -> Changes:
        """Conversations (pierres tombales comprises) et messages modifiés après `since`,
        dans l'ordre des versions, au plus `limit` éléments au total."""
        convs = [
            _conv(r)
            for r in await self._all(
                f"SELECT {_CONV} FROM rag_conversations WHERE owner_id = %s AND version > %s "
                "ORDER BY version LIMIT %s",
                (owner_id, since, limit + 1),
            )
        ]
        msgs = [
            _msg(r)
            for r in await self._all(
                f"SELECT {_MSG} FROM rag_messages WHERE owner_id = %s AND version > %s "
                "ORDER BY version LIMIT %s",
                (owner_id, since, limit + 1),
            )
        ]
        merged = sorted([*convs, *msgs], key=lambda x: x.version)
        has_more = len(merged) > limit
        merged = merged[:limit]
        cursor = merged[-1].version if merged else since
        return Changes(
            conversations=tuple(x for x in merged if isinstance(x, Conversation)),
            messages=tuple(x for x in merged if isinstance(x, Message)),
            cursor=cursor,
            has_more=has_more,
        )
