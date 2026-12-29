"""Applique les migrations SQL de `migrations/` dans l'ordre, chacune une seule fois.

    python scripts/migrate.py            # applique ce qui manque
    python scripts/migrate.py --status   # affiche l'état, sans rien modifier

- Connexion : variable PG_CONNECTION (celle de l'application).
- Suivi : table `rag_schema_migrations` (nom du fichier, date d'application).
- Verrou : `pg_advisory_lock` ; l'API et le worker peuvent démarrer en même temps
  (docker-compose les lance tous les deux avec ce script) sans appliquer deux fois.
- Chaque fichier gère sa propre transaction (BEGIN ... COMMIT) : une erreur annule
  le fichier entier, le script s'arrête et le conteneur ne démarre pas (c'est voulu).
- Base déjà migrée SANS table de suivi (installée avant ce script) : si `rag_conversations`
  existe, les fichiers 001 à 005 sont enregistrés comme appliqués, sans être rejoués.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg

DOSSIER = Path(__file__).resolve().parent.parent / "migrations"
VERROU = 7_318_042_001  # identifiant arbitraire, propre à ce script
DEJA_EN_PLACE_JUSQUA = "005"  # dernière migration présente quand ce script a été introduit


def connexion() -> psycopg.Connection:
    url = os.environ.get("PG_CONNECTION")
    if not url:
        sys.exit("PG_CONNECTION n'est pas définie.")
    url = url.replace("postgresql+psycopg://", "postgresql://", 1)
    return psycopg.connect(url, autocommit=True)


def fichiers() -> list[Path]:
    return sorted(p for p in DOSSIER.glob("*.sql") if p.name[:3].isdigit())


def main() -> None:
    status_seul = "--status" in sys.argv
    with connexion() as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (VERROU,))
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS rag_schema_migrations (
                       filename   text PRIMARY KEY,
                       applied_at timestamptz NOT NULL DEFAULT now())"""
            )
            appliques = {r[0] for r in conn.execute("SELECT filename FROM rag_schema_migrations")}

            if not appliques and conn.execute("SELECT to_regclass('rag_conversations')").fetchone()[0]:
                anciens = [f.name for f in fichiers() if f.name[:3] <= DEJA_EN_PLACE_JUSQUA]
                print(f"Base déjà migrée sans suivi : {', '.join(anciens)} enregistrés comme appliqués.")
                if not status_seul:
                    for nom in anciens:
                        conn.execute("INSERT INTO rag_schema_migrations (filename) VALUES (%s)", (nom,))
                appliques.update(anciens)

            a_faire = [f for f in fichiers() if f.name not in appliques]
            for f in fichiers():
                print(f"  {'[x]' if f.name in appliques else '[ ]'} {f.name}")
            if status_seul:
                return
            if not a_faire:
                print("Base à jour.")
                return
            for f in a_faire:
                print(f"Application de {f.name}...")
                try:
                    conn.execute(f.read_text(encoding="utf-8"))
                except psycopg.Error as exc:
                    diag = getattr(exc, "diag", None)
                    indice = f"\n  Indice : {diag.message_hint}" if diag and diag.message_hint else ""
                    sys.exit(f"ÉCHEC de {f.name} : {exc}{indice}")
                conn.execute("INSERT INTO rag_schema_migrations (filename) VALUES (%s)", (f.name,))
            print(f"{len(a_faire)} migration(s) appliquée(s).")
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (VERROU,))


if __name__ == "__main__":
    main()
