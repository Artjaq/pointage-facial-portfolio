# Client Python — Reconnaissance faciale & synchronisation BC

Module local de pointage : capture webcam, identification du collaborateur et envoi des pointages vers Business Central via OData. **Toute la reconnaissance s'exécute en local** — aucune image ni encodage biométrique ne quitte cette machine.

## Scripts

| Script | Cas d'usage | Rôle |
|---|---|---|
| `enroll.py` | UC-01 | Enrôlement d'un collaborateur : 15 captures webcam automatiques → encodages 128-D → ré-entraînement du classifieur KNN |
| `recognize.py` | UC-02 | Borne de pointage : reconnaissance continue, déduction entrée/sortie, écriture des logs en file d'attente |
| `sync_bc.py` | UC-03 | Synchronisation de la file d'attente vers BC (POST OData), exécutable seul ou appelé par `recognize.py` |
| `config.example.py` | — | Modèle de configuration à copier en `config.py` (ignoré par git) |

## Installation

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.py config.py   # puis renseigner les valeurs ODATA_* et CAMERA_INDEX
```

> macOS : autoriser l'accès caméra au terminal (Réglages → Confidentialité → Caméra). `dlib` nécessite CMake ; sur Apple Silicon, `pip install dlib` compile nativement.

## Utilisation

```bash
# 1. Enrôler un collaborateur (15 captures, variez légèrement l'angle)
python enroll.py --id EMP-042

# 2. Lancer la borne en mode continu (kiosque)
python recognize.py

# 3. (Optionnel) Forcer une synchro manuelle de la file d'attente
python sync_bc.py
```

Modes de `recognize.py` :

- *(défaut)* — mode borne continu : caméra active en permanence, bannière de confirmation à chaque pointage, ne quitte jamais (Q pour arrêter).
- `--once` — un pointage validé puis fermeture (démonstration contrôlée) ; attend la fin de l'envoi BC avant de quitter.
- `--type entree|sortie` — force le type ; sinon déduit de l'historique du jour du collaborateur.

## Fonctionnement

### Pipeline de reconnaissance

1. Capture webcam → détection de visage (HOG, frame réduite 50 % pour la performance).
2. Encodage 128-D (`face_recognition`/dlib) → classification **KNN** (distance euclidienne, pondération par distance).
3. Double seuil configurable :
   - `DISTANCE_MAX = 0.55` — au-delà, visage rejeté comme *Inconnu* (plus strict que la tolérance dlib par défaut de 0.6 → moins de faux positifs).
   - `SEUIL_CONCORDANCE = 0.50` — score (= 1 − distance) minimum pour un pointage **OK** ; la zone grise 0.45–0.50 est marquée **À vérifier**.
4. **Anti-rebond** : cooldown de 10 s par collaborateur (`COOLDOWN_SECONDS`).
5. Bannière plein écran de confirmation (vert = entrée, orange = sortie) pendant 3,5 s.

### Synchronisation offline-first

```
recognize.py ──► queue/*.json ──► sync_bc.py ──► POST OData ──► BC (table 50100)
                     │                                │
                     │ échec réseau : le fichier      │ succès ou doublon :
                     │ reste en file (retry 30 s)     ▼
                     └──────────────────────────► queue/sent/
```

- Chaque pointage est écrit en JSON local (nom horodaté + UUID court → **idempotence** côté sync).
- Un thread de retry (`threading.Lock`, non-bloquant) relance la synchro toutes les 30 s en mode borne : BC peut être indisponible sans perte de données.
- `sync_bc.py` gère finement les réponses BC : `201` = envoyé, `400 EntityWithSameKeyExists` = doublon (marqué envoyé — BC 26 renvoie 400 et non 409 sur violation d'index unique), `400` générique = conservé pour investigation, `401/403` = alerte credentials, timeout/connexion = retry ultérieur.
- Les datetimes naïfs reçoivent l'offset local avant envoi (BC attend un `Edm.DateTimeOffset` valide et stocke en UTC).
- Résilience webcam : reconnexion automatique (5 tentatives) après perte du flux AVFoundation.

### Données transmises à BC

Seuls 4 champs quittent la machine : code collaborateur, horodatage, type entrée/sortie, score de concordance (+ identifiant du poste). Les images et encodages restent dans `enrol_data/`, exclu du dépôt.

## Configuration (`config.py`)

| Constante | Défaut | Description |
|---|---|---|
| `DISTANCE_MAX` | `0.55` | Distance KNN max avant rejet *Inconnu* |
| `SEUIL_CONCORDANCE` | `0.50` | Score minimum pour statut OK (sinon *À vérifier*) |
| `COOLDOWN_SECONDS` | `10` | Anti-double pointage par collaborateur |
| `CAMERA_INDEX` | `1` | Index webcam (1 si Continuity Camera occupe le 0) |
| `ODATA_URL` / `ODATA_USER` / `ODATA_PASSWORD` | — | Endpoint et compte de service BC |
| `SOURCE_POSTE` | `POSTE-01` | Identifiant du terminal, transmis dans chaque log |
