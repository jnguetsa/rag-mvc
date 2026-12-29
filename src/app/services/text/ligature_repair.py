"""Réparation des ligatures (fi, ff, fl, ffi, ffl) devenues le caractère nul \\x00.

Principe : pour chaque mot contenant des \\x00, on teste toutes les combinaisons de
ligatures et on garde celle qui donne un mot déjà présent ailleurs dans le corpus."""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from itertools import product

from app.models.segment import ExtractedSegment

LIGATURES = ("fi", "ff", "fl", "ffi", "ffl")
_TOKEN = re.compile(r"[\w\x00]+")
_MAX_NULS_PER_WORD = 3  # 5**3 = 125 combinaisons au maximum


def build_vocabulary(texts: Iterable[str]) -> Counter[str]:
    vocab: Counter[str] = Counter()
    for text in texts:
        for word in _TOKEN.findall(text):
            if "\x00" not in word:
                vocab[word.lower()] += 1
    return vocab


def repair_word(word: str, vocab: Counter[str]) -> str:
    nul_count = word.count("\x00")
    if nul_count > _MAX_NULS_PER_WORD:  # texte illisible : on n'insiste pas
        return word.replace("\x00", "")
    best: str | None = None
    best_score = 0
    for combo in product(LIGATURES, repeat=nul_count):
        candidate = word
        for ligature in combo:
            candidate = candidate.replace("\x00", ligature, 1)
        score = vocab.get(candidate.lower(), 0)
        if score > best_score:
            best, best_score = candidate, score
    return best if best else word.replace("\x00", "fi")


def repair_text(text: str, vocab: Counter[str]) -> str:
    repaired = _TOKEN.sub(
        lambda m: repair_word(m.group(), vocab) if "\x00" in m.group() else m.group(),
        text,
    )
    return repaired.replace("\x00", "")  # filet de sécurité (PostgreSQL refuse \x00)


def repair_segments(segments: list[ExtractedSegment]) -> list[ExtractedSegment]:
    """Répare tous les segments d'un document (le vocabulaire est celui du document)."""
    if not any("\x00" in s.text for s in segments):
        return segments
    vocab = build_vocabulary(s.text for s in segments)
    return [replace(s, text=repair_text(s.text, vocab)) for s in segments]
