# Architecture — Pointage par reconnaissance faciale & analyse présence/charge

> Documentation technique consolidée : client Python, flux d'écriture vers Business Central, et chaîne complète jusqu'à Power BI.

---

## Vue d'ensemble

```
[Mac] Webcam → recognize.py (reconnaissance locale)
   → queue/*.json (file d'attente locale)
   → sync_bc.py (OData POST, Basic Auth)
[BC]  → table 50100 Pointage Reconnaissance (Traite=false)
   → Job Queue → codeunit 50120 (génération auto, toutes les minutes)
   → Feuille de temps native BC (heures réelles)
[Power BI] → OData → dashboard (heures réelles + comparaison prévu/réalisé)
```

Le système repose sur trois flux :

- **Flux A — Reconnaissance faciale** : webcam → identification locale → POST OData vers une table d'atterrissage custom → transfert vers la feuille de temps BC.
- **Flux B — Saisie manuelle** : formulaire web → lecture des projets BC (OData GET) → écriture des heures (REST POST).
- **Flux C — Analytique** : BC → flux OData → Power BI → dashboard publié.

L'ensemble fonctionne sans intervention manuelle entre le pointage et l'apparition des heures dans le dashboard.

### Principe et contraintes d'architecture

La reconnaissance faciale s'exécute **100 % en local** sur le poste de capture (MacBook Air, Apple Silicon). Aucune donnée biométrique (image, encodage) ne quitte le poste : seuls les champs métier d'un pointage (identité, horodatage, type, score, statut) sont transmis à BC via OData. Ce choix répond à la contrainte de minimisation nLPD/RGPD.

| Donnée | Localisation | Quitte le poste ? |
|---|---|---|
| Images / flux webcam | Mémoire vive uniquement | ❌ Jamais |
| Encodages faciaux (embeddings) | Disque local du kiosque | ❌ Jamais |
| ID collaborateur, horodatage, type E/S, score | → Business Central | ✅ Seuls ces 4 champs |

Pile technique : `face_recognition` (dlib, encodage 128-D), `opencv-python` (capture webcam, affichage), `scikit-learn` (classifieur KNN), `requests` (envoi OData), `numpy`.

---

## Client Python

### Modules

| Module | Rôle |
|---|---|
| `enroll.py` | Enrôlement d'un collaborateur : capture de plusieurs photos, calcul des encodages, (ré)entraînement du classifieur KNN. |
| `recognize.py` | Reconnaissance en continu via webcam, déduction du type de pointage, écriture des logs en file d'attente. |
| `sync_bc.py` | Lecture de la file d'attente et envoi des pointages vers BC (OData POST), avec gestion des erreurs et de l'idempotence. |
| `config.py` | Configuration locale (seuils, caméra, URL/credentials OData, chemins). Non versionné. |

**Enrôlement (`enroll.py`).** Lancement : `python enroll.py --id <CODE>`. Le label est normalisé en majuscules et devient l'identité utilisée dans toute la chaîne (jusqu'au `Code Ressource` BC). Capture automatique de 15 photos à intervalle régulier (variation des angles), avec validation stricte : exactement un visage par image, sinon rejet. Les encodages sont accumulés dans `encodings.pkl` puis le classifieur KNN est réentraîné automatiquement. Les images de référence et encodages restent strictement locaux.

**Reconnaissance (`recognize.py`).** Boucle de capture webcam, détection HOG (sur image réduite à 50 % pour la performance Apple Silicon), encodage 128-D, et classification par plus proche voisin KNN. Un score de concordance (`1 − distance`) est calculé ; au-delà de `DISTANCE_MAX` le visage est rejeté comme « Inconnu ». Le type (Entrée/Sortie) est déduit automatiquement du dernier pointage du jour. Un anti-rebond (cooldown de 10 s) évite les pointages répétés.

Mode démo (`--once`) : le script effectue un seul pointage validé puis affiche un bandeau de confirmation coloré (vert « ENTREE VALIDEE » / orange « SORTIE VALIDEE ») et s'arrête. Un score sous le seuil n'écrit pas de pointage et invite à se rapprocher.

**Synchronisation (`sync_bc.py`).** Parcourt la file `queue/*.json`, envoie chaque pointage en OData POST, et archive les fichiers transmis dans `queue/sent/`. L'envoi vers BC est délégué à un **daemon de synchronisation** (thread dédié, `threading.Lock`, retry toutes les 30 s) ou, en alternative, déclenché périodiquement par `launchd` (Launch Agent macOS) en exécution « one-shot ». Un fichier en échec reste en file pour une nouvelle tentative au cycle suivant.

### Découplage et résilience

L'acquisition (`recognize.py`) et l'envoi (`sync_bc.py`) sont totalement découplés via la file d'attente locale : `recognize` écrit un JSON dans `queue/`, `sync` le lit et l'envoie. Avantages :

- **Tampon en cas d'indisponibilité de BC** : les pointages s'accumulent localement et sont rejoués automatiquement (fonctionnement offline-first).
- **Traçabilité** : chaque pointage est un fichier horodaté avec un identifiant unique.
- **Reprise sur erreur** : un échec réseau laisse le fichier en file, sans perte.

Ce découplage est un choix d'architecture délibéré : la résilience et l'audit priment sur le temps réel strict.

### Sécurité de la configuration

`config.py` contient l'URL OData et les credentials BC. Il est retiré du suivi Git et ajouté au `.gitignore` ; un modèle `config.example.py` (avec placeholders) est versionné à la place. Discipline appliquée à tout le module : les artefacts biométriques (`.pkl`, `.npy`, images d'enrôlement), les logs nominatifs (`queue/*.json`) et les fichiers de configuration locaux ne sont jamais versionnés. Un contrôle d'hygiène (recherche de chaînes sensibles) précède chaque push.

### Limites connues et évolutions

- **Déduction du type** : basée sur les logs locaux du jour. Robuste en mono-poste ; pour un déploiement multi-postes, interroger BC comme source de vérité serait préférable.
- **Qualité de reconnaissance** : dépend fortement de l'enrôlement (nombre et variété des photos) et des conditions d'éclairage. Un enrôlement soigné (15 photos variées, éclairage frontal) porte les scores au-dessus de 80 %.
- **Tri lexicographique des horodatages** : suppose des offsets homogènes sur une journée (changement d'heure ou logs naïfs mixtes non couverts).
- **`CAMERA_INDEX`** : dépend du contexte matériel — webcam Mac à l'index 0 normalement, mais l'index 1 si un iPhone est connecté (Continuity Camera prend le 0). Ne jamais lancer avec `sudo` (casse l'autorisation caméra macOS).
- **Scénario de production envisagé** : Raspberry Pi headless et fanless en atelier, retour utilisateur par LED/buzzer au lieu du bandeau de confirmation à l'écran.

---

## Flux d'écriture BC

### Format du pointage et mapping vers BC

Chaque pointage local est un JSON :

```json
{
  "id": "JEAN",
  "datetime": "2026-06-25T15:54:00+02:00",
  "type": "ENTREE",
  "score": 0.87,
  "source_poste": "POSTE-01",
  "statut": "OK"
}
```

`construire_payload()` mappe ces champs vers le schéma OData de BC :

| Champ local | Champ OData BC | Transformation |
|---|---|---|
| `id` | `CodeCollaborateur` + `CodeRessource` | même valeur (le code ressource BC = label d'enrôlement) |
| `datetime` | `DateHeure` | format `Edm.DateTimeOffset` (timezone-aware) |
| `type` | `PointageType` | `ENTREE`/`SORTIE` → `Entree`/`Sortie` (member names AL) |
| `score` | `ScoreConcordance` | décimal 0–1 |
| `source_poste` | `SourcePoste` | inchangé |
| `statut` | `Statut` | `OK`/`À vérifier` → `Valide`/`AVerifier` (member names AL) |

**Format de date.** BC attend un `Edm.DateTimeOffset` et rejette un horodatage naïf (sans fuseau) en `400 BadRequest`. `recognize.py` horodate avec `datetime.now().astimezone()` (offset local +01:00/+02:00) ; `sync_bc.py` applique un helper de rattrapage (`_format_datetime_bc()`) pour les logs déjà en file sans offset, en défense en profondeur.

**Sensibilité à la casse des enums.** OData est sensible à la casse sur les valeurs d'enum. Les *member names* AL (`Entree`/`Sortie`, `Valide`/`AVerifier`) diffèrent des *captions* affichées (`Entrée`, `Validé`, `À vérifier`). Le mapping dans `construire_payload()` traduit les valeurs locales vers les member names attendus, avec un `logger.warning` si une valeur sort du mapping (pour éviter un `400` silencieux).

**Champ `CodeRessource`.** Obligatoire (`NotBlank`, clé étrangère vers la table Resource). Sans lui, le pointage est rejeté et la contrainte d'unicité (qui porte sur ce champ) ne peut pas fonctionner.

### Idempotence

Une contrainte d'unicité protège la table 50100 `Pointage Reconnaissance` côté BC : la clé secondaire K1 porte sur `("Code Ressource", "Date-Heure", "Type")` avec `Unique = true`. Le choix de modifier K1 plutôt que créer une clé dédiée permet au `SetCurrentKey("Code Ressource", "Date-Heure")` du codeunit 50120 de rester satisfait par l'index à 3 champs (préfixe), sans doublon d'index SQL.

BC renvoie `400 Bad Request` avec le code `Internal_EntityWithSameKeyExists` sur violation de cette contrainte — **pas un `409 Conflict`**. Côté Python, `sync_bc.py` détecte ce code d'erreur (recherche insensible à la casse de `"entitywithsamekeyexists"`, pas sur le `400` brut) : un doublon est archivé comme déjà envoyé, tandis qu'un `400` générique (champ manquant, type invalide) reste en `queue/` pour investigation. Le `409` reste géré pour compatibilité ascendante.

### Authentification vers BC

Le service BC était initialement en authentification **Windows (Kerberos/Negotiate)**, inadaptée à un client macOS hors domaine Active Directory (échec systématique en 401). Décision d'architecture : bascule du Service Tier en **NavUserPassword**, et utilisation d'une **Web Service Access Key** en Basic Auth depuis le client Python. La clé est révocable et limitée aux web services — méthode standard pour un client tiers non-Windows accédant à BC via OData.

`requests` envoie l'authentification en une ligne : `auth=(ODATA_USER, ODATA_PASSWORD)` où `ODATA_PASSWORD` est la Web Service Access Key. Le Mac atteint BC via Tailscale (IP de la bastion), port 7048. Les permissions de l'utilisateur de service doivent inclure SUPER (global + société), sinon l'accès est refusé malgré une authentification correcte. Power BI est configuré en Basic Auth de la même manière.

---

## Chaîne complète

### Création de la ressource (collaborateur)

Un `Code Ressource` envoyé par le client doit correspondre à une **ressource existante dans BC** (clé étrangère `NotBlank`) : sinon le pointage est rejeté (`400`, « cannot be found in related table »). Un INSERT SQL direct dans la table Resource est invisible pour la couche applicative de BC (cache/métadonnées du service tier) — la ressource existerait en SQL mais BC répondrait 404 (même comportement sur la table des prévisions, 50101). La ressource doit donc être créée via l'interface BC (ou l'API standard / couche AL), jamais par SQL brut.

### Génération automatique des feuilles de temps (Job Queue)

Le codeunit 50120 lit les pointages non traités (`Traite=false`), les apparie (entrée/sortie) par collaborateur et par semaine, crée ou met à jour la feuille de temps native correspondante, puis marque les pointages comme traités. Conception incrémentale et idempotente : seuls les nouveaux pointages sont traités, pas de doublon.

Le codeunit est planifié dans la **File d'attente des tâches (Job Queue)** de BC : Object = Codeunit 50120, récurrence 1 minute, lundi-vendredi. Il est « Job-Queue-safe » : les appels `Message()` sont conditionnés au type de client (neutralisés en arrière-plan `ClientType::Background`), les avertissements passent par `Session.LogMessage()` (télémétrie, non bloquant). L'automatisation s'appuie ainsi sur l'ordonnanceur natif de BC côté serveur, en complément du `launchd`/daemon côté Mac.

### Intégration au dashboard Power BI

- Connexion par **flux OData** (le connecteur natif « Dynamics 365 Business Central » cible l'édition cloud, inadapté à l'on-premise).
- **Modèle en étoile** : table de faits (pointages) + dimensions créées en DAX (calendrier, collaborateurs).
- La table de dates (`CALENDAR`) couvre janvier → juillet, pour inclure à la fois les données de démonstration (janvier) et les nouvelles données (juin–juillet).
- Visualisations : évolution temporelle des heures, KPI de conformité, comparatif prévu/réalisé.
- Publication : Power BI Service → *Publish to web*.
- Un visuel vide est généralement dû au **slicer de période** mal réglé, pas à une absence de données.

### Limite d'environnement — prévisions

La licence de démonstration de BC (CRONUS) restreint les écritures **OData** à une fenêtre de dates (nov→fév). Les **prévisions** d'un collaborateur hors de cette fenêtre ne peuvent donc pas être créées via OData (ni via l'interface, le filtre venant du fichier de licence lui-même). Les **pointages** (table custom 50100) et la **génération de feuilles de temps** (couche AL) ne sont pas concernés. C'est une limite d'environnement (licence démo), pas une limite de conception.

### État validé en conditions réelles

| Maillon | État |
|---|---|
| Reconnaissance faciale (mode `--once` + bandeau) | ✅ |
| Auth Mac → BC (NavUserPassword + WS Key, via Tailscale) | ✅ |
| Pointage live → BC (HTTP 201) | ✅ |
| Idempotence (contrainte d'unicité, gestion 400 doublon) | ✅ |
| Génération feuille de temps automatique (Job Queue) | ✅ |
| Dashboard Power BI (collaborateur visible) | ✅ |
