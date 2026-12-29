"""Rejoue un jeu de questions et écrit un rapport JSON.

    python scripts/run_evaluation.py cases.json --out report.json --space <idEspace> [--delay 2]
    (--space est répétable : un par espace SJDOC lisible)

Format de cases.json :
    [{"id": 1, "type": "factuelle", "question": "...", "expected_source": "contrat.docx",
      "expected_pages": [], "key_elements": ["30 jours"]},
     {"id": 2, "type": "hors_corpus", "question": "...", "expected_source": null}]
"""

import argparse
import asyncio
import dataclasses
import json
from pathlib import Path

from app.core.config import Settings
from app.core.container import build_container
from app.models.evaluation import EvaluationCase
from app.models.principal import Principal
from app.services.evaluation_service import EvaluationService


def load_cases(path: Path) -> list[EvaluationCase]:
    return [
        EvaluationCase(
            id=c["id"],
            type=c.get("type", ""),
            question=c["question"],
            expected_source=c.get("expected_source"),
            expected_pages=tuple(c.get("expected_pages", ())),
            key_elements=tuple(c.get("key_elements", ())),
        )
        for c in json.loads(path.read_text(encoding="utf-8"))
    ]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("cases", type=Path)
    parser.add_argument("--out", type=Path, default=Path("evaluation_report.json"))
    parser.add_argument(
        "--space", type=int, action="append", required=True, help="idEspace SJDOC lisible"
    )
    parser.add_argument("--delay", type=float, default=0.0)
    args = parser.parse_args()

    container = await build_container(Settings())
    principal = Principal("evaluation", readable=frozenset(args.space))
    try:
        report = await EvaluationService(container.answers, args.delay).run(
            load_cases(args.cases), principal
        )
    finally:
        await container.close()
    args.out.write_text(
        json.dumps(dataclasses.asdict(report), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(dataclasses.asdict(report.summary), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
