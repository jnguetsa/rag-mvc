import re

from app.services.text.text_utils import normalize

NO_ANSWER_TEXT = "Je ne trouve pas cette information dans les documents."
NO_ANSWER_TEXT_EN = "I cannot find this information in the documents."
NO_ANSWER = {"fr": NO_ANSWER_TEXT, "en": NO_ANSWER_TEXT_EN}

_REFUSAL_OPENINGS_EN = re.compile(
    r"^(?:sorry[,.]?\s*|unfortunately[,.]?\s*)?"
    r"(?:i (?:cannot|can'?t|could not|couldn'?t) (?:find|answer|locate)"
    r"|i (?:do not|don'?t) (?:know|have|see)"
    r"|(?:there is )?no (?:information|mention|answer)"
    r"|the (?:documents|excerpts) (?:provided )?(?:do not|don'?t) (?:contain|mention|say))"
)

# Formulations d'un aveu d'ignorance, testées sur le DÉBUT de la réponse normalisée
# (minuscules, sans accents). Les modèles paraphrasent la consigne au lieu de la
# recopier : "je n'ai pas d'information concernant...", "je ne dispose pas de...".
_REFUSAL_OPENINGS = re.compile(
    r"^(?:desole[,.]?\s*|malheureusement[,.]?\s*)?"
    r"(?:je ne trouve pas"
    r"|je n'?ai (?:pas|aucune?) (?:d'?)?(?:information|element|donnee|reponse|trace)"
    r"|je ne dispose (?:pas|d'?aucune?)"
    r"|je ne (?:peux|suis) pas (?:en mesure de )?(?:repondre|trouver)"
    r"|je ne sais pas"
    r"|(?:il n'?y a |on ne trouve )?(?:aucune|pas d'?) ?(?:information|mention|element|donnee)"
    r"|les (?:documents|extraits) (?:fournis )?ne (?:contiennent|mentionnent|precisent|"
    r"abordent|traitent|donnent) (?:pas|aucune?)"
    r"|(?:cette )?information (?:ne figure|n'?apparait|n'?est) pas"
    r"|(?:la reponse|cela|ceci) ne figure pas)"
)


def is_refusal(answer: str) -> bool:
    """Vrai si la réponse est un aveu d'ignorance. Seul le début compte : une vraie
    réponse qui précise plus loin "les documents ne mentionnent pas le budget 2025"
    n'est pas un refus. Ce n'est qu'un des deux garde-fous : voir AnswerService
    (une réponse sans aucune citation valide est aussi traitée comme un refus)."""
    normalized = normalize(answer).replace("’", "'").strip().lstrip("«»\"'*> ").strip()
    return bool(_REFUSAL_OPENINGS.match(normalized) or _REFUSAL_OPENINGS_EN.match(normalized))
