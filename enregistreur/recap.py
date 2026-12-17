"""Récap structuré via l'API Claude. Seul composant qui sort du PC : du texte,
jamais d'audio."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

SECTIONS = [
    "Contexte",
    "Besoins et douleurs",
    "Chiffres cités",
    "Objections",
    "Décisions et prochaines étapes",
    "Points à vérifier",
]

_RULES = """Règles :
- Puces courtes (15 mots max), lisibles d'un coup d'œil pendant l'appel.
- Uniquement ce qui est dit dans le transcript : n'invente rien, ne complète pas avec des suppositions.
- Phrases clés du prospect citées mot pour mot entre guillemets « … » (les plus révélatrices seulement : besoin, douleur, budget, délai, objection, engagement).
- Chiffres : la valeur et ce à quoi elle se rapporte (effectif, budget, volume, prix…). Les dates et rendez-vous vont dans « Décisions et prochaines étapes », pas ici.
- Si quelqu'un se corrige ou hésite sur un chiffre (« quinze… non, dix-huit »), garde la valeur finale et signale l'hésitation dans « Points à vérifier ».
- Ignore les formalités sans valeur commerciale : politesses, accord pour l'enregistrement de l'appel, présentations d'usage.
- Décisions et prochaines étapes : qui fait quoi, quand, si c'est dit.
- Points à vérifier : chiffres ou noms peut-être mal transcrits, contradictions, infos importantes pour la vente encore manquantes.
- Section sans contenu : écris « — ».
- Pas de préambule ni de conclusion : commence directement par le premier titre."""

SYSTEM_LIVE = f"""Tu es l'assistant de prise de notes de {{me}}, commercial qui appelle des prospects au téléphone.
Tu reçois le transcript automatique d'un appel EN COURS (reconnaissance vocale : il contient des erreurs, et les locuteurs ne sont pas identifiés ; {{me}} est celui qui appelle et présente son offre, déduis du contexte qui parle).
Tu reçois aussi le récap précédent : mets-le à jour avec ce qui s'est dit depuis, garde ce qui reste vrai, corrige ce qui a changé.

Réponds en Markdown, avec exactement ces titres, dans cet ordre :
{chr(10).join('## ' + s for s in SECTIONS)}

{_RULES}"""

SYSTEM_FINAL = f"""Tu es l'assistant de prise de notes de {{me}}, commercial qui appelle des prospects au téléphone.
Tu reçois le transcript complet d'un appel terminé (reconnaissance vocale, peut contenir des erreurs). {{speakers}}
Rédige le compte-rendu final, exploitable sans relire le transcript.

Réponds en Markdown, avec exactement ces titres, dans cet ordre :
## En bref
(2 à 3 phrases : qui est le prospect, où en est l'opportunité, prochaine action.)
{{sections}}

{_RULES}"""

_OFFER_SECTION = """## Offre recommandée
(L'offre et la formule du catalogue les plus adaptées, avec le prix catalogue et 2 ou 3 raisons tirées de ce que le prospect a dit ; une offre complémentaire si elle est vraiment justifiée. Utilise le vocabulaire de l'offre : démo, diagnostic, essai…)"""

_MISSING_SECTION = """## Non abordé
(Sujets utiles à la vente qui n'ont pas été traités pendant l'appel : étapes de la trame, informations manquantes pour conclure. À préparer pour le prochain échange.)"""

_OFFER_RULES = """- Le catalogue des offres sert à qualifier l'opportunité : ne note pas en « Points à vérifier » ce que le catalogue couvre déjà ; n'attribue au commercial aucune affirmation qu'il n'a pas faite."""


# Modèles qui acceptent le repli serveur `fallbacks: "default"` (pas Haiku).
_SERVER_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5"}


@dataclass
class RecapResult:
    text: str
    error: Optional[str] = None


def _client(api_key: str):
    import anthropic

    # Sans clé saisie, le SDK cherche ANTHROPIC_API_KEY ou un profil `ant auth login`.
    kwargs = {"timeout": 90.0, "max_retries": 2}
    if api_key:
        kwargs["api_key"] = api_key
    return anthropic.Anthropic(**kwargs)


def _call(api_key: str, model: str, system: str, user: str, effort: str, max_tokens: int,
          schema: dict | None = None) -> RecapResult:
    import anthropic

    try:
        client = _client(api_key)
        kwargs = dict(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort},
        )
        if schema is not None:
            # réponse JSON garantie conforme au schéma (structured outputs)
            kwargs["output_config"]["format"] = {"type": "json_schema", "schema": schema}
        if model in _SERVER_FALLBACK_MODELS:
            # Repli automatique côté serveur si le modèle décline la requête.
            try:
                resp = client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
                )
            except anthropic.BadRequestError:
                resp = client.messages.create(**kwargs)
        else:
            resp = client.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            return RecapResult("", "Le modèle a refusé de générer ce récap.")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
        if not text:
            return RecapResult("", "Réponse vide de l'API.")
        if resp.stop_reason == "max_tokens":
            text += "\n\n_(récap tronqué)_"
        return RecapResult(text)
    except anthropic.AuthenticationError:
        return RecapResult("", "Clé API Claude invalide ou absente (Réglages).")
    except anthropic.RateLimitError:
        return RecapResult("", "Limite de débit de l'API atteinte, nouvel essai au prochain cycle.")
    except anthropic.APIStatusError as e:
        return RecapResult("", f"Erreur API Claude ({e.status_code}).")
    except anthropic.APIConnectionError:
        return RecapResult("", "Pas de connexion à l'API Claude.")
    except Exception as e:  # noqa: BLE001
        return RecapResult("", f"Erreur récap : {e}")


def _vocab_block(vocab: str) -> str:
    v = (vocab or "").strip()
    if not v:
        return ""
    return ("<vocabulaire>\n" + v + "\n</vocabulaire>\n"
            "Orthographe exacte des noms propres et termes métier ci-dessus : utilise-la dans le récap, même si "
            "la reconnaissance vocale les a déformés dans le transcript (ex. un mot phonétiquement proche).\n\n")


def live_recap(api_key: str, model: str, me: str, prospect: str, transcript: str, previous: str,
               vocab: str = "") -> RecapResult:
    user = (
        _vocab_block(vocab) +
        f"Prospect : {prospect or 'non renseigné'}\n\n"
        f"<recap_precedent>\n{previous or '(aucun)'}\n</recap_precedent>\n\n"
        f"<transcript>\n{transcript}\n</transcript>"
    )
    return _call(api_key, model, SYSTEM_LIVE.replace("{me}", me), user, effort="low", max_tokens=6000)


def _offers_block(offers: str) -> str:
    o = (offers or "").strip()
    return f"<catalogue_offres>\n{o}\n</catalogue_offres>\n\n" if o else ""


def final_recap(api_key: str, model: str, me: str, prospect: str, transcript: str, diarized: bool,
                vocab: str = "", offers: str = "", missing: str = "") -> RecapResult:
    speakers = (
        f"Les tours de parole sont étiquetés « {me} » et « Prospect » (étiquetage automatique, rarement inversé)."
        if diarized
        else f"Les locuteurs ne sont pas identifiés ; {me} est celui qui appelle."
    )
    secs = (([_OFFER_SECTION] if offers.strip() else []) + ["## " + x for x in SECTIONS[:-1]] + [_MISSING_SECTION]
            + ["## " + SECTIONS[-1]])
    system = SYSTEM_FINAL.replace("{me}", me).replace("{speakers}", speakers).replace("{sections}", "\n".join(secs))
    if offers.strip():
        system += "\n" + _OFFER_RULES
    user = (_vocab_block(vocab) + _offers_block(offers)
            + (f"<trame_non_cochee>\n{missing}\n</trame_non_cochee>\n(Étapes de la trame que le copilote n'a pas vues "
               "traitées pendant l'appel : indicatif, vérifie dans le transcript.)\n\n" if missing.strip() else "")
            + f"Prospect : {prospect or 'non renseigné'}\n\n<transcript>\n{transcript}\n</transcript>")
    return _call(api_key, model, system, user, effort="medium", max_tokens=12000)


def compte_rendu_markdown(prospect: str, date_str: str, duration: str, recap: str) -> str:
    title = prospect or "Prospect"
    return f"# Compte-rendu d'appel — {title}\n\n_{date_str} · durée {duration}_\n\n{recap.strip()}\n"


_PROSPECT_SCHEMA = {
    "type": "object",
    "properties": {"prospect": {"type": "string"}},
    "required": ["prospect"],
    "additionalProperties": False,
}


def guess_prospect(api_key: str, model: str, me: str, transcript: str, vocab: str = "") -> str:
    """Déduit « Établissement — Prénom Nom » du transcript (vide si inconnu ou en cas d'erreur)."""
    import json

    system = (f"{me} appelle un prospect. À partir du début du transcript (reconnaissance vocale), donne le nom "
              "de l'entreprise ou de l'établissement du prospect, suivi si possible de « — Prénom Nom » de la "
              f"personne au téléphone (pas {me}). Format : « Cabinet Martin Conseil — Karim Benali ». "
              "60 caractères maximum. Chaîne vide si rien n'est dit clairement.")
    r = _call(api_key, model, system, _vocab_block(vocab) + f"<transcript>\n{transcript[:8000]}\n</transcript>",
              effort="low", max_tokens=300, schema=_PROSPECT_SCHEMA)
    if r.error:
        return ""
    try:
        return str(json.loads(r.text).get("prospect", "")).strip()[:80]
    except (ValueError, AttributeError):
        return ""


_INVERSION_SCHEMA = {
    "type": "object",
    "properties": {"inverse": {"type": "boolean"}, "certitude": {"type": "string", "enum": ["forte", "faible"]}},
    "required": ["inverse", "certitude"],
    "additionalProperties": False,
}


def labels_inverted(api_key: str, model: str, me: str, transcript: str) -> bool:
    """Vérifie l'étiquetage automatique des voix : {me} est le commercial qui appelle.
    Renvoie True seulement si Claude est sûr que les étiquettes sont inversées."""
    import json

    system = (f"Transcript d'un appel commercial où les voix ont été séparées automatiquement et étiquetées « {me} » et "
              f"« Prospect ». {me} est le commercial qui APPELLE : il se présente, prévient que l'appel est enregistré, "
              "pose les questions de découverte, présente son offre et propose un rendez-vous. Le prospect décroche, "
              "parle de son entreprise et de ses problèmes. Dis si les étiquettes sont inversées.")
    r = _call(api_key, model, system, f"<transcript>\n{transcript[:12000]}\n</transcript>", effort="low",
              max_tokens=200, schema=_INVERSION_SCHEMA)
    if r.error:
        return False
    try:
        d = json.loads(r.text)
        return bool(d.get("inverse")) and d.get("certitude") == "forte"
    except (ValueError, AttributeError):
        return False


def swap_labels(md: str, me: str, other: str = "Prospect") -> str:
    """Échange les étiquettes « **me** » et « **Prospect** » en début de ligne."""
    import re

    a, b = f"**{me}**", f"**{other}**"
    return re.sub(rf"^({re.escape(a)}|{re.escape(b)})", lambda m: b if m.group(1) == a else a, md, flags=re.M)


SYSTEM_DEBRIEF = """Tu es le coach commercial de {me}. Tu reçois le transcript d'un appel de prospection que {me} vient de passer (reconnaissance vocale, peut contenir des erreurs ; {speakers}), son catalogue d'offres et sa trame d'appel.
Écris-lui un débrief franc et bienveillant pour qu'il progresse, en le tutoyant. Appuie chaque remarque sur ce qui a été dit (cite ses phrases et celles du prospect entre « »). Juge selon le catalogue : est-ce que la bonne offre a été présentée, au bon moment, avec les bons arguments, et est-ce que les signaux du prospect (douleurs, chiffres, objections, opportunités vers une autre offre) ont été exploités.

Réponds en Markdown, avec exactement ces titres, dans cet ordre :
## Note de l'appel
(Une note sur 10 et une phrase qui la justifie.)
## Ce que tu as bien fait
(3 à 5 puces, avec la phrase prononcée et pourquoi elle a marché.)
## Ce qui a manqué
(3 à 5 puces : questions non posées, signaux non exploités, objection esquivée, prix non annoncé, décideur non qualifié, offre complémentaire non évoquée…)
## Les phrases que tu aurais pu dire
(4 à 6 puces : le moment de l'appel en italique, puis la phrase exacte à dire, prête à répéter, entre « ». Langage oral naturel, vouvoiement du prospect.)
## À travailler pour le prochain appel
(3 actions concrètes maximum, la plus importante d'abord.)

Règles :
- Concret et spécifique à CET appel ; pas de conseils génériques de manuel de vente.
- Quand tu t'adresses à {me}, évite les accords de genre (formulations neutres : « tu as su… », « il t'a manqué… »).
- N'invente aucune caractéristique, aucun prix ni aucun chiffre absent du catalogue.
- Si l'appel a été très court ou interrompu, tiens-en compte dans la note.
- Si le transcript semble mal découpé (voix mélangées), dis-le en une ligne et juge sur le fond.
- Pas de préambule : commence directement par le premier titre."""


def debrief(api_key: str, model: str, me: str, prospect: str, transcript: str, diarized: bool,
            vocab: str = "", offers: str = "", trame: str = "") -> RecapResult:
    speakers = (f"les tours de parole sont étiquetés « {me} » et « Prospect »" if diarized
                else f"les locuteurs ne sont pas identifiés, {me} est celui qui appelle")
    system = SYSTEM_DEBRIEF.replace("{me}", me).replace("{speakers}", speakers)
    user = (_vocab_block(vocab) + _offers_block(offers)
            + (f"<trame>\n{trame}\n</trame>\n\n" if trame.strip() else "")
            + f"Prospect : {prospect or 'non renseigné'}\n\n<transcript>\n{transcript}\n</transcript>")
    return _call(api_key, model, system, user, effort="medium", max_tokens=12000)
