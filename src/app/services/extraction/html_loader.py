import asyncio

from bs4 import BeautifulSoup, Tag

from app.models.locator import Locator
from app.models.media_type import MediaType
from app.models.segment import ExtractedSegment

_HEADINGS = ["h1", "h2", "h3", "h4", "h5", "h6"]
_BLOCKS = ["p", "li", "pre", "blockquote", "tr", "figcaption", "dt", "dd"]
_NOISE = ["script", "style", "noscript", "template", "svg", "iframe", "canvas"]


def _row_text(row: Tag) -> str:
    cells = (c.get_text(" ", strip=True) for c in row.find_all(["td", "th"], recursive=False))
    return " | ".join(c for c in cells if c)


class HtmlLoader:
    """Extrait le texte visible d'une page HTML, section par section (titres h1 à h6).
    Les scripts, styles et autres éléments non textuels sont supprimés. Un tableau est
    lu ligne par ligne, cellules séparées par ' | '."""

    media_type = MediaType.HTML

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        return await asyncio.to_thread(self._load_sync, content)

    def _load_sync(self, content: bytes) -> list[ExtractedSegment]:
        soup = BeautifulSoup(content, "html.parser")  # détecte l'encodage tout seul
        for tag in soup(_NOISE):
            tag.decompose()

        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        stack: list[tuple[int, str]] = [(0, title)] if title else []
        lines: list[str] = []
        segments: list[ExtractedSegment] = []

        def flush() -> None:
            body = "\n".join(lines).strip()
            lines.clear()
            if body:
                section = " > ".join(t for _, t in stack) or None
                segments.append(ExtractedSegment(body, Locator(section=section)))

        root = soup.body or soup
        for element in root.find_all(_HEADINGS + _BLOCKS):
            if element.name in _HEADINGS:
                heading = element.get_text(" ", strip=True)
                if not heading:
                    continue
                flush()
                level = int(element.name[1])
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, heading))
                lines.append(heading)
            else:
                if element.find_parent(_BLOCKS):  # déjà inclus dans le bloc parent
                    continue
                if element.name == "tr":
                    text = _row_text(element)
                elif element.name == "pre":
                    text = element.get_text().strip()
                else:
                    text = element.get_text(" ", strip=True)
                if text:
                    lines.append(text)
        flush()
        if not segments:
            # Pages modernes dont le texte est dans des <div>/<span> sans <p> :
            # sans ce repli, elles finissaient en "Aucun texte exploitable".
            text = root.get_text("\n", strip=True)
            if text:
                section = " > ".join(t for _, t in stack[:1]) or None
                segments.append(ExtractedSegment(text, Locator(section=section)))
        return segments
