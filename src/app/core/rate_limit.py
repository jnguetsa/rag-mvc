"""Limite simple par adresse IP (fenêtre fixe), en mémoire.

Sert aux téléchargements PUBLICS (sans compte) : un parent n'atteint jamais la limite,
un script qui aspire tous les documents en boucle, si. 0 = pas de limite.
Derrière un proxy (nginx), lancer uvicorn avec --proxy-headers et
--forwarded-allow-ips, sinon toutes les requêtes semblent venir du proxy."""

import time

from app.core.errors import RateLimitedError

MAX_TRACKED = 50_000


class IpRateLimiter:
    def __init__(self, limit: int, window_seconds: int = 3600, clock=time.monotonic) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[str, tuple[float, int]] = {}

    def check(self, ip: str) -> None:
        if self._limit <= 0:
            return
        now = self._clock()
        start, count = self._hits.get(ip, (now, 0))
        if now - start >= self._window:
            start, count = now, 0
        if count >= self._limit:
            retry = int(self._window - (now - start)) + 1
            raise RateLimitedError("Trop de téléchargements. Réessayez plus tard.", retry)
        self._hits[ip] = (start, count + 1)
        if len(self._hits) > MAX_TRACKED:
            self._purge(now)

    def _purge(self, now: float) -> None:
        self._hits = {ip: v for ip, v in self._hits.items() if now - v[0] < self._window}
