from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class EvaluationCase:
    """Une question de test. `expected_source is None` = question HORS corpus
    (la bonne réponse est un refus)."""

    id: int
    type: str
    question: str
    expected_source: str | None = None
    expected_pages: tuple[int, ...] = ()
    key_elements: tuple[str, ...] = ()

    @property
    def in_document(self) -> bool:
        return self.expected_source is not None


@dataclass(slots=True)
class CaseResult:
    case_id: int
    type: str
    question: str
    in_document: bool
    success: bool
    answer: str = ""
    passage_found: bool = False
    rank: int | None = None
    elements_found: str = ""
    refused: bool = False
    best_score: float | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class EvaluationSummary:
    in_doc_success: str
    relevant_passage_retrieved: str
    correct_refusals: str
    technical_errors: int
    min_score_in_doc: float | None
    max_score_out_doc: float | None


@dataclass(slots=True)
class EvaluationReport:
    results: list[CaseResult] = field(default_factory=list)
    summary: EvaluationSummary | None = None
