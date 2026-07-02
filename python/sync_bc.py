"""
UC-03 : Synchronisation des logs de pointage vers Business Central via OData.
Exécutable seul (cron/launchd) ou importé depuis un orchestrateur.
Usage : python sync_bc.py
"""

import json
import logging
import shutil
import sys
import traceback
from datetime import datetime
from pathlib import Path

import requests

from config import ODATA_PASSWORD, ODATA_URL, ODATA_USER, QUEUE_DIR, SENT_DIR, SYNC_ERROR_LOG

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _format_datetime_bc(dt_str: str) -> str:
    """Garantit un Edm.DateTimeOffset valide pour BC OData.
    Les logs écrits avant le fix de recognize.py sont naïfs (pas de timezone) :
    on leur attache la timezone locale à l'envoi."""
    if dt_str.endswith("Z"):
        return dt_str                      # déjà UTC explicite — BC accepte
    try:
        dt = datetime.fromisoformat(dt_str)
    except ValueError:
        return dt_str                      # format inconnu — passer tel quel, BC renverra 400
    if dt.tzinfo is None:
        dt = dt.astimezone()               # heure locale naïve → ajoute l'offset local
    return dt.isoformat(timespec="seconds")


# ── Mapping vers le schéma BC ─────────────────────────────────────────────────

# OData v4 est sensible à la casse sur les valeurs d'enum BC (member names).
# recognize.py écrit les valeurs locales en majuscules ou en français libre ;
# ces dicts les convertissent vers les OptionMembers AL attendus par BC.
_TYPE_BC   = {"ENTREE": "Entree", "SORTIE": "Sortie"}
_STATUT_BC = {"OK": "Valide", "À vérifier": "AVerifier"}


def construire_payload(log: dict) -> dict:
    """
    Mappe les champs du log local vers les champs de la table OData BC.
    Adapter les noms de champs si la table BC porte des noms différents.
    """
    type_local   = log["type"]
    statut_local = log["statut"]

    type_bc   = _TYPE_BC.get(type_local)
    statut_bc = _STATUT_BC.get(statut_local)

    if type_bc is None:
        logger.warning(
            "Valeur de type inconnue du mapping BC : %r — envoyée telle quelle (risque 400).",
            type_local,
        )
        type_bc = type_local

    if statut_bc is None:
        logger.warning(
            "Valeur de statut inconnue du mapping BC : %r — envoyée telle quelle (risque 400).",
            statut_local,
        )
        statut_bc = statut_local

    return {
        "CodeCollaborateur": log["id"],
        "CodeRessource":     log["id"],
        "DateHeure":         _format_datetime_bc(log["datetime"]),
        "PointageType":      type_bc,
        "ScoreConcordance":  log["score"],
        "SourcePoste":       log["source_poste"],
        "Statut":            statut_bc,
    }


# ── Envoi d'un log ────────────────────────────────────────────────────────────

def envoyer_log(fichier: Path) -> bool:
    """
    Tente un POST OData pour un fichier log.
    Retourne True si l'enregistrement est accepté par BC (ou déjà présent).
    Retourne False si BC est injoignable ou retourne une erreur inattendue.
    """
    # Lecture du log local
    try:
        with open(fichier, encoding="utf-8") as f:
            log = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.error("Lecture de %s échouée : %s — fichier ignoré.", fichier.name, e)
        # Fichier corrompu : on l'archive quand même pour ne pas bloquer la file
        return True

    payload = construire_payload(log)

    try:
        resp = requests.post(
            ODATA_URL,
            json=payload,
            auth=(ODATA_USER, ODATA_PASSWORD),
            timeout=15,
            # verify=True  — mettre verify=False uniquement si certificat auto-signé en dev
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
    except requests.exceptions.SSLError as e:
        logger.error("Erreur TLS pour %s : %s", fichier.name, e)
        return False
    except requests.exceptions.ConnectionError:
        logger.warning("BC indisponible — %s conservé en file d'attente.", fichier.name)
        return False
    except requests.exceptions.Timeout:
        logger.warning("Timeout OData — %s conservé en file d'attente.", fichier.name)
        return False
    except requests.exceptions.RequestException as e:
        logger.error("Erreur réseau inattendue pour %s : %s", fichier.name, e)
        return False

    # 201 Created : enregistrement accepté
    if resp.status_code == 201:
        logger.info("Envoyé avec succès : %s", fichier.name)
        return True

    # 400 Internal_EntityWithSameKeyExists : doublon rejeté par la contrainte unique K1
    # (BC 26 renvoie 400, pas 409, sur violation d'index unique)
    # 409 gardé pour compatibilité avec d'éventuelles versions BC antérieures
    if resp.status_code in (400, 409):
        if resp.status_code == 400:
            try:
                err_code = resp.json().get("error", {}).get("code", "")
            except ValueError:
                err_code = ""
            if "entitywithsamekeyexists" not in err_code.lower():
                # 400 générique (payload malformé, champ manquant…) — conserver pour investigation
                logger.error(
                    "Erreur de validation BC (400) pour %s : %s",
                    fichier.name, resp.text[:300],
                )
                return False
        logger.warning(
            "Doublon détecté côté BC (%s) pour %s — marqué comme envoyé.",
            resp.status_code, fichier.name,
        )
        return True

    # 401/403 : problème d'authentification — inutile de retenter immédiatement
    if resp.status_code in (401, 403):
        logger.error(
            "Authentification refusée (%s) — vérifiez ODATA_USER / ODATA_PASSWORD.",
            resp.status_code,
        )
        return False

    # Autre erreur serveur : on laisse dans la file pour un retry ultérieur
    logger.error(
        "Réponse inattendue %s pour %s : %s",
        resp.status_code, fichier.name, resp.text[:300],
    )
    return False


# ── Archivage ─────────────────────────────────────────────────────────────────

def archiver(fichier: Path) -> None:
    """Déplace un log envoyé vers queue/sent/ pour traçabilité."""
    SENT_DIR.mkdir(parents=True, exist_ok=True)
    dest = SENT_DIR / fichier.name
    # Éviter l'écrasement si un fichier homonyme existe déjà dans sent/
    if dest.exists():
        dest = SENT_DIR / f"{fichier.stem}_dup{fichier.suffix}"
    shutil.move(str(fichier), str(dest))


# ── Synchronisation complète ──────────────────────────────────────────────────

def synchroniser() -> int:
    """
    Point d'entrée principal : parcourt queue/*.json et tente d'envoyer chaque log.
    Les succès sont archivés dans queue/sent/ ; les échecs restent en queue/ (retry).

    Codes de retour :
        0 — tout envoyé (ou rien à envoyer)
        2 — au moins un pointage reste en file (BC injoignable, cas géré)
    """
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    fichiers = sorted(QUEUE_DIR.glob("*.json"))

    if not fichiers:
        logger.info("Aucun log en attente d'envoi.")
        return 0

    logger.info("%d log(s) à synchroniser vers BC.", len(fichiers))
    succes, echecs = 0, 0

    for fichier in fichiers:
        if envoyer_log(fichier):
            archiver(fichier)
            succes += 1
        else:
            echecs += 1

    logger.info(
        "Synchronisation terminée — %d envoyé(s), %d en attente (prochaine tentative).",
        succes, echecs,
    )
    return 2 if echecs > 0 else 0


if __name__ == "__main__":
    try:
        sys.exit(synchroniser())
    except Exception:
        tb = traceback.format_exc()
        logger.error("Exception non gérée :\n%s", tb)
        try:
            SYNC_ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(SYNC_ERROR_LOG, "a", encoding="utf-8") as f:
                f.write(f"\n--- {datetime.now().isoformat(timespec='seconds')} [sync_bc.py] ---\n{tb}")
        except OSError:
            pass
        sys.exit(1)
