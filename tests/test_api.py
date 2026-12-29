"""Contrôleurs + vues, avec de vrais services branchés sur des faux repositories."""

import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

import jwt
import pytest
from fakes import (
    FakeEmbedder,
    FakeLLM,
    FakeLoader,
    FakeRights,
    FakeSplitter,
    InMemoryConversations,
    InMemoryDocuments,
    InMemoryJobs,
    InMemorySearcher,
)
from fastapi.testclient import TestClient

from app.app_factory import create_app
from app.core.errors import RightsUnavailableError
from app.core.rate_limit import IpRateLimiter
from app.core.security import AccessResolver, JwtAuthenticator
from app.models.media_type import MediaType
from app.models.segment import ExtractedSegment
from app.repositories.file_storage import LocalFileStorage
from app.services.answer_service import AnswerService
from app.services.conversation_service import ConversationService
from app.services.document_service import DocumentService
from app.services.extraction.loader_registry import LoaderRegistry
from app.services.generation_hub import GenerationHub
from app.services.job_service import JobService
from app.services.search_service import SearchService

SECRET = "s" * 48
# Arbre SJDOC : 1 Lycée > 2 Seconde > 3 Seconde A ; 4 Seconde C (frère de 3).
ROOT, SECONDE, SECONDE_A, SECONDE_C = 1, 2, 3, 4
RIGHTS = {
    "10": (
        {ROOT, SECONDE, SECONDE_A, SECONDE_C},
        {SECONDE, SECONDE_A, SECONDE_C},
    ),  # admin de Seconde
    "20": ({ROOT, SECONDE, SECONDE_A}, set()),  # membre de Seconde A
    "30": ({ROOT, SECONDE, SECONDE_C}, set()),  # membre de Seconde C
    "77": (
        {ROOT, SECONDE, SECONDE_A, SECONDE_C},
        {ROOT, SECONDE, SECONDE_A, SECONDE_C},
        True,
    ),  # super admin
}


@dataclass
class FakeContainer:
    """Mêmes attributs que core.container.Container."""

    access: AccessResolver
    rights: FakeRights
    documents: DocumentService
    jobs: JobService
    search: SearchService
    answers: AnswerService
    conversations: ConversationService
    public_downloads: IpRateLimiter

    @property
    def max_upload_bytes(self) -> int:
        return self.documents.max_bytes

    async def check_database(self) -> bool:
        return True


def token(sub="10", secret=SECRET, **extra) -> dict[str, str]:
    """Jeton au format SJDOC : sub = String(userId), iss = sjdoc. Aucun droit dedans."""
    claims = {"sub": sub, "exp": int(time.time()) + 600, "iss": "sjdoc", **extra}
    return {"Authorization": f"Bearer {jwt.encode(claims, secret, 'HS256')}"}


@pytest.fixture
def client():
    docs = InMemoryDocuments()
    loader = FakeLoader(MediaType.TEXT, [ExtractedSegment("Le préavis est de trente jours.")])
    documents = DocumentService(
        LoaderRegistry([loader]),
        FakeSplitter(),
        FakeEmbedder(),
        docs,
        LocalFileStorage(tempfile.mkdtemp()),
        max_bytes=1000,
        pipeline_version="v1",
    )
    search = SearchService(FakeEmbedder(), InMemorySearcher(docs), None)
    rights = FakeRights(RIGHTS)
    answers = AnswerService(search, FakeLLM("Trente jours [seconde.txt, document]."))
    container = FakeContainer(
        access=AccessResolver(JwtAuthenticator(SECRET, issuer="sjdoc"), rights),
        rights=rights,
        documents=documents,
        jobs=JobService(InMemoryJobs(), documents),
        search=search,
        answers=answers,
        conversations=ConversationService(
            InMemoryConversations(), answers, documents, GenerationHub()
        ),
        public_downloads=IpRateLimiter(3),
    )

    @asynccontextmanager
    async def lifespan(app):
        app.state.container = container
        yield

    with TestClient(create_app(lifespan)) as c:
        c.container = container
        yield c


def _upload(client, space, headers=None, name="a.txt"):
    return client.post(
        "/api/v1/documents",
        headers=headers or token(),
        data={"space_id": str(space)},
        files={"file": (name, b"x", "text/plain")},
    )


@pytest.mark.parametrize(
    "headers",
    [
        {},
        token(secret="autre" * 10),  # autre secret
        token(iss="autre-service"),  # autre émetteur
        token(sub="alice"),  # sub non numérique : pas un jeton SJDOC
        token(exp=int(time.time()) - 3600),  # expiré
    ],
)
def test_invalid_tokens_are_rejected_without_calling_sjdoc(client, headers) -> None:
    r = client.get("/api/v1/documents", headers=headers)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert client.container.rights.calls == 0


def test_account_unknown_or_disabled_in_sjdoc_is_401(client) -> None:
    assert client.get("/api/v1/documents", headers=token(sub="99")).status_code == 401


def test_sjdoc_down_means_503_never_open(client) -> None:
    client.container.rights.error = RightsUnavailableError("injoignable")
    r = client.get("/api/v1/documents", headers=token())
    assert r.status_code == 503 and r.json()["error"] == "RightsUnavailableError"


def test_upload_rules_follow_sjdoc(client) -> None:
    assert _upload(client, SECONDE_A).status_code == 202  # admin : sous-espace
    assert _upload(client, ROOT).status_code == 403  # admin : jamais au-dessus
    assert _upload(client, SECONDE_A, token(sub="20")).status_code == 403  # membre : jamais
    assert _upload(client, 0).status_code == 403  # corpus commun : super admin seulement
    assert _upload(client, -1).status_code == 422  # pas un idEspace
    r = client.post("/api/v1/documents", headers=token(), files={"file": ("a.txt", b"x")})
    assert r.status_code == 422  # space_id obligatoire : plus de corpus commun


def test_upload_job_then_read_upwards_only(client) -> None:
    r = _upload(client, SECONDE, name="seconde.txt")
    assert r.status_code == 202, r.text
    job_url = r.headers["location"]
    assert r.json()["space_id"] == SECONDE
    assert client.get(job_url, headers=token()).json()["status"] == "pending"
    assert client.get(job_url, headers=token(sub="20")).status_code == 404  # pas son job
    client.portal.call(client.container.jobs.process_next)  # le worker passe
    assert client.get(job_url, headers=token()).json()["status"] == "succeeded"

    assert _upload(client, SECONDE_C, name="c.txt").status_code == 202
    client.portal.call(client.container.jobs.process_next)

    def sources(sub):
        return {d["source"] for d in client.get("/api/v1/documents", headers=token(sub=sub)).json()}

    assert sources("10") == {"seconde.txt", "c.txt"}  # admin : toute la descendance
    assert sources("20") == {"seconde.txt"}  # membre de A : son parent, pas son frère C
    assert sources("30") == {"seconde.txt", "c.txt"}

    body = client.post(
        "/api/v1/ask", headers=token(sub="20"), json={"question": "préavis ?"}
    ).json()
    assert body["citations"][0]["label"] == "seconde.txt, document" and not body["refused"]
    assert "passages" not in body
    # Restreindre à un espace illisible ne l'ouvre pas : aucun passage, refus.
    narrowed = client.post(
        "/api/v1/search", headers=token(sub="20"), json={"question": "préavis", "space_ids": [4]}
    ).json()
    assert narrowed == []

    listing = client.get("/api/v1/documents", headers=token()).json()
    doc_id = next(d["id"] for d in listing if d["source"] == "seconde.txt")
    assert client.delete(f"/api/v1/documents/{doc_id}", headers=token(sub="20")).status_code == 403
    c_id = next(d["id"] for d in listing if d["source"] == "c.txt")
    assert client.delete(f"/api/v1/documents/{c_id}", headers=token(sub="20")).status_code == 404
    assert client.delete(f"/api/v1/documents/{doc_id}", headers=token()).status_code == 204


def test_rights_are_cached_per_user(client) -> None:
    for _ in range(3):
        client.get("/api/v1/documents", headers=token())
    client.get("/api/v1/documents", headers=token(sub="20"))
    assert client.container.rights.calls == 2


@pytest.mark.parametrize(
    ("filename", "content", "status"),
    [
        ("a.exe", b"MZ", 415),
        ("a.txt", b"x" * 2000, 413),
        ("a.txt", b"", 422),
        ("../a.txt", b"x", 400),
    ],
)
def test_upload_errors(client, filename, content, status) -> None:
    r = client.post(
        "/api/v1/documents",
        headers=token(),
        data={"space_id": str(SECONDE)},
        files={"file": (filename, content, "application/octet-stream")},
    )
    assert r.status_code == status, r.text


def test_question_validation(client) -> None:
    assert client.post("/api/v1/ask", headers=token(), json={"question": ""}).status_code == 422
    assert (
        client.post(
            "/api/v1/search", headers=token(), json={"question": "q", "top_k": 500}
        ).status_code
        == 422
    )


# --- Corpus commun, fichiers, accès sans compte ------------------------------------------
def _ingest_all(client):
    while client.portal.call(client.container.jobs.process_next):
        pass


def test_common_corpus_public_listing_and_download(client) -> None:
    assert _upload(client, 0, token(sub="77"), name="reglement.txt").status_code == 202
    assert _upload(client, SECONDE, name="cours.txt").status_code == 202
    _ingest_all(client)

    public = client.get("/api/v1/public/documents").json()  # sans jeton
    assert [d["source"] for d in public] == ["reglement.txt"] and public[0]["public"] is True
    url = public[0]["file_url"]
    assert url.startswith("/api/v1/public/documents/")
    r = client.get(url, params={"download": "true"})
    assert r.status_code == 200 and r.content == b"x"
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["accept-ranges"] == "bytes"

    # Les connectés voient aussi le corpus commun ; un visiteur ne voit jamais un espace.
    mine = {d["source"] for d in client.get("/api/v1/documents", headers=token(sub="20")).json()}
    assert mine == {"reglement.txt", "cours.txt"}
    cours = next(
        d
        for d in client.get("/api/v1/documents", headers=token()).json()
        if d["source"] == "cours.txt"
    )
    assert client.get(f"/api/v1/public/documents/{cours['id']}/file").status_code == 404
    assert client.get(cours["file_url"]).status_code == 401
    inline = client.get(cours["file_url"], headers=token(sub="20"))
    assert inline.status_code == 200 and inline.headers["content-disposition"].startswith("inline")
    assert (
        client.get(cours["file_url"], headers=token(sub="30")).status_code == 200
    )  # Seconde C lit Seconde

    # Le super admin supprime du corpus commun ; un admin d'espace, non.
    reglement = public[0]["id"]
    assert client.delete(f"/api/v1/documents/{reglement}", headers=token()).status_code == 403
    assert (
        client.delete(f"/api/v1/documents/{reglement}", headers=token(sub="77")).status_code == 204
    )
    assert client.get(url).status_code == 404


def test_public_downloads_are_rate_limited_per_ip_but_not_ranges(client) -> None:
    assert _upload(client, 0, token(sub="77"), name="edt.txt").status_code == 202
    _ingest_all(client)
    url = client.get("/api/v1/public/documents").json()[0]["file_url"]
    for _ in range(3):
        assert client.get(url).status_code == 200
    assert (
        client.get(url, headers={"Range": "bytes=0-0"}).status_code == 429
    )  # nouveau départ : compté
    blocked = client.get(url)
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    partial = client.get(
        url, headers={"Range": "bytes=1-"}
    )  # suite d'un téléchargement : non compté
    assert partial.status_code in (206, 416)


def test_question_on_one_document_and_language(client) -> None:
    assert _upload(client, SECONDE, name="seconde.txt").status_code == 202
    assert _upload(client, SECONDE_C, name="c.txt").status_code == 202
    _ingest_all(client)
    docs = {d["source"]: d["id"] for d in client.get("/api/v1/documents", headers=token()).json()}
    body = client.post(
        "/api/v1/ask",
        headers=token(sub="20"),
        json={"question": "préavis ?", "document_id": docs["seconde.txt"], "language": "en"},
    ).json()
    assert body["citations"][0]["document_id"] == docs["seconde.txt"]
    assert "anglais" in client.container.answers._llm.prompts[-1][0]
    # Document d'un espace illisible : introuvable, comme s'il n'existait pas.
    r = client.post(
        "/api/v1/ask",
        headers=token(sub="20"),
        json={"question": "préavis ?", "document_id": docs["c.txt"]},
    )
    assert r.status_code == 404


# --- Conversations ---------------------------------------------------------------------
def _sse(text: str) -> list[tuple[str, str, dict]]:
    import json

    events = []
    for block in text.strip().split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if not line.startswith(":")
        )
        if fields:
            events.append((fields.get("id"), fields["event"], json.loads(fields["data"])))
    return events


def test_conversation_stream_idempotence_memory_and_sync(client) -> None:
    import uuid

    assert _upload(client, SECONDE, name="seconde.txt").status_code == 202
    _ingest_all(client)
    cid, q1 = str(uuid.uuid4()), str(uuid.uuid4())
    sse = {**token(sub="20"), "Accept": "text/event-stream"}
    r = client.post(
        f"/api/v1/conversations/{cid}/messages",
        headers=sse,
        json={"id": q1, "question": "Quel préavis ?"},
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = _sse(r.text)
    kinds = [e[1] for e in events]
    assert kinds[0] == "start" and kinds[-1] == "done" and "token" in kinds
    tokens = [e for e in events if e[1] == "token"]
    assert [int(e[0]) for e in tokens] == list(range(1, len(tokens) + 1))
    final = events[-1][2]["reply"]
    assert final["status"] == "complete" and not final["refused"]
    assert final["content"] == "".join(e[2]["text"] for e in tokens)

    # Renvoi de la MÊME question (coupure réseau) : même réponse, pas de nouvel appel au LLM.
    llm = client.container.answers._llm
    calls = len(llm.prompts)
    again = client.post(
        f"/api/v1/conversations/{cid}/messages",
        headers=token(sub="20"),
        json={"id": q1, "question": "Quel préavis ?"},
    )
    assert (
        again.status_code == 200 and again.json()["id"] == final["id"] and len(llm.prompts) == calls
    )

    # Question de suite : le LLM reçoit l'échange précédent (mémoire).
    q2 = str(uuid.uuid4())
    client.post(
        f"/api/v1/conversations/{cid}/messages",
        headers=token(sub="20"),
        json={"id": q2, "question": "Et en L3 ?"},
    )
    assert "Quel préavis ?" in llm.prompts[-1][1] and "<echange>" in llm.prompts[-1][1]

    # Réinitialiser le contexte : plus de mémoire.
    assert (
        client.patch(
            f"/api/v1/conversations/{cid}",
            headers=token(sub="20"),
            json={"reset_context": True, "saved": True},
        ).json()["saved"]
        is True
    )
    client.post(
        f"/api/v1/conversations/{cid}/messages",
        headers=token(sub="20"),
        json={"id": str(uuid.uuid4()), "question": "Et en L2 ?"},
    )
    assert "<echange>" not in llm.prompts[-1][1]

    # Synchronisation par curseur, puis suppression propagée (pierre tombale).
    s1 = client.get("/api/v1/sync", headers=token(sub="20")).json()
    assert len(s1["messages"]) == 6 and s1["conversations"][0]["id"] == cid and not s1["has_more"]
    assert (
        client.get("/api/v1/sync", headers=token(sub="20"), params={"since": s1["cursor"]}).json()[
            "messages"
        ]
        == []
    )
    assert (
        client.get("/api/v1/conversations", headers=token(sub="20"), params={"saved": True}).json()[
            0
        ]["id"]
        == cid
    )
    # Un autre utilisateur ne voit rien et ne peut pas écrire dans cette conversation.
    assert (
        client.get(f"/api/v1/conversations/{cid}/messages", headers=token(sub="30")).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/conversations/{cid}/messages",
            headers=token(sub="30"),
            json={"id": str(uuid.uuid4()), "question": "x"},
        ).status_code
        == 404
    )
    assert client.delete(f"/api/v1/conversations/{cid}", headers=token(sub="20")).status_code == 204
    s2 = client.get("/api/v1/sync", headers=token(sub="20"), params={"since": s1["cursor"]}).json()
    assert s2["conversations"][0]["deleted"] is True and s2["messages"] == []
    assert client.get("/api/v1/conversations", headers=token(sub="20")).json() == []


def test_chat_requires_an_account(client) -> None:
    import uuid

    r = client.post(
        f"/api/v1/conversations/{uuid.uuid4()}/messages",
        json={"id": str(uuid.uuid4()), "question": "x"},
    )
    assert r.status_code == 401
