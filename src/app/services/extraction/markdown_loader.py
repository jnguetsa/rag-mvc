import re

from app.models.locator import Locator
from app.models.media_type import MediaType
from app.models.segment import ExtractedSegment
from app.services.extraction._encoding import decode_text

_FRONT_MATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.DOTALL)
_FENCE = re.compile(r"^\s*(`{3}|~{3})")  # début/fin d'un bloc de code
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


class MarkdownLoader:
    """Un segment par section (délimitée par les titres). Le Locator contient le chemin
    de titres ("Installation > Linux"), ce qui permet de citer précisément la section.
    Les lignes commençant par # à l'intérieur d'un bloc de code ne sont pas des titres."""

    media_type = MediaType.MARKDOWN

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        text = _FRONT_MATTER.sub("", decode_text(content), count=1)

        segments: list[ExtractedSegment] = []
        stack: list[tuple[int, str]] = []  # (niveau, titre)
        lines: list[str] = []
        in_fence = False

        def flush() -> None:
            body = "\n".join(lines).strip()
            lines.clear()
            if body:
                section = " > ".join(title for _, title in stack) or None
                segments.append(ExtractedSegment(body, Locator(section=section)))

        for line in text.splitlines():
            if _FENCE.match(line):
                in_fence = not in_fence
            match = None if in_fence else _HEADING.match(line)
            if match:
                flush()  # clôt la section précédente avec SON chemin de titres
                level, title = len(match.group(1)), match.group(2)
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, title))
            lines.append(line)
        flush()
        return segments
