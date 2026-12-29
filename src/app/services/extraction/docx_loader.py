"""Word 2007+ (.docx / .docm). python-docx ne lit que le XML : aucune macro n'est
jamais exécutée.

Ce que python-docx « tout simple » (`paragraph.text`, `doc.paragraphs`) rate, et
qui est traité ici :
- les TABLEAUX (absents de `doc.paragraphs`) : lus dans l'ordre du document ;
- les MODIFICATIONS SUIVIES : le texte inséré (<w:ins>) n'est pas dans `paragraph.text`,
  le texte supprimé (<w:delText>) ne doit pas être indexé ;
- les ZONES DE TEXTE (<w:txbxContent>), sans les dupliquer (version VML de secours) ;
- les cellules FUSIONNÉES, qui apparaissent plusieurs fois dans `row.cells`.

Non traités (choix assumé) : en-têtes/pieds de page (bruit répétitif), notes de bas
de page et commentaires, images incorporées (pas d'OCR), équations.
"""

import asyncio
import io
import re
import zipfile

from docx import Document as open_docx
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.core.errors import ExtractionError
from app.models.locator import Locator
from app.models.media_type import MediaType
from app.models.segment import ExtractedSegment, SegmentKind

_MAX_UNCOMPRESSED = 300 * 1024 * 1024  # bombe ZIP : 25 Mo compressés -> 10 Go décompressés
_GROUP_CHARS = 1500
# "Heading 1" (anglais et noms internes de Word en français), "Titre 1" (LibreOffice/
# documents localisés). "Title" (titre du document) est traité comme un niveau 1.
_HEADING_STYLE = re.compile(r"^(?:heading|titre)\s*(\d)$", re.IGNORECASE)
_T, _TAB, _BR, _CR = qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _check_archive(content: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = set(archive.namelist())
            total = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile as exc:
        raise ExtractionError("Document Word corrompu.") from exc
    if "word/document.xml" not in names:
        # Un .xlsx ou .pptx renommé en .docx est aussi une archive ZIP valide.
        raise ExtractionError("Ce fichier n'est pas un document Word.")
    if "EncryptedPackage" in names:
        raise ExtractionError("Document Word protégé par un mot de passe.")
    if total > _MAX_UNCOMPRESSED:
        raise ExtractionError("Document Word trop volumineux une fois décompressé.")


def _paragraph_text(paragraph: Paragraph) -> str:
    """Tout le texte visible du paragraphe, modifications suivies acceptées."""
    parts: list[str] = []
    for node in paragraph._p.iter(_T, _TAB, _BR, _CR):
        if any(a.tag == _FALLBACK for a in node.iterancestors()):
            continue  # doublon VML d'une zone de texte
        if node.tag == _T:
            parts.append(node.text or "")
        elif node.tag == _TAB:
            parts.append("\t")
        else:
            parts.append("\n")
    return re.sub(r"[ \t]+", " ", "".join(parts)).strip()


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style
    name = (style.name or "") if style is not None else ""
    if name.lower() in ("title", "titre"):
        return 1
    match = _HEADING_STYLE.match(name.strip())
    if match:
        return max(1, int(match.group(1)))
    # Niveau hiérarchique posé directement sur le paragraphe (ou sur son style).
    for element in (paragraph._p, getattr(style, "element", None)):
        if element is None:
            continue
        values = element.xpath("./w:pPr/w:outlineLvl/@w:val")
        if values and values[0].isdigit() and int(values[0]) < 9:
            return int(values[0]) + 1
    return None


def _table_rows(table: Table) -> list[str]:
    """Une ligne de texte par ligne de tableau. Si le tableau a un en-tête, chaque
    valeur est préfixée par son intitulé de colonne ("Prix : 12 €") : une ligne
    isolée dans un chunk reste compréhensible."""
    rows: list[list[str]] = []
    for row in table.rows:
        cells: list[str] = []
        seen: set[int] = set()
        for cell in row.cells:
            if id(cell._tc) in seen:  # cellule fusionnée horizontalement
                continue
            seen.add(id(cell._tc))
            cells.append(" ".join(_paragraph_text(p) for p in cell.paragraphs).strip())
        if any(cells):
            rows.append(cells)
    if not rows:
        return []
    header = rows[0]
    has_header = len(rows) > 1 and all(header) and len(set(header)) == len(header)
    if not has_header:
        return [" | ".join(c for c in r if c) for r in rows]
    lines = [" | ".join(header)]
    for r in rows[1:]:
        if len(r) == len(header):
            lines.append(" | ".join(f"{h} : {v}" for h, v in zip(header, r, strict=True) if v))
        else:
            lines.append(" | ".join(c for c in r if c))
    return lines


class DocxLoader:
    """Un segment par section (titres Word), comme pour Markdown. Le Locator contient
    le chemin de titres ("Contrat > Article 3 > Résiliation"). Un document sans titres
    est découpé en groupes d'environ 1500 caractères, localisés par numéros de
    paragraphes ("§ 12-30")."""

    media_type = MediaType.DOCX

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        return await asyncio.to_thread(self._load_sync, content)

    def _load_sync(self, content: bytes) -> list[ExtractedSegment]:
        _check_archive(content)
        try:
            document = open_docx(io.BytesIO(content))
        except Exception as exc:  # python-docx lève des erreurs variées (KeyError, lxml...)
            raise ExtractionError("Document Word illisible ou corrompu.") from exc

        segments: list[ExtractedSegment] = []
        stack: list[tuple[int, str]] = []
        lines: list[tuple[str, SegmentKind]] = []
        size = 0
        first_par = number = 0
        heading = ""

        def flush() -> None:
            nonlocal size, heading
            if lines:
                section = " > ".join(t for _, t in stack) or f"§ {first_par}-{number}"
                locator = Locator(section=section)
                # Texte et tableaux d'une même section : segments séparés, pour que
                # SegmentKind.TABLE reste exact. Le titre est recopié en tête de chacun
                # (un tableau sans son titre perd son sens ; un titre seul est du bruit).
                for kind in (SegmentKind.TEXT, SegmentKind.TABLE):
                    body = "\n".join(t for t, k in lines if k is kind).strip()
                    if body:
                        text = f"{heading}\n{body}" if heading else body
                        segments.append(ExtractedSegment(text, locator, kind))
            lines.clear()
            size = 0
            heading = ""

        for block in document.iter_inner_content():
            number += 1
            if not lines:
                first_par = number
            if isinstance(block, Paragraph):
                text = _paragraph_text(block)
                if not text:
                    continue
                level = _heading_level(block)
                if level is not None:
                    flush()
                    first_par = number
                    while stack and stack[-1][0] >= level:
                        stack.pop()
                    stack.append((level, text[:200]))
                    heading = text
                    continue
                new = [(text, SegmentKind.TEXT)]
            else:
                new = [(row, SegmentKind.TABLE) for row in _table_rows(block)]
            added = sum(len(t) for t, _ in new)
            if not stack and lines and size + added > _GROUP_CHARS:
                flush()
                first_par = number
            lines.extend(new)
            size += added
        flush()
        return segments
