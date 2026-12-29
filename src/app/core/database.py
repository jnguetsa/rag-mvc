from psycopg_pool import AsyncConnectionPool


def create_pool(dsn: str, *, min_size: int = 1, max_size: int = 10) -> AsyncConnectionPool:
    """Pool de connexions asynchrone. `open=False` : on l'ouvre explicitement au
    démarrage de l'application (lifespan), comme recommandé par psycopg_pool."""
    return AsyncConnectionPool(dsn, min_size=min_size, max_size=max_size, open=False)
