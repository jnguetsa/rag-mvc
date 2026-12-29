"""Word 97-2003 (.doc, binaire). Aucune bibliothèque Python fiable ne lit ce format :
on le convertit en .docx avec LibreOffice (mode headless), puis on réutilise DocxLoader.

DÉSACTIVÉ PAR DÉFAUT (ENABLE_LEGACY_DOC=false). LibreOffice est un gros programme
en C++ qui parse un format binaire complexe : c'est une surface d'attaque réelle face
à des fichiers déposés par des utilisateurs. Si vous l'activez : conteneur dédié,
utilisateur sans privilèges, pas d'accès réseau, et LibreOffice tenu à jour.
Les macros ne sont pas exécutées lors d'une conversion headless (sécurité des macros
au niveau par défaut), mais ne comptez pas que là-dessus."""

import asyncio
import shutil
import tempfile
from pathlib import Path

from app.core.errors import ExtractionError
from app.models.media_type import MediaType
from app.models.segment import ExtractedSegment
from app.services.extraction.docx_loader import DocxLoader

_TIMEOUT_SECONDS = 120


class LegacyDocLoader:
    media_type = MediaType.DOC

    def __init__(self, docx_loader: DocxLoader, soffice: str = "soffice") -> None:
        self._docx = docx_loader
        self._soffice = soffice
        # Une seule conversion à la fois : LibreOffice consomme beaucoup de mémoire.
        self._lock = asyncio.Lock()

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        async with self._lock:
            docx = await self._convert(content)
        return await self._docx.load(docx, filename)

    async def _convert(self, content: bytes) -> bytes:
        if shutil.which(self._soffice) is None:
            raise ExtractionError("Conversion .doc indisponible (LibreOffice absent).")
        with tempfile.TemporaryDirectory(prefix="rag-doc-") as tmp:
            work = Path(tmp)
            source = work / "input.doc"  # nom fixe : jamais le nom fourni par le client
            source.write_bytes(content)
            process = await asyncio.create_subprocess_exec(
                self._soffice,
                f"-env:UserInstallation=file://{work / 'profile'}",  # profil jetable
                "--headless",
                "--norestore",
                "--nolockcheck",
                "--convert-to",
                "docx:MS Word 2007 XML",
                "--outdir",
                str(work),
                str(source),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(process.wait(), _TIMEOUT_SECONDS)
            except TimeoutError as exc:
                process.kill()
                await process.wait()
                raise ExtractionError("Conversion .doc trop longue (fichier piégé ?).") from exc
            target = work / "input.docx"
            if process.returncode != 0 or not target.exists():
                raise ExtractionError("Document Word 97-2003 illisible ou chiffré.")
            return target.read_bytes()
