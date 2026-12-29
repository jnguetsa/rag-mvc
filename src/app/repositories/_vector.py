from collections.abc import Sequence


def to_vector_literal(vector: Sequence[float]) -> str:
    """Format texte attendu par pgvector : '[0.1,0.2,...]' (utilisé avec `%s::vector`)."""
    return "[" + ",".join(f"{x:.8g}" for x in vector) + "]"
