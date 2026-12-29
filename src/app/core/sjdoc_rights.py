"""Client HTTP du backend SJDOC : seule source des droits sur les documents."""

import logging
from typing import Any

import httpx

from app.core.errors import AuthenticationError, RightsUnavailableError
from app.core.security import Rights

logger = logging.getLogger(__name__)

RIGHTS_PATH = "/sjdoc/rbac/me/espaces-lisibles"
MAX_SPACES = 100_000  # garde-fou contre une réponse aberrante


def _space_ids(payload: dict[str, Any], key: str) -> frozenset[int]:
    raw = payload.get(key)
    if not isinstance(raw, list) or len(raw) > MAX_SPACES:
        raise ValueError(f"`{key}` doit être une liste")
    # bool est un int en Python : true ne doit pas devenir l'espace 1.
    if not all(type(x) is int and x > 0 for x in raw):
        raise ValueError(f"`{key}` doit contenir des entiers positifs")
    return frozenset(raw)


class SjdocRightsClient:
    """Appelle le backend AVEC le jeton de l'utilisateur : le backend vérifie lui-même
    le jeton et le compte (désactivé -> 401). Tout autre problème -> 503 : on refuse."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def rights(self, token: str) -> Rights:
        try:
            response = await self._client.get(
                RIGHTS_PATH, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as exc:
            logger.warning("Backend SJDOC injoignable : %s", type(exc).__name__)
            raise RightsUnavailableError("Service des droits indisponible.") from exc

        if response.status_code == 401:
            raise AuthenticationError("Jeton refusé par SJDOC (compte désactivé ?).")
        if response.status_code != 200:
            logger.warning("Backend SJDOC : statut %s sur %s", response.status_code, RIGHTS_PATH)
            raise RightsUnavailableError("Service des droits indisponible.")
        try:
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("objet JSON attendu")
            common = payload.get("depotCommun", False)
            if type(common) is not bool:
                raise ValueError("`depotCommun` doit être un booléen")
            return Rights(_space_ids(payload, "lecture"), _space_ids(payload, "depot"), common)
        except ValueError as exc:
            logger.error("Réponse inattendue de SJDOC sur %s : %s", RIGHTS_PATH, exc)
            raise RightsUnavailableError("Service des droits indisponible.") from exc
