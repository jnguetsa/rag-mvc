import pytest

from app.core.errors import UnsupportedMediaTypeError
from app.models.media_type import MediaType
from app.services.extraction.media_detector import detect_media_type

ZIP = b"PK\x03\x04" + b"\x00" * 20
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 20


@pytest.mark.parametrize(
    ("name", "head", "expected"),
    [
        ("a.pdf", b"%PDF-1.7", MediaType.PDF),
        ("a.DOCX", ZIP, MediaType.DOCX),
        ("a.docm", ZIP, MediaType.DOCX),
        ("a.doc", OLE, MediaType.DOC),
        ("a.doc", ZIP, MediaType.DOCX),  # .docx renommé en .doc
        ("a.md", b"# Titre", MediaType.MARKDOWN),
        ("a.txt", "﻿bonjour".encode("utf-16"), MediaType.TEXT),
        ("a.png", b"\x89PNG\r\n\x1a\n....", MediaType.IMAGE),
    ],
)
def test_detects(name: str, head: bytes, expected: MediaType) -> None:
    assert detect_media_type(name, head) is expected


@pytest.mark.parametrize(
    ("name", "head"),
    [
        ("a.exe", b"MZ"),
        ("a", b"x"),
        ("a.pdf", b"<html>"),
        ("a.docx", b"%PDF-1.4"),
        ("a.docx", OLE),  # docx chiffré (conteneur OLE)
        ("a.doc", b"{\\rtf1"),  # RTF renommé en .doc
        ("a.txt", b"MZ\x90\x00\x03\x00"),  # binaire renommé en .txt
        ("a.png", b"GIF89a"[:2]),
    ],
)
def test_rejects(name: str, head: bytes) -> None:
    with pytest.raises(UnsupportedMediaTypeError):
        detect_media_type(name, head)
