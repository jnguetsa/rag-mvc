from enum import StrEnum


class MediaType(StrEnum):
    """Formats de fichiers pris en charge par l'ingestion."""

    PDF = "pdf"
    DOCX = "docx"  # Word 2007+ (Office Open XML)
    DOC = "doc"  # Word 97-2003 (binaire), converti en DOCX par LibreOffice
    MARKDOWN = "markdown"
    TEXT = "text"
    HTML = "html"
    IMAGE = "image"
