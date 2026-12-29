"""Fabrique un JWT de DÉVELOPPEMENT au format SJDOC, signé avec JWT_SECRET.

    python scripts/make_dev_token.py <idUtilisateur> [--email x@ecole.cm] [--minutes 15]

Les DROITS ne sont pas dans le jeton : le RAG les demande au backend SJDOC, qui doit
connaître cet utilisateur (sinon 401). D'habitude, prenez plutôt le jeton renvoyé par
la connexion au backend.

⚠️ Ce script signe des jetons que le backend SJDOC accepte aussi. Il refuse de tourner
si APP_ENV=production ; ne le lancez JAMAIS avec le secret de production.
"""

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta

import jwt

from app.core.config import Settings


def main() -> None:
    if os.environ.get("APP_ENV", "").lower() == "production":
        sys.exit("Refusé : APP_ENV=production.")
    parser = argparse.ArgumentParser()
    parser.add_argument("user_id", type=int, help="id de l'utilisateur dans SJDOC")
    parser.add_argument("--email", default=None)
    parser.add_argument("--minutes", type=float, default=15)
    args = parser.parse_args()

    settings = Settings()
    now = datetime.now(UTC)
    claims: dict = {
        "sub": str(args.user_id),  # comme SJDOC : sub = String(userId)
        "iat": now,
        "exp": now + timedelta(minutes=args.minutes),
        "iss": settings.jwt_issuer,
    }
    if args.email:
        claims["email"] = args.email
    if settings.jwt_audience:
        claims["aud"] = settings.jwt_audience
    print(
        "Jeton de DÉVELOPPEMENT : ne jamais utiliser avec le secret de production.", file=sys.stderr
    )
    print(jwt.encode(claims, settings.jwt_secret.get_secret_value(), settings.jwt_algorithm))


if __name__ == "__main__":
    main()
