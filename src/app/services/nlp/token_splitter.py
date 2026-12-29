import asyncio
from collections.abc import Sequence

from langchain_text_splitters import RecursiveCharacterTextSplitter
from transformers import AutoTokenizer

from app.models.segment import ExtractedSegment


class TokenTextSplitter:
    """Découpe en TOKENS du modèle d'embedding (et non en caractères), exactement
    comme votre script d'indexation. Chaque morceau garde le Locator et le
    SegmentKind du segment d'origine : on sait donc toujours citer la page/section."""

    def __init__(self, model_name: str, chunk_tokens: int, chunk_overlap: int) -> None:
        tokenizer = AutoTokenizer.from_pretrained(model_name)
        self._splitter = RecursiveCharacterTextSplitter.from_huggingface_tokenizer(
            tokenizer, chunk_size=chunk_tokens, chunk_overlap=chunk_overlap
        )

    async def split(self, segments: Sequence[ExtractedSegment]) -> list[ExtractedSegment]:
        return await asyncio.to_thread(self._split_sync, segments)

    def _split_sync(self, segments: Sequence[ExtractedSegment]) -> list[ExtractedSegment]:
        pieces: list[ExtractedSegment] = []
        for segment in segments:
            for text in self._splitter.split_text(segment.text):
                if text.strip():
                    pieces.append(ExtractedSegment(text, segment.locator, segment.kind))
        return pieces
