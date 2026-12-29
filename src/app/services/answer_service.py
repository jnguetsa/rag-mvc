"""Service Réponse : question -> passages -> prompt -> LLM -> réponse sourcée.

Deux façons de répondre, mêmes garde-fous :
- `ask`    : la réponse entière d'un coup (POST /api/v1/ask) ;
- `stream` : morceau par morceau (conversations en SSE). Le verdict (refus, citations)
  n'est connu qu'À LA FIN : l'événement final peut remplacer le texte affiché."""

from collections.abc import AsyncIterator, Collection, Sequence
from dataclasses import dataclass
from uuid import UUID

from app.models.answer import Answer, Citation
from app.models.principal import Principal
from app.models.search import SearchHit
from app.services.interfaces import LLMClient
from app.services.search_service import SearchService, validate_question
from app.services.text.prompt_builder import build_prompt, cited_labels, hit_label
from app.services.text.refusal import NO_ANSWER, is_refusal

LANGUAGES = ("fr", "en")


@dataclass(frozen=True, slots=True)
class Prepared:
    """Tout ce qu'il faut pour appeler le LLM, ou un refus immédiat (aucun passage)."""

    hits: tuple[SearchHit, ...]
    system: str
    user: str
    language: str

    @property
    def empty(self) -> bool:
        return not self.hits


class AnswerService:
    def __init__(self, search: SearchService, llm: LLMClient) -> None:
        self._search = search
        self._llm = llm

    async def prepare(
        self,
        principal: Principal,
        question: str,
        *,
        top_k: int | None = None,
        space_ids: Collection[int] | None = None,
        document_id: UUID | None = None,
        history: Sequence[tuple[str, str]] = (),
        language: str = "fr",
    ) -> Prepared:
        question = validate_question(question)
        language = language if language in LANGUAGES else "fr"
        # Mémoire : « Et en L3 ? » seul ne retrouve rien. On cherche avec la question
        # précédente + la nouvelle ; le LLM reçoit les derniers échanges pour comprendre.
        query = f"{history[-1][0]}\n{question}" if history else question
        hits = await self._search.retrieve(
            query, principal.readable_spaces(space_ids), top_k, document_id=document_id
        )
        if not hits:
            return Prepared((), "", "", language)
        system, user = build_prompt(question, hits, history=history, language=language)
        return Prepared(tuple(hits), system, user, language)

    def finalize(self, text: str, prepared: Prepared) -> Answer:
        """Deux garde-fous indépendants :
        1. l'aveu d'ignorance détecté dans le texte (le modèle paraphrase la consigne) ;
        2. l'ANCRAGE : une réponse qui ne cite aucun extrait réellement fourni n'est pas
           fondée sur les documents : elle est traitée comme un refus."""
        refusal = NO_ANSWER[prepared.language]
        if prepared.empty:
            return Answer(text=refusal, refused=True)
        citations = self._citations(text, list(prepared.hits))
        if is_refusal(text) or not citations:
            return Answer(text=refusal, refused=True, hits=prepared.hits)
        return Answer(text=text, refused=False, citations=citations, hits=prepared.hits)

    async def ask(
        self,
        principal: Principal,
        question: str,
        *,
        top_k: int | None = None,
        space_ids: Collection[int] | None = None,
        document_id: UUID | None = None,
        language: str = "fr",
    ) -> Answer:
        prepared = await self.prepare(
            principal,
            question,
            top_k=top_k,
            space_ids=space_ids,
            document_id=document_id,
            language=language,
        )
        if prepared.empty:
            return self.finalize("", prepared)
        return self.finalize(await self._llm.complete(prepared.system, prepared.user), prepared)

    def stream(self, prepared: Prepared) -> AsyncIterator[str]:
        """Morceaux de texte bruts du LLM (à passer ensuite à `finalize`)."""
        return self._llm.stream(prepared.system, prepared.user)

    @staticmethod
    def _citations(text: str, hits: list[SearchHit]) -> tuple[Citation, ...]:
        """Uniquement les extraits que le modèle a cités ET qui lui ont été fournis."""
        cited = cited_labels(text)
        unique: dict[str, Citation] = {}
        for hit in hits:
            unique.setdefault(
                hit_label(hit), Citation(hit.source, hit.locator, hit.document_id, hit.space_id)
            )
        return tuple(c for label, c in unique.items() if label in cited)
