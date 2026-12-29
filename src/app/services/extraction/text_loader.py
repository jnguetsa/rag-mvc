from collections.abc import Iterator

from app.models.locator import Locator
from app.models.media_type import MediaType
from app.models.segment import ExtractedSegment
from app.services.extraction._encoding import decode_text

_GROUP_CHARS = 1500  # taille cible d'un segment (le découpeur affinera ensuite)


def _paragraphs(text: str) -> Iterator[tuple[int, int, str]]:
    """Génère (première ligne, dernière ligne, texte) pour chaque paragraphe."""
    paragraph: list[str] = []
    start = 1
    number = 0
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            if not paragraph:
                start = number
            paragraph.append(line)
        elif paragraph:
            yield start, number - 1, "\n".join(paragraph)
            paragraph = []
    if paragraph:
        yield start, number, "\n".join(paragraph)


class TextLoader:
    """Regroupe les paragraphes en segments d'environ 1500 caractères. Le Locator
    indique la plage de lignes ("lignes 10-42"), ce qui rend les citations vérifiables."""

    media_type = MediaType.TEXT

    async def load(self, content: bytes, filename: str) -> list[ExtractedSegment]:
        text = decode_text(content)
        segments: list[ExtractedSegment] = []
        group: list[str] = []
        first = last = size = 0

        def flush() -> None:
            nonlocal group, size
            if group:
                segments.append(
                    ExtractedSegment("\n\n".join(group), Locator(section=f"lignes {first}-{last}"))
                )
            group, size = [], 0

        for start, end, paragraph in _paragraphs(text):
            if group and size + len(paragraph) > _GROUP_CHARS:
                flush()
            if not group:
                first = start
            group.append(paragraph)
            last = end
            size += len(paragraph) + 2
        flush()
        return segments
