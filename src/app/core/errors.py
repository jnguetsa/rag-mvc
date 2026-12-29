"""Erreurs métier. La couche HTTP les traduit en codes de statut."""


class DomainError(Exception):
    """Base de toutes les erreurs métier."""


class InvalidInputError(DomainError):
    """Entrée invalide (nom de fichier, question vide ou trop longue...)."""


class UnsupportedMediaTypeError(DomainError):
    """Format de fichier non pris en charge ou contenu incohérent."""


class FileTooLargeError(DomainError):
    """Fichier au-dessus de la taille maximale autorisée."""


class EmptyDocumentError(DomainError):
    """Aucun texte exploitable dans le fichier."""


class ExtractionError(DomainError):
    """Le fichier est corrompu, chiffré ou illisible."""


class ForbiddenError(DomainError):
    """L'utilisateur n'a pas le droit d'effectuer l'action."""


class NotFoundError(DomainError):
    """Ressource introuvable (ou invisible pour cet utilisateur)."""


class ConflictError(DomainError):
    """Un document du même nom existe déjà avec un contenu différent."""


class AuthenticationError(DomainError):
    """Jeton absent, invalide ou expiré."""


class RightsUnavailableError(DomainError):
    """Le backend SJDOC, seul juge des droits, n'a pas répondu correctement :
    on REFUSE (503), on n'autorise jamais « par défaut »."""


class RateLimitedError(DomainError):
    """Trop de requêtes depuis cette adresse (téléchargements publics sans compte)."""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LLMUnavailableError(DomainError):
    """Le service de génération est indisponible."""
