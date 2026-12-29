"""Authentification et droits : le jeton vient du backend SJDOC, les droits aussi.

1. JwtAuthenticator vérifie LOCALEMENT le JWT émis par SJDOC (HS256, même JWT_SECRET,
   `iss` = JWT_ISSUER, `sub` = identifiant de l'utilisateur). Un jeton faux ou expiré
   n'atteint jamais le backend.
2. AccessResolver demande ensuite au backend les droits de CET utilisateur
   (GET /sjdoc/rbac/me/espaces-lisibles, avec le même en-tête Authorization) et les
   garde en cache quelques secondes. Le jeton ne contient AUCUN droit : un droit retiré
   dans SJDOC disparaît du RAG au plus tard à l'expiration du cache."""

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Protocol

import jwt
from jwt import InvalidTokenError

from app.core.errors import AuthenticationError
from app.models.principal import COMMON_SPACE, Principal


class JwtAuthenticator:
    """Valide un JWT SJDOC. Revendications exigées : `sub`, `exp`, `iss` (et `aud` si
    configurée). L'algorithme vient de la configuration, jamais du jeton."""

    def __init__(
        self,
        secret: str,
        algorithm: str = "HS256",
        *,
        issuer: str,
        audience: str | None = None,
    ) -> None:
        if not issuer:
            raise ValueError("JWT_ISSUER est obligatoire (sjdoc par défaut côté backend).")
        self._secret = secret
        self._algorithm = algorithm
        self._issuer = issuer
        self._audience = audience

    def user_id(self, token: str) -> str:
        required = ["exp", "sub", "iss"] + (["aud"] if self._audience else [])
        try:
            payload = jwt.decode(
                token,
                self._secret,
                algorithms=[self._algorithm],  # liste explicite : jamais celle du jeton
                audience=self._audience,
                issuer=self._issuer,
                options={"require": required},
                leeway=30,
            )
        except InvalidTokenError as exc:
            raise AuthenticationError("Jeton invalide ou expiré.") from exc
        sub = payload["sub"]
        if not isinstance(sub, str) or not sub.isdigit():
            # SJDOC émet sub = String(userId) : tout autre format vient d'ailleurs.
            raise AuthenticationError("Jeton invalide ou expiré.")
        return sub


@dataclass(frozen=True, slots=True)
class Rights:
    """Réponse du backend : { lecture: number[], depot: number[], depotCommun: boolean }."""

    readable: frozenset[int]
    writable: frozenset[int]
    common_write: bool = False


class RightsProvider(Protocol):
    async def rights(self, token: str) -> Rights:
        """AuthenticationError si le backend renvoie 401 ; RightsUnavailableError sinon."""
        ...


class AccessResolver:
    """Jeton -> Principal. Cache par utilisateur (clé : `sub` vérifié), borné en taille.
    Les échecs ne sont JAMAIS mis en cache."""

    def __init__(
        self,
        authenticator: JwtAuthenticator,
        provider: RightsProvider,
        *,
        ttl_seconds: float = 30.0,
        max_entries: int = 10_000,
        clock=time.monotonic,
    ) -> None:
        if not 0 <= ttl_seconds <= 60:
            raise ValueError("RIGHTS_CACHE_SECONDS doit être entre 0 et 60.")
        self._authenticator = authenticator
        self._provider = provider
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._cache: OrderedDict[str, tuple[float, Rights]] = OrderedDict()
        self._inflight: dict[str, asyncio.Future[Rights]] = {}

    async def resolve(self, token: str) -> Principal:
        user_id = self._authenticator.user_id(token)
        rights = self._cached(user_id)
        if rights is None:
            rights = await self._fetch_once(user_id, token)
        # Le corpus commun est lisible par tous ; on n'y écrit qu'avec `depotCommun`.
        writable = rights.writable | {COMMON_SPACE} if rights.common_write else rights.writable
        return Principal(
            user_id=user_id, readable=rights.readable | {COMMON_SPACE}, writable=writable
        )

    async def _fetch_once(self, user_id: str, token: str) -> Rights:
        """Une rafale de requêtes du même utilisateur = UN appel au backend."""
        pending = self._inflight.get(user_id)
        if pending is None:
            pending = asyncio.ensure_future(self._provider.rights(token))
            self._inflight[user_id] = pending
            try:
                rights = await asyncio.shield(pending)
            finally:
                self._inflight.pop(user_id, None)
            self._store(user_id, rights)
            return rights
        return await asyncio.shield(pending)

    def _cached(self, user_id: str) -> Rights | None:
        entry = self._cache.get(user_id)
        if entry is None:
            return None
        expires_at, rights = entry
        if self._clock() >= expires_at:
            del self._cache[user_id]
            return None
        return rights

    def _store(self, user_id: str, rights: Rights) -> None:
        if self._ttl <= 0:
            return
        self._cache[user_id] = (self._clock() + self._ttl, rights)
        self._cache.move_to_end(user_id)
        while len(self._cache) > self._max:
            self._cache.popitem(last=False)
