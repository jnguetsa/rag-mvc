import unicodedata


def normalize(text: str) -> str:
    """Minuscules sans accents : 'Recréé' -> 'recree'."""
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
