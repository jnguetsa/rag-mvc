"""Fichiers d'origine des documents, sur le disque du serveur.

Derrière l'interface `FileStore` (services/interfaces.py) : le jour où un seul disque
ne suffit plus, on écrit une implémentation compatible S3 (SeaweedFS, Garage...) sans
toucher aux services. Clé = identifiant du document (UUID) : aucun nom fourni par
l'utilisateur n'arrive dans un chemin."""

import asyncio
import os
import tempfile
from pathlib import Path
from uuid import UUID


class LocalFileStorage:
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: UUID) -> Path:
        name = str(UUID(str(key)))  # revalide : jamais de « ../ » dans un chemin
        return self._root / name[:2] / name

    async def put(self, key: UUID, content: bytes) -> None:
        await asyncio.to_thread(self._write, self._path(key), content)

    @staticmethod
    def _write(path: Path, content: bytes) -> None:
        """Écriture atomique : un lecteur ne voit jamais un fichier à moitié écrit."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    async def locate(self, key: UUID) -> Path | None:
        path = self._path(key)
        return path if await asyncio.to_thread(path.is_file) else None

    async def delete(self, key: UUID) -> None:
        await asyncio.to_thread(self._path(key).unlink, missing_ok=True)
