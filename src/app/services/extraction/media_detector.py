"""Détection du format. On ne se fie pas qu'à l'extension : on contrôle aussi les
premiers octets, pour éviter qu'un fichier renommé trompe le pipeline."""

from pathlib import PurePosixPath

from app.core.errors import UnsupportedMediaTypeError
from app.models.media_type import MediaType

_EXTENSIONS: dict[str, MediaType] = {
    ".pdf": MediaType.PDF,
    ".docx": MediaType.DOCX,
    ".docm": MediaType.DOCX,  # DOCX avec macros : les macros ne sont jamais exécutées
    ".doc": MediaType.DOC,
    ".md": MediaType.MARKDOWN,
    ".markdown": MediaType.MARKDOWN,
    ".txt": MediaType.TEXT,
    ".text": MediaType.TEXT,
    ".html": MediaType.HTML,
    ".htm": MediaType.HTML,
    ".png": MediaType.IMAGE,
    ".jpg": MediaType.IMAGE,
    ".jpeg": MediaType.IMAGE,
    ".webp": MediaType.IMAGE,
    ".gif": MediaType.IMAGE,
    ".bmp": MediaType.IMAGE,
    ".tif": MediaType.IMAGE,
    ".tiff": MediaType.IMAGE,
}

_ZIP = b"PK\x03\x04"  # DOCX = archive ZIP
_OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # DOC (et XLS, PPT, MSG... : vérifié au chargement)
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_TEXTUAL = {MediaType.MARKDOWN, MediaType.TEXT, MediaType.HTML}


def _looks_like_image(head: bytes) -> bool:
    return (
        head.startswith(b"\x89PNG\r\n\x1a\n")
        or head.startswith(b"\xff\xd8\xff")
        or head.startswith((b"GIF87a", b"GIF89a"))
        or head.startswith(b"BM")
        or head.startswith((b"II*\x00", b"MM\x00*"))
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
    )


def _looks_binary(head: bytes) -> bool:
    """Un fichier texte (hors UTF-16 avec BOM) ne contient pas d'octet nul.
    Sans ce contrôle, un binaire renommé en .txt est décodé en cp1252 sans erreur
    et des milliers de caractères parasites sont indexés."""
    return not head.startswith(_UTF16_BOMS) and b"\x00" in head


def detect_media_type(filename: str, head: bytes) -> MediaType:
    """`head` : les premiers octets du fichier (1 Ko suffit)."""
    extension = PurePosixPath(filename).suffix.lower()
    media_type = _EXTENSIONS.get(extension)
    if media_type is None:
        raise UnsupportedMediaTypeError(
            f"Format non pris en charge : {extension or '(aucune extension)'}."
        )
    if media_type is MediaType.PDF and b"%PDF-" not in head:
        raise UnsupportedMediaTypeError("Le contenu n'est pas un PDF valide.")
    if media_type is MediaType.DOCX and not head.startswith(_ZIP):
        if head.startswith(_OLE2):
            raise UnsupportedMediaTypeError(
                "Fichier Word chiffré ou au format .doc renommé en .docx."
            )
        raise UnsupportedMediaTypeError("Le contenu n'est pas un document Word valide.")
    if media_type is MediaType.DOC and not head.startswith(_OLE2):
        if head.startswith(_ZIP):  # .docx renommé en .doc : cas fréquent, on l'accepte
            return MediaType.DOCX
        raise UnsupportedMediaTypeError("Le contenu n'est pas un document Word 97-2003 valide.")
    if media_type is MediaType.IMAGE and not _looks_like_image(head):
        raise UnsupportedMediaTypeError("Le contenu n'est pas une image valide.")
    if media_type in _TEXTUAL and _looks_binary(head):
        raise UnsupportedMediaTypeError("Le contenu n'est pas un fichier texte.")
    return media_type
