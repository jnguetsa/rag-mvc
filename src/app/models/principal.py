from collections.abc import Collection
from dataclasses import dataclass

# Corpus commun : documents publics de l'école (règlement, emplois du temps...),
# lisibles par TOUT LE MONDE, même sans compte. Seul le super admin y dépose.
COMMON_SPACE = 0
ANONYMOUS_ID = "anonyme"


@dataclass(frozen=True, slots=True)
class Principal:
    """Utilisateur (ou visiteur) et SES droits, tels que les calcule le backend SJDOC
    (GET /sjdoc/rbac/me/espaces-lisibles). Le RAG n'a AUCUNE règle de droits à lui :
    il applique ces listes, partout (liste, recherche, téléchargement, dépôt, suppression).

    - readable : espaces lisibles. Pour un membre : son espace et tous ses ancêtres ;
      pour un admin d'espace : en plus, toute la descendance. Toujours + COMMON_SPACE.
    - writable : espaces où il dépose et supprime. COMMON_SPACE seulement pour le
      super admin (indicateur `depotCommun` du backend).

    Identifiants d'espace = `idEspace` du backend (entiers > 0) ; 0 = corpus commun."""

    user_id: str
    readable: frozenset[int] = frozenset({COMMON_SPACE})
    writable: frozenset[int] = frozenset()

    @classmethod
    def anonymous(cls) -> "Principal":
        """Visiteur sans compte : lit le corpus commun, rien d'autre (pas de chat)."""
        return cls(ANONYMOUS_ID, frozenset({COMMON_SPACE}), frozenset())

    @property
    def is_anonymous(self) -> bool:
        return self.user_id == ANONYMOUS_ID

    def can_read(self, space_id: int) -> bool:
        return space_id in self.readable

    def can_write(self, space_id: int) -> bool:
        return space_id in self.writable

    def readable_spaces(self, requested: Collection[int] | None = None) -> frozenset[int]:
        """Espaces à interroger. Le client peut RESTREINDRE la recherche à une partie
        de ses espaces, jamais l'élargir : on prend l'intersection."""
        if requested is None:
            return self.readable
        return self.readable & frozenset(requested)
