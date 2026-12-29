from collections.abc import Iterable

from app.core.errors import UnsupportedMediaTypeError
from app.models.media_type import MediaType
from app.services.interfaces import DocumentLoader


class LoaderRegistry:
    """Associe un MediaType à son loader. Ajouter un format = enregistrer un loader."""

    def __init__(self, loaders: Iterable[DocumentLoader]) -> None:
        self._by_type: dict[MediaType, DocumentLoader] = {
            loader.media_type: loader for loader in loaders
        }

    def for_media_type(self, media_type: MediaType) -> DocumentLoader:
        try:
            return self._by_type[media_type]
        except KeyError:
            raise UnsupportedMediaTypeError(
                f"Aucun loader enregistré pour le format '{media_type}'."
            ) from None

    @property
    def supported(self) -> frozenset[MediaType]:
        return frozenset(self._by_type)
