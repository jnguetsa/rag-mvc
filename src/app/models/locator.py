from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Locator:
    """Localise un passage dans son document, pour pouvoir le citer.

    - PDF            : page (numérotée à partir de 1)
    - Word, Markdown,
      HTML           : chemin de titres, ex. "Installation > Linux"
                       (Word n'a pas de pages stables : la pagination dépend du rendu)
    - TXT            : plage de lignes, ex. "lignes 10-42"
    - Image          : "image - texte OCR" ou "image - description"
    """

    page: int | None = None
    section: str | None = None

    def label(self) -> str:
        parts: list[str] = []
        if self.page is not None:
            parts.append(f"p. {self.page}")
        if self.section:
            parts.append(self.section)
        return ", ".join(parts) or "document"
