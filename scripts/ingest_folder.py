"""Indexe un dossier en direct (sans passer par la file d'attente ni par SJDOC).

python scripts/ingest_folder.py ./docs --space 0            # corpus commun (public)
python scripts/ingest_folder.py ./docs --space 1            # dans l'espace SJDOC n° 1
python scripts/ingest_folder.py ./docs --space 1 --replace  # écraser les versions modifiées

Documents publics (règlement, emplois du temps...) : --space 0, le corpus commun.
⚠️ Le script ne demande PAS les droits au backend : il agit avec ceux de l'opérateur qui
a accès au serveur. Vérifiez l'idEspace dans SJDOC avant de lancer.
"""

import argparse
import asyncio
import logging
from pathlib import Path

from app.core.config import Settings
from app.core.container import build_container
from app.core.errors import DomainError
from app.models.principal import Principal

SUPPORTED = {
    ".pdf",
    ".docx",
    ".docm",
    ".doc",
    ".md",
    ".markdown",
    ".txt",
    ".text",
    ".html",
    ".htm",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--space", type=int, required=True, help="idEspace SJDOC ; 0 = corpus commun"
    )
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()

    container = await build_container(Settings())
    if args.space < 0:
        parser.error("--space doit être un idEspace SJDOC, ou 0 pour le corpus commun")
    # Droits de l'opérateur qui lance le script : dépôt dans l'espace visé, rien d'autre.
    principal = Principal(
        user_id="cli", readable=frozenset({args.space}), writable=frozenset({args.space})
    )
    ok = skipped = failed = 0
    try:
        for path in sorted(p for p in args.folder.rglob("*") if p.is_file()):
            if path.suffix.lower() not in SUPPORTED or path.name.startswith("~$"):
                continue  # ~$xxx.docx : fichiers de verrou de Word
            relative = path.relative_to(args.folder).as_posix()
            try:
                result = await container.documents.ingest_as(
                    principal,
                    path.read_bytes(),
                    relative,
                    space_id=args.space,
                    replace=args.replace,
                )
            except DomainError as exc:
                failed += 1
                print(f"ÉCHEC   {relative} : {exc}")
                continue
            if result.skipped:
                skipped += 1
                print(f"inchangé {relative}")
            else:
                ok += 1
                print(f"indexé  {relative} ({result.chunks_count} chunks)")
    finally:
        await container.close()
    print(f"\n{ok} indexé(s), {skipped} inchangé(s), {failed} échec(s)")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
