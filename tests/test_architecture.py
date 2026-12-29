"""Les règles MVC, vérifiées automatiquement (sinon elles finissent violées :
un contrôleur qui « dépanne » avec une requête SQL, un modèle qui appelle Groq...)."""

import ast
import sys
from pathlib import Path

SRC = Path(__file__).parents[1] / "src" / "app"

# Ce que chaque dossier n'a PAS le droit d'importer (modules de l'app ou bibliothèques).
RULES = {
    # Modèle = données pures : bibliothèque standard + autres modèles uniquement.
    "models": {
        "app.core",
        "app.repositories",
        "app.services",
        "app.views",
        "app.controllers",
        "fastapi",
        "pydantic",
        "psycopg",
        "psycopg_pool",
    },
    # Repositories : SQL uniquement, pas de logique de service ni HTTP.
    "repositories": {"app.services", "app.views", "app.controllers", "fastapi"},
    # Services : logique métier, sans HTTP, sans SQL direct (ils reçoivent des repositories).
    "services": {
        "app.views",
        "app.controllers",
        "app.repositories",
        "app.core.container",
        "app.core.dependencies",
        "fastapi",
        "starlette",
        "psycopg",
        "psycopg_pool",
    },
    # Vues : forme des données JSON, aucune logique ni accès aux données.
    "views": {
        "app.services",
        "app.repositories",
        "app.controllers",
        "app.core",
        "fastapi",
        "psycopg",
    },
    # Contrôleurs : HTTP -> service -> vue. Jamais la base directement.
    "controllers": {"app.repositories", "app.services", "psycopg", "psycopg_pool"},
}


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def test_mvc_dependency_rules() -> None:
    violations = [
        f"{path.relative_to(SRC)} importe {name}"
        for folder, forbidden in RULES.items()
        for path in (SRC / folder).rglob("*.py")
        for name in _imports(path)
        if any(name == f or name.startswith(f + ".") for f in forbidden)
    ]
    assert not violations, "\n".join(violations)


def test_models_use_only_stdlib() -> None:
    stdlib = set(sys.stdlib_module_names)
    bad = [
        f"{p.relative_to(SRC)} importe {n}"
        for p in (SRC / "models").rglob("*.py")
        for n in _imports(p)
        if n.split(".")[0] not in stdlib and not n.startswith("app.models")
    ]
    assert not bad, "\n".join(bad)
