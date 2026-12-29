"""Dépendances FastAPI : comment un contrôleur obtient ses services et l'utilisateur."""

from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.errors import AuthenticationError
from app.models.principal import Principal

if TYPE_CHECKING:
    from app.core.container import Container

# auto_error=False : on lève NOTRE erreur (401 + WWW-Authenticate), pas le 403 de FastAPI.
_bearer = HTTPBearer(auto_error=False)


def get_container(request: Request) -> "Container":
    return request.app.state.container


async def get_principal(
    container: Annotated["Container", Depends(get_container)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    """L'identité vient du jeton SJDOC, les droits du backend SJDOC :
    JAMAIS d'un paramètre de la requête."""
    if credentials is None:
        raise AuthenticationError("Authentification requise.")
    return await container.access.resolve(credentials.credentials)


AppContainer = Annotated["Container", Depends(get_container)]
CurrentUser = Annotated[Principal, Depends(get_principal)]
