from app.models.segment import ExtractedSegment
from app.services.text.ligature_repair import repair_segments, repair_text


def test_repairs_with_document_vocabulary() -> None:
    segments = [
        ExtractedSegment("Le fichier est officiel. La difficulté est réelle."),
        ExtractedSegment("Ce \x00chier o\x00ciel pose une di\x00culté."),
    ]
    repaired = repair_segments(segments)
    assert repaired[1].text == "Ce fichier officiel pose une difficulté."


def test_never_leaves_nul_bytes() -> None:
    assert "\x00" not in repair_text("a\x00\x00\x00\x00b", {})
