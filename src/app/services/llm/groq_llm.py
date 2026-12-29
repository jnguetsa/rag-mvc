import logging
from collections.abc import AsyncIterator

import groq
from groq import AsyncGroq
from pydantic import SecretStr

from app.core.errors import LLMUnavailableError

logger = logging.getLogger(__name__)


class GroqLLM:
    """SDK Groq officiel, sans LangChain (une couche de moins, des exceptions typées).

    Le SDK réessaie DÉJÀ les erreurs 429/5xx/réseau en respectant l'en-tête
    `retry-after` (max_retries). L'ancienne boucle maison (15 s, 30 s, 45 s) s'ajoutait
    aux nouvels essais de ChatGroq et pouvait bloquer une requête HTTP 90 s ou plus."""

    def __init__(
        self,
        model: str,
        api_key: SecretStr,
        *,
        temperature: float = 0.0,
        max_retries: int = 3,
        timeout: float = 60.0,
    ) -> None:
        self._client = AsyncGroq(
            api_key=api_key.get_secret_value(), max_retries=max_retries, timeout=timeout
        )
        self._model = model
        self._temperature = temperature

    async def complete(self, system: str, user: str) -> str:
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                temperature=self._temperature,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
        except groq.APIError as exc:  # 4xx/5xx, délai, réseau (après les nouvels essais)
            logger.exception("Échec de l'appel au LLM")
            # Message générique : on ne révèle pas les détails internes au client.
            raise LLMUnavailableError("Le service de génération est indisponible.") from exc
        return response.choices[0].message.content or ""

    async def stream(self, system: str, user: str) -> AsyncIterator[str]:
        """Réponse en flux (stream=True). Les nouvels essais du SDK ne s'appliquent qu'à
        l'ouverture du flux : une coupure au milieu remonte en LLMUnavailableError."""
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                temperature=self._temperature,
                stream=True,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
            async for chunk in response:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except groq.APIError as exc:
            logger.exception("Échec du flux LLM")
            raise LLMUnavailableError("Le service de génération est indisponible.") from exc

    async def aclose(self) -> None:
        await self._client.close()
