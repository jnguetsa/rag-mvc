import asyncio
import base64
import io
import logging

import groq
from groq import AsyncGroq
from PIL import Image
from pydantic import SecretStr

from app.core.errors import LLMUnavailableError

logger = logging.getLogger(__name__)

_PROMPT = (
    "Décris cette image de façon factuelle et détaillée, en français. "
    "Transcris tout texte visible. Pour un schéma ou un graphique, explique ce qu'il "
    "représente (éléments, relations, valeurs). N'invente rien."
)
# Groq refuse les images encodées en base64 au-delà de 4 Mo. Un PNG de 2500 px
# (photo) dépasse souvent cette limite : on envoie un JPEG réduit si besoin.
_MAX_BASE64_BYTES = 4 * 1024 * 1024


def _fit_for_api(image: bytes, mime_type: str) -> tuple[bytes, str]:
    if len(image) * 4 / 3 < _MAX_BASE64_BYTES * 0.95:
        return image, mime_type
    with Image.open(io.BytesIO(image)) as img:
        img = img.convert("RGB")
        for side, quality in ((2048, 85), (1600, 80), (1200, 75), (800, 70)):
            img.thumbnail((side, side))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=quality)
            if out.tell() * 4 / 3 < _MAX_BASE64_BYTES * 0.95:
                return out.getvalue(), "image/jpeg"
    raise LLMUnavailableError("Image impossible à réduire pour le service de description.")


class GroqVisionDescriber:
    """Décrit une image avec un modèle de vision. Optionnel : à activer en renseignant
    VISION_LLM_MODEL avec un modèle de vision disponible chez votre fournisseur."""

    def __init__(self, model: str, api_key: SecretStr, *, timeout: float = 60.0) -> None:
        self._client = AsyncGroq(api_key=api_key.get_secret_value(), timeout=timeout)
        self._model = model

    async def describe(self, image: bytes, mime_type: str) -> str:
        image, mime_type = await asyncio.to_thread(_fit_for_api, image, mime_type)
        data = base64.b64encode(image).decode("ascii")
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                temperature=0.0,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": _PROMPT},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{mime_type};base64,{data}"},
                            },
                        ],
                    }
                ],
            )
        except groq.APIError as exc:
            logger.exception("Échec de la description d'image")
            raise LLMUnavailableError(
                "Le service de description d'image est indisponible."
            ) from exc
        return response.choices[0].message.content or ""

    async def aclose(self) -> None:
        await self._client.close()
