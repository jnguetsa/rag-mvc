"""Service Évaluation : rejoue des questions de test et calcule des métriques."""

import asyncio
from collections.abc import Sequence

from app.models.evaluation import (
    CaseResult,
    EvaluationCase,
    EvaluationReport,
    EvaluationSummary,
)
from app.models.principal import Principal
from app.services.answer_service import AnswerService
from app.services.text.text_utils import normalize


class EvaluationService:
    """Rejoue des questions de test et calcule des métriques (remplace evaluate.py)."""

    def __init__(self, answers: AnswerService, delay_seconds: float = 0.0) -> None:
        self._answers = answers
        self._delay = delay_seconds  # ménage le quota du fournisseur LLM

    async def run(self, cases: Sequence[EvaluationCase], principal: Principal) -> EvaluationReport:
        results: list[CaseResult] = []
        for case in cases:
            try:
                results.append(await self._evaluate_one(case, principal))
            except Exception as exc:  # une erreur ne doit pas arrêter tout le run
                results.append(
                    CaseResult(
                        case_id=case.id,
                        type=case.type,
                        question=case.question,
                        in_document=case.in_document,
                        success=False,
                        error=str(exc),
                    )
                )
            if self._delay:
                await asyncio.sleep(self._delay)
        return EvaluationReport(results=results, summary=self._summarize(results))

    async def _evaluate_one(self, case: EvaluationCase, principal: Principal) -> CaseResult:
        answer = await self._answers.ask(principal, case.question)
        scores = [h.best_score for h in answer.hits]
        result = CaseResult(
            case_id=case.id,
            type=case.type,
            question=case.question,
            in_document=case.in_document,
            success=False,
            answer=answer.text,
            refused=answer.refused,
            best_score=max(scores) if scores else None,
        )

        if not case.in_document:  # hors corpus : le bon comportement est de refuser
            result.success = answer.refused
            return result

        ranks = [
            i + 1
            for i, hit in enumerate(answer.hits)
            if hit.source == case.expected_source
            and (not case.expected_pages or hit.locator.page in case.expected_pages)
        ]
        normalized_answer = normalize(answer.text)
        found = [e for e in case.key_elements if normalize(e) in normalized_answer]

        result.passage_found = bool(ranks)
        result.rank = ranks[0] if ranks else None
        result.elements_found = f"{len(found)}/{len(case.key_elements)}"
        # Un refus est un échec, même si un mot-clé apparaît dans le texte du refus.
        result.success = bool(ranks) and not answer.refused and len(found) == len(case.key_elements)
        return result

    @staticmethod
    def _summarize(results: list[CaseResult]) -> EvaluationSummary:
        inside = [r for r in results if r.in_document]
        outside = [r for r in results if not r.in_document]
        in_scores = [r.best_score for r in inside if r.best_score is not None]
        out_scores = [r.best_score for r in outside if r.best_score is not None]
        # Le dénominateur compte TOUTES les questions, erreurs techniques incluses.
        return EvaluationSummary(
            in_doc_success=f"{sum(r.success for r in inside)}/{len(inside)}",
            relevant_passage_retrieved=f"{sum(r.passage_found for r in inside)}/{len(inside)}",
            correct_refusals=f"{sum(r.refused for r in outside)}/{len(outside)}",
            technical_errors=sum(1 for r in results if r.error),
            min_score_in_doc=min(in_scores) if in_scores else None,
            max_score_out_doc=max(out_scores) if out_scores else None,
        )
