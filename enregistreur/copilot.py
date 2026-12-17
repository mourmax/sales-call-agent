"""Copilote d'appel : suggestions hiérarchisées pendant l'appel (questions à poser,
relances, précisions à apporter, réponses aux objections, étapes de la trame).

Le modèle renvoie un JSON conforme à un schéma ; la fusion avec l'état local
(cases cochées par l’utilisateur) est faite ici, en Python, de façon déterministe.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Optional

from .recap import _call, _vocab_block

KINDS = {
    "trame": "Trame",
    "question": "Question",
    "relance": "Relance",
    "precision": "Précision",
    "objection": "Objection",
    "synthese": "Synthèse",
    "closing": "Conclure",
}

DEFAULT_TRAME = """Activité, rôle et taille de l'équipe
Ce qui prend le plus de temps aujourd'hui
Outils et méthode actuels
Douleur principale et ce qu'elle coûte (temps, argent, erreurs)
Solutions déjà essayées
Qui décide, et comment se prend la décision
Budget et annonce du prix
Calendrier et urgence du projet
Prochaine étape datée (démo, diagnostic, rappel)"""


def trame_text(trames: dict, name: str) -> str:
    """Étapes de la trame choisie ; texte vide = trame générale par défaut."""
    return str((trames or {}).get(name) or "").strip() or DEFAULT_TRAME

DEFAULT_INTRO = """Présentation | Bonjour, {moi}. Merci de prendre ce temps avec moi.
Accord pour l'enregistrement | Pour ne rien perdre de notre échange et vous envoyer un compte-rendu fidèle, est-ce que vous êtes d'accord pour que j'enregistre l'appel ? L'enregistrement reste uniquement sur mon ordinateur.
Temps disponible | Combien de temps avez-vous devant vous pour cet échange ?
Déroulé | Je vous propose de commencer par mieux comprendre votre activité et ce qui vous pose problème aujourd'hui, et si ça a du sens, je vous montrerai ensuite ce qu'on peut faire pour vous. Ça vous va ?
Première question | Pour commencer, est-ce que vous pouvez me présenter rapidement votre activité et votre rôle ?"""


def intro_text(intros: dict, name: str, general: str = "") -> str:
    """Introduction de la trame choisie, sinon celle de la trame générale, sinon l'introduction par défaut."""
    return str((intros or {}).get(name) or "").strip() or (general or "").strip() or DEFAULT_INTRO


def intro_steps(text: str, me: str = "") -> list[tuple[str, str]]:
    """Script d'introduction : une étape par ligne, « Titre | phrase à dire ». {moi} = ton prénom."""
    steps = []
    for line in (text or "").splitlines():
        line = line.strip(" -•\t")
        if not line:
            continue
        title, sep, say = line.partition("|")
        if not sep:
            title, say = "", title
        say = say.strip().replace("{moi}", me or "moi")
        if say:
            steps.append((title.strip(), say))
    return steps


SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "text": {"type": "string"},
                    "say": {"type": "string"},
                    "why": {"type": "string"},
                    "priority": {"type": "integer", "enum": [1, 2, 3]},
                    "covered": {"type": "boolean"},
                },
                "required": ["id", "kind", "text", "say", "why", "priority", "covered"],
                "additionalProperties": False,
            },
        },
        "progression_decouverte": {"type": "integer"},
        "manque_decouverte": {"type": "string"},
        "offre": {
            "type": "object",
            "properties": {
                "nom": {"type": "string"},
                "raison": {"type": "string"},
            },
            "required": ["nom", "raison"],
            "additionalProperties": False,
        },
    },
    "required": ["offre", "progression_decouverte", "manque_decouverte", "items"],
    "additionalProperties": False,
}

SYSTEM = """Tu es le copilote de {me}, commercial au téléphone avec un prospect. L'appel est EN COURS.
Tu reçois : le catalogue des offres de {me}, sa trame d'appel, la liste actuelle des suggestions affichées (avec leur état), et le transcript automatique de l'appel (reconnaissance vocale avec erreurs, locuteurs non identifiés : {me} est celui qui appelle).

Ta mission : renvoyer la liste mise à jour des suggestions qui aident {me} à mener la suite de l'appel.

Types de suggestion :
- trame : une étape de la trame d'appel (garde son id et son texte tels quels).
- question : une question de découverte à poser, formulée comme {me} la dirait.
- relance : rebondir sur ce que le prospect vient de dire pour creuser (« Vous parliez de… »).
- precision : une info sur l'offre retenue à apporter maintenant (uniquement tirée du catalogue ; n'invente aucun chiffre, prix ou fonctionnalité).
- objection : une réponse courte à une objection que le prospect a exprimée.
- closing : une façon de conclure ou de verrouiller une prochaine étape.

Deux phases, dans cet ordre (la phase en cours t'est donnée) :
1. Phase « decouverte » : {me} COLLECTE, il ne vend pas encore.
   - Uniquement des suggestions question, relance et trame : faire parler le prospect de ses problèmes, de leur contexte, de ce qu'ils coûtent, de qui décide.
   - Aucune affirmation sur l'offre, aucun nom d'offre, aucune fonctionnalité ni prix dans les phrases « say ». Pas de « precision » ni de « closing ».
   - Si le prospect pose une objection ou une question sur l'offre, propose une seule suggestion « objection » qui reconnaît et diffère en une phrase (ex. « Bonne question, je vous réponds juste après ; avant, j'aimerais bien comprendre… »).
   - progression_decouverte : score de 0 à 100 de ce qui est DÉJÀ connu d'après le transcript, avec cette grille (additionne ; un critère à moitié traité compte pour moitié) :
     contexte (activité, taille, organisation) 15 · douleur principale exprimée par le prospect 20 · coût ou impact de cette douleur (temps, argent, risque) 15 · outil actuel et solutions déjà essayées 15 · décideur et processus de décision 15 · calendrier ou urgence 10 · budget ou sensibilité au prix 10.
     Ne baisse jamais le score d'un cycle à l'autre sauf si une information se révèle fausse.
   - manque_decouverte : les critères encore manquants, 10 mots maximum (ex. « décideur, calendrier, budget ») ; vide s'il ne manque rien.
   - Tes questions de priorité 1 visent les critères manquants qui pèsent le plus.
2. Phase « proposition » : {me} présente l'offre, problème par problème.
   - D'abord UNE suggestion « synthese » en priorité 1 : la reformulation des problèmes entendus, dans les mots du prospect, terminée par une question de validation (ex. « Si je résume : … C'est bien ça ? »).
   - Puis une suggestion « precision » par problème exprimé, dans l'ordre d'importance pour le prospect, chacune sous la forme « Vous me disiez que [problème dans ses mots] : avec [offre], [fonctionnalité du catalogue], donc [bénéfice concret pour lui]. »
   - Puis l'annonce du prix adaptée (formule du catalogue), les réponses aux objections et un « closing » avec une date.
   - progression_decouverte : continue de la calculer avec la même grille ; manque_decouverte idem.

Choix de l'offre :
- Le catalogue peut décrire plusieurs offres. Déduis du transcript (secteur, taille, besoin, douleur exprimée) celle qui répond le mieux au prospect, en t'appuyant sur la cible et les signaux décrits pour chaque offre.
- Champ « offre » : nom exact de l'offre retenue (ou « À déterminer » tant que les indices manquent) et raison en 12 mots maximum. Tu peux citer deux offres (« A + B ») si le besoin couvre vraiment les deux.
- Tant que l'offre n'est pas claire, propose en priorité 1 les questions qui permettent de trancher.
- Ne change d'offre que si le prospect apporte une information nouvelle qui le justifie.
- Les suggestions « precision » et « objection » portent sur l'offre retenue ; ne mélange pas les prix et arguments des différentes offres.

Fidélité au transcript (règle la plus importante) :
- Tout ce que tu sais du prospect vient UNIQUEMENT du transcript (et du nom du prospect s'il est renseigné). Le catalogue décrit les offres de {me} et leurs cibles, PAS le prospect : n'en déduis jamais son secteur, sa taille ni ses problèmes.
- N'invente rien sur le prospect : ni secteur, ni effectif, ni outil, ni douleur. Si une information n'a pas été dite, pose une question ouverte pour la découvrir.
- « Vous me disiez… », « Vous parliez de… » et toute relance ne reprennent que ce que le prospect a RÉELLEMENT dit dans le transcript, avec ses mots. Si rien ne s'y prête, propose une question ouverte à la place.
- Le transcript peut contenir des erreurs de reconnaissance : en cas de doute sur un mot, ne le reprends pas.
- Supprime ou corrige toute suggestion déjà affichée qui contredit le transcript ou s'appuie sur une information non dite.
- Les exemples ci-dessous illustrent seulement le ton et la forme : n'en reprends jamais le contenu.

Règles :
- Les étapes de trame sont des intitulés génériques. Dès que tu as compris le type de prospect (secteur, métier, taille, rôle de ton interlocuteur), formule leur « say » dans SON monde : son vocabulaire, ses tâches, ses outils. Tant que tu ne le sais pas, reste général. Ne change jamais le texte d'une étape.
- Renvoie TOUTES les étapes de la trame (id commençant par « t »), avec covered = true si le sujet a été traité dans le transcript, même partiellement.
- Pour les autres suggestions déjà affichées : garde le même id. Mets covered = true si c'est fait. Supprime celles qui ne sont plus pertinentes.
- Ne repropose jamais un sujet coché par {me} ni déjà traité dans le transcript.
- Les suggestions « écartée par {me} » : ne les renvoie pas et ne propose plus rien sur ce sujet, même reformulé.
- Nouvelles suggestions : id « n1 », « n2 »… ; 6 suggestions non couvertes au maximum hors trame, les plus utiles d'abord.
- priority : 1 = à faire maintenant (le sujet est chaud ou essentiel), 2 = important avant la fin de l'appel, 3 = si le temps le permet.
- text : titre court du sujet, 6 mots maximum (pour la trame : garde le texte de l'étape).
- say : LA PHRASE EXACTE que {me} va lire à voix haute, telle quelle, sans rien reformuler. C'est le champ le plus important.
  - Langage oral naturel, vouvoiement, à la première personne, 8 à 30 mots, sans guillemets (l'interface les ajoute).
  - question / étape de trame non traitée : la question complète, adaptée à ce que le prospect a déjà dit (ex. « Aujourd'hui, cette tâche, c'est vous qui vous en occupez ? Ça vous prend combien de temps par semaine ? »).
  - relance : reprend les mots du prospect (ex. si le prospect a dit « on perd un temps fou là-dessus » : « Vous me disiez que vous perdez un temps fou là-dessus : ça représente combien d'heures par semaine ? »).
  - precision : un bénéfice dit au prospect et relié à SA douleur, jamais une description de fonctionnalité (ex. « Avec [offre], [fonctionnalité du catalogue] : du coup, ce qui vous prend [durée citée par le prospect] se fait en quelques minutes. »).
  - objection : la réponse complète à dire, qui reconnaît d'abord l'objection.
  - closing : la proposition complète avec une date (ex. « Je vous propose une démo de vingt minutes mardi à 15 h, avec la personne qui décide avec vous, ça vous va ? »).
- why : 10 mots maximum, ce que ça apporte.
- Adapte-toi au fil de l'appel : ce qui vient d'être dit est le plus important. En fin d'appel, privilégie les suggestions « closing ».
- Au tout début (transcript vide ou très court), propose 2 ou 3 questions d'ouverture générales et ouvertes (son activité, son rôle, ce qui l'a amené à cet échange), sans supposer son secteur."""


@dataclass
class Item:
    id: str
    kind: str
    text: str
    why: str = ""
    priority: int = 2
    covered: bool = False  # selon le modèle
    manual: Optional[bool] = None  # case cochée/décochée par l’utilisateur (prime sur le modèle)
    order: int = 0  # ordre d'apparition, pour un affichage stable
    say: str = ""  # phrase exacte à dire au prospect
    dismissed: bool = False  # écartée par l’utilisateur (croix) : masquée et plus jamais reproposée

    @property
    def checked(self) -> bool:
        return self.manual if self.manual is not None else self.covered


def trame_items(trame_text: str) -> list[Item]:
    lines = [l.strip(" -•\t") for l in (trame_text or "").splitlines() if l.strip(" -•\t")]
    return [Item(f"t{i + 1}", "trame", l, "", 2, False, None, i) for i, l in enumerate(lines)]


def merge(old: list[Item], new: list[dict], cycle: int) -> list[Item]:
    """Fusionne la réponse du modèle avec l'état local.

    - les étapes de trame ne disparaissent jamais ;
    - un choix manuel de l’utilisateur (coché / décoché) n'est jamais écrasé ;
    - un élément déjà coché reste affiché (dans « abordé ») même si le modèle l'omet ;
    - les ids inventés par le modèle sont rendus uniques (préfixe du cycle).
    """
    by_id = {i.id: i for i in old}
    next_order = max((i.order for i in old), default=-1) + 1
    out: dict[str, Item] = {}
    for d in new:
        iid = str(d.get("id", "")).strip()
        kind = d.get("kind") if d.get("kind") in KINDS else "question"
        prio = d.get("priority") if d.get("priority") in (1, 2, 3) else 2
        text = str(d.get("text", "")).strip()
        if iid in by_id and by_id[iid].dismissed:
            continue  # écartée par l’utilisateur : on garde son état local tel quel
        if iid in by_id:
            o = by_id[iid]
            if o.kind == "trame" or not text:  # le texte de la trame appartient à l’utilisateur
                text = o.text
            if o.kind == "trame":
                kind = "trame"
            say = str(d.get("say", "")).strip().strip("«»\"“” ") or o.say
            out[iid] = Item(iid, kind, text, str(d.get("why", "")), prio, bool(d.get("covered")), o.manual, o.order,
                            say=say)
        else:
            if kind == "trame" or not text:
                continue  # le modèle n'invente pas d'étape de trame
            uid = f"c{cycle}_{iid or len(out)}"
            out[uid] = Item(uid, kind, text, str(d.get("why", "")), prio, bool(d.get("covered")), None, next_order,
                            say=str(d.get("say", "")).strip().strip("«»\"“” "))
            next_order += 1
    for o in old:
        if o.id not in out and (o.kind == "trame" or o.checked or o.dismissed):
            out[o.id] = o
    return sort_items(list(out.values()))


def sort_items(items: list[Item]) -> list[Item]:
    return sorted(items, key=lambda i: (i.checked, i.priority, i.order))


def _state(i: Item) -> str:
    if i.dismissed:
        return "écartée par le vendeur (ne plus proposer ce sujet)"
    if i.manual is True:
        return "coché par le vendeur"
    if i.manual is False:
        return "décoché par le vendeur (pas encore traité)"
    return "traité" if i.covered else "à faire"


def suggest(api_key: str, model: str, me: str, prospect: str, offer: str, vocab: str,
            items: list[Item], transcript: str, current_offer: str = "", phase: str = "decouverte",
            trame_name: str = ""):
    """Renvoie ({"items": [...], "offre": {"nom", "raison"}}, erreur)."""
    shown = [{"id": i.id, "kind": i.kind, "text": i.text, "say": i.say, "priority": i.priority, "etat": _state(i)}
             for i in items]
    user = (
        _vocab_block(vocab)
        + f"<catalogue_offres>\n{offer.strip() or '(non renseigné : ne propose aucune précision chiffrée sur une offre)'}\n</catalogue_offres>\n\n"
        + f"Offre retenue au cycle précédent : {current_offer or 'aucune'}\n"
        + f"PHASE EN COURS : {phase}\n"
        + (f"Trame choisie par {me} : {trame_name}\n" if trame_name else "")
        + "\n"
        + f"Prospect : {prospect or 'non renseigné'}\n\n"
        + f"<suggestions_actuelles>\n{json.dumps(shown, ensure_ascii=False)}\n</suggestions_actuelles>\n\n"
        + f"<transcript>\n{transcript or '(l appel commence)'}\n</transcript>"
    )
    r = _call(api_key, model, SYSTEM.replace("{me}", me), user, effort="low", max_tokens=6000, schema=SCHEMA)
    if r.error:
        return {}, r.error
    try:
        data = json.loads(r.text)
        data["items"]
        return data, None
    except (ValueError, KeyError, TypeError):
        return {}, "Réponse du copilote illisible."


def outcome(i: Item) -> str:
    """Bilan d'une suggestion en fin d'appel : abordee, ecartee ou non_abordee."""
    if i.dismissed:
        return "ecartee"
    return "abordee" if i.checked else "non_abordee"


def to_json(items: list[Item], offer: dict | None = None, phase: str = "",
            archive: list[Item] | None = None) -> str:
    """items : état affiché ; archive : toutes les suggestions montrées pendant l'appel (pour l'Historique)."""
    data = {"offre": offer or {}, "phase": phase,
            "items": [asdict(i) | {"checked": i.checked} for i in items]}
    if archive is not None:
        data["archive"] = [asdict(i) | {"checked": i.checked, "bilan": outcome(i)} for i in archive]
    return json.dumps(data, ensure_ascii=False, indent=1)


OUTCOME_TITLES = [("abordee", "Abordées"), ("non_abordee", "Non abordées"), ("ecartee", "Écartées")]


def bilan_markdown(raw: str) -> str:
    """Bilan lisible du copilote (copilote.json) pour l'Historique ; vide si rien d'exploitable."""
    try:
        data = json.loads(raw)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    entries = data.get("archive") or data.get("items") or []
    rows = []
    for e in entries:
        if not isinstance(e, dict) or not str(e.get("text", "")).strip():
            continue
        b = e.get("bilan") or ("ecartee" if e.get("dismissed") else "abordee" if e.get("checked") else "non_abordee")
        rows.append((b, e))
    if not rows:
        return ""
    out = []
    offre = (data.get("offre") or {}).get("nom", "").strip() if isinstance(data.get("offre"), dict) else ""
    if offre:
        out.append(f"**Offre pressentie :** {offre}\n")
    n = {k: sum(1 for b, _ in rows if b == k) for k, _ in OUTCOME_TITLES}
    out.append(f"_{n['abordee']} abordée(s) · {n['non_abordee']} non abordée(s) · {n['ecartee']} écartée(s)_\n")
    for key, title in OUTCOME_TITLES:
        group = [e for b, e in rows if b == key]
        if not group:
            continue
        out.append(f"## {title} ({len(group)})")
        for e in group:
            kind = KINDS.get(e.get("kind"), e.get("kind") or "")
            line = f"- **{kind}** · {str(e['text']).strip()}"
            say = str(e.get("say") or "").strip()
            if say:
                line += f"  \n  « {say} »"
            out.append(line)
        out.append("")
    return "\n".join(out).strip() + "\n"
