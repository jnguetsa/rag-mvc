"""Jeton SJDOC, client des droits et cache : sans réseau (httpx.MockTransport)."""

import asyncio
import time

import httpx
import jwt
import pytest
from fakes import FakeRights

from app.core.errors import AuthenticationError, RightsUnavailableError
from app.core.security import AccessResolver, JwtAuthenticator, Rights
from app.core.sjdoc_rights import RIGHTS_PATH, SjdocRightsClient

SECRET = "s" * 48


def _jwt(sub="10", **extra) -> str:
    return jwt.encode({"sub": sub, "exp": int(time.time()) + 600, "iss": "sjdoc", **extra}, SECRET)


def _client(handler) -> SjdocRightsClient:
    return SjdocRightsClient(
        httpx.AsyncClient(base_url="http://sjdoc.test", transport=httpx.MockTransport(handler))
    )


# --- JwtAuthenticator -----------------------------------------------------------------
def test_issuer_is_mandatory() -> None:
    with pytest.raises(ValueError):
        JwtAuthenticator(SECRET, issuer="")


def test_token_without_iss_or_with_alg_none_is_rejected() -> None:
    auth = JwtAuthenticator(SECRET, issuer="sjdoc")
    assert auth.user_id(_jwt()) == "10"
    no_iss = jwt.encode({"sub": "10", "exp": int(time.time()) + 600}, SECRET)
    unsigned = jwt.encode(
        {"sub": "10", "exp": int(time.time()) + 600, "iss": "sjdoc"}, None, "none"
    )
    for bad in (no_iss, unsigned, "abc"):
        with pytest.raises(AuthenticationError):
            auth.user_id(bad)


# --- SjdocRightsClient --------------------------------------------------------------------
async def test_forwards_the_user_token_and_parses_lists() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"], seen["auth"] = request.url.path, request.headers["authorization"]
        return httpx.Response(200, json={"lecture": [1, 2, 3], "depot": [2]})

    rights = await _client(handler).rights("JETON")
    assert seen == {"path": RIGHTS_PATH, "auth": "Bearer JETON"}
    assert rights == Rights(frozenset({1, 2, 3}), frozenset({2}))


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(401), AuthenticationError),
        (httpx.Response(403), RightsUnavailableError),
        (httpx.Response(500), RightsUnavailableError),
        (httpx.Response(302, headers={"location": "http://ailleurs"}), RightsUnavailableError),
        (httpx.Response(200, text="pas du json"), RightsUnavailableError),
        (httpx.Response(200, json=[1, 2]), RightsUnavailableError),
        (httpx.Response(200, json={"lecture": [1]}), RightsUnavailableError),  # depot absent
        (httpx.Response(200, json={"lecture": [True], "depot": []}), RightsUnavailableError),
        (httpx.Response(200, json={"lecture": ["1"], "depot": []}), RightsUnavailableError),
        (httpx.Response(200, json={"lecture": [0], "depot": []}), RightsUnavailableError),
    ],
)
async def test_anything_unexpected_is_refused(response, error) -> None:
    with pytest.raises(error):
        await _client(lambda _: response).rights("J")


async def test_network_failure_is_503() -> None:
    def handler(request):
        raise httpx.ConnectTimeout("délai", request=request)

    with pytest.raises(RightsUnavailableError):
        await _client(handler).rights("J")


# --- AccessResolver (cache) ---------------------------------------------------------------
class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _resolver(rights: FakeRights, clock: Clock, ttl: float = 30, max_entries: int = 100):
    return AccessResolver(
        JwtAuthenticator(SECRET, issuer="sjdoc"),
        rights,
        ttl_seconds=ttl,
        max_entries=max_entries,
        clock=clock,
    )


async def test_cache_expires_and_failures_are_not_cached() -> None:
    rights, clock = FakeRights({"10": ({1, 2}, {2})}), Clock()
    resolver = _resolver(rights, clock)
    principal = await resolver.resolve(_jwt())
    assert principal.user_id == "10" and principal.can_read(1) and principal.can_write(2)
    assert not principal.can_write(1)
    await resolver.resolve(_jwt())
    assert rights.calls == 1

    clock.now = 31  # retrait de droit dans SJDOC : visible après le délai du cache
    rights.by_user["10"] = ({1}, set())
    assert not (await resolver.resolve(_jwt())).can_read(2)
    assert rights.calls == 2

    clock.now = 70
    rights.error = RightsUnavailableError("panne")
    with pytest.raises(RightsUnavailableError):
        await resolver.resolve(_jwt())
    rights.error = None
    await resolver.resolve(_jwt())
    assert rights.calls == 4  # l'échec n'a pas été gardé


async def test_concurrent_requests_make_one_backend_call() -> None:
    class Slow(FakeRights):
        async def rights(self, token):
            await asyncio.sleep(0.01)
            return await super().rights(token)

    rights = Slow({"10": ({1}, set())})
    resolver = _resolver(rights, Clock())
    await asyncio.gather(*(resolver.resolve(_jwt()) for _ in range(20)))
    assert rights.calls == 1


async def test_cache_is_bounded_and_ttl_is_capped() -> None:
    rights = FakeRights({str(i): ({1}, set()) for i in range(1, 6)})
    resolver = _resolver(rights, Clock(), max_entries=2)
    for i in range(1, 6):
        await resolver.resolve(_jwt(sub=str(i)))
    await resolver.resolve(_jwt(sub="1"))  # évincé : nouvel appel
    assert rights.calls == 6
    with pytest.raises(ValueError):
        _resolver(rights, Clock(), ttl=600)


async def test_common_corpus_is_always_readable_and_writable_only_with_depot_commun() -> None:
    clock = Clock()
    member = await _resolver(FakeRights({"10": ({2}, set())}), clock).resolve(_jwt())
    assert member.can_read(0) and not member.can_write(0)
    admin = await _resolver(FakeRights({"10": ({2}, {2}, True)}), clock).resolve(_jwt())
    assert admin.can_write(0) and admin.can_write(2)


async def test_depot_commun_must_be_a_boolean() -> None:
    ok = await _client(
        lambda _: httpx.Response(200, json={"lecture": [1], "depot": [], "depotCommun": True})
    ).rights("J")
    assert ok.common_write is True
    old = await _client(lambda _: httpx.Response(200, json={"lecture": [1], "depot": []})).rights(
        "J"
    )
    assert old.common_write is False  # backend sans l'indicateur : personne n'écrit dans le commun
    with pytest.raises(RightsUnavailableError):
        await _client(
            lambda _: httpx.Response(200, json={"lecture": [], "depot": [], "depotCommun": "oui"})
        ).rights("J")


def test_rate_limiter_window() -> None:
    from app.core.errors import RateLimitedError
    from app.core.rate_limit import IpRateLimiter

    clock = Clock()
    limiter = IpRateLimiter(2, 3600, clock)
    limiter.check("a")
    limiter.check("a")
    limiter.check("b")  # noqa: E702
    with pytest.raises(RateLimitedError):
        limiter.check("a")
    clock.now = 3600
    limiter.check("a")
    IpRateLimiter(0).check("a")  # 0 = pas de limite
