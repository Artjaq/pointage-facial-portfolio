# Pointage facial → Business Central → Power BI

> 🎓 **Projet étudiant** — Travail de diplôme *Projet II*, formation Informatique de gestion ES (CPNE), 2026.
> Entreprise fictive : MécaPrécis Sàrl, atelier de mécanique de précision (Arc jurassien, ~10 collaborateurs).

Système de pointage par reconnaissance faciale intégré à Microsoft Dynamics 365 Business Central on-premise, avec analytique Power BI. La reconnaissance est **100 % locale** : aucune donnée biométrique ne quitte le poste de capture.

---

## Architecture

```
┌─────────────────────────┐        ┌──────────────────────────────┐        ┌─────────────────────┐
│  MacBook Air (kiosque)  │        │  BC 26.2 on-premise          │        │  VM Windows (Azure) │
│                         │        │                              │        │                     │
│  Python + InsightFace   │ OData  │  Table Pointage (50100)      │ OData  │  Power BI Desktop   │
│  Webcam → reconnaissance├───────►│  Codeunit transfert (50120)  ├───────►│  Modèle en étoile   │
│  File d'attente locale  │  POST  │  → Feuille de temps native   │  GET   │  → Publish to web   │
└─────────────────────────┘        └──────────────────────────────┘        └─────────────────────┘

┌─────────────────────────┐
│  Formulaire HTML/JS     │ OData GET (projets) + REST POST
│  Saisie manuelle heures ├───────► Feuille de temps BC
└─────────────────────────┘
```

Trois flux :

- **Flux A — Reconnaissance faciale** : webcam → identification locale → POST OData vers une table d'atterrissage custom → transfert vers la feuille de temps BC.
- **Flux B — Saisie manuelle** : formulaire web → lecture des projets BC (OData GET) → écriture des heures (REST POST).
- **Flux C — Analytique** : BC → flux OData → Power BI → dashboard publié.

---

## Confidentialité & conformité (nLPD)

Les données biométriques sont des **données sensibles** au sens de la nouvelle Loi fédérale sur la protection des données (nLPD, Suisse). Principe de minimisation appliqué strictement :

| Donnée | Localisation | Quitte le poste ? |
|---|---|---|
| Images / flux webcam | Mémoire vive uniquement | ❌ Jamais |
| Encodages faciaux (embeddings) | Disque local du kiosque | ❌ Jamais |
| ID collaborateur, horodatage, type E/S, score | → Business Central | ✅ Seuls ces 4 champs |

Aucune image ni encodage n'entre dans BC ni dans ce dépôt. Les fichiers de file d'attente (`queue/*.json`) et tout artefact biométrique sont exclus via `.gitignore`.

---

## Stack technique

| Composant | Technologie |
|---|---|
| Reconnaissance faciale | Python 3, InsightFace / face_recognition (dlib), OpenCV — exécution locale, Apple Silicon |
| ERP | Business Central 26.2 on-premise, extension AL custom |
| Ingestion | OData V4 (POST), authentification NavUserPassword + Web Service Access Key |
| Saisie manuelle | HTML/CSS/JS vanilla, OData GET + REST POST |
| BI | Power BI Desktop (VM Windows Azure), connexion par flux OData, DAX, Power Query |
| Automatisation | Daemon de synchronisation Python (threading), Job Queue BC (~1 min) |

---

## Composants

### 1. Client Python (`recognize.py`)

Mode kiosque continu :

- Capture webcam → détection et identification par comparaison d'embeddings (seuil de concordance).
- **Cooldown de 10 s** par collaborateur pour éviter les pointages en rafale.
- **File d'attente locale** : chaque pointage est écrit en JSON dans `queue/`, puis un **daemon de synchronisation** (thread dédié, `threading.Lock`, retry toutes les 30 s) envoie vers BC et déplace le fichier vers `sent/`. Le système tolère ainsi une indisponibilité de BC sans perte de données (fonctionnement offline-first).
- Envoi : POST OData sur `/api/prf/pointage/v1.0/` avec uniquement les 4 champs autorisés.

### 2. Extension AL Business Central

| Objet | Rôle |
|---|---|
| Table **50100** `Pointage Reconnaissance` | Table d'atterrissage des pointages bruts (clé unique anti-doublon) |
| Table **50101** `Prévision Charge` | Heures prévues par collaborateur/jour (comparaison prévu/réalisé) |
| Codeunit **50120** | Transfert pointages → feuille de temps, recalcul journalier complet |
| Page API **50110** `PRF Pointage Rec. API` | Endpoint OData V4 exposé pour l'ingestion |

**Pourquoi une table d'atterrissage ?** Les tables natives de feuille de temps BC (950/951/952) ne sont pas accessibles en écriture via web service. La table custom 50100 sert de point d'entrée contrôlé ; la logique AL alimente ensuite les tables natives via la couche applicative (jamais d'insertion SQL directe, invisible pour le service tier).

**Idempotence à trois niveaux :**

1. Clé unique sur la table 50100 → les doublons sont rejetés en HTTP 400.
2. Flag « Traité » → les enregistrements déjà transférés sont ignorés.
3. Recalcul journalier complet (`:=` et non `+=`) → aucun double comptage en cas de réexécution.

Le transfert est déclenché par une **Job Queue Entry** (~1 exécution/minute), sans intervention manuelle.

### 3. Dashboard Power BI

- Connexion par **flux OData** (le connecteur natif « Dynamics 365 Business Central » cible l'édition cloud, inadapté à l'on-premise).
- **Modèle en étoile** : table de faits (pointages) + dimensions créées en DAX (calendrier, collaborateurs).
- Visualisations : évolution temporelle des heures, KPI de conformité, comparatif prévu/réalisé.
- Publication : Power BI Service → *Publish to web*.

---

## Structure du dépôt

```
.
├── python/
│   ├── recognize.py          # Kiosque de reconnaissance + daemon de sync
│   └── enroll.py             # Enrôlement des collaborateurs (local)
├── al-extension/
│   ├── src/                  # Tables, codeunit, pages API
│   └── app.json
├── form/
│   └── saisie-heures-bc.html # Formulaire de saisie manuelle
├── powerbi/                  # Captures + mesures DAX documentées
├── docs/
│   ├── architecture.md       # Client Python, flux d'écriture BC, chaîne complète
│   ├── api.md                # Référence API OData (heures journalières)
│   └── analyse-risques.md    # Risques, coûts (TCO), ROI, business cases
└── README.md
```

---

## Limites & pistes d'évolution

- **Environnement de démonstration** : instance CRONUS (licence de démo) — les écritures OData y sont restreintes à certaines plages de dates.
- **Scénario de production envisagé** : Raspberry Pi *headless* et *fanless* en atelier, retour utilisateur par LED/buzzer au lieu du bandeau de confirmation à l'écran.
- Authentification : NavUserPassword retenu pour la compatibilité multiplateforme ; Entra ID serait préférable en production.

---

## Contexte académique

Projet réalisé dans le cadre du module *Projet II — Intégration de données externes dans Business Central* (CPNE, Informatique de gestion ES). Rapport complet de 42 pages et soutenance orale en juillet 2026. Le code est publié à titre de portfolio ; l'entreprise MécaPrécis Sàrl est fictive et aucune donnée personnelle réelle n'a été utilisée.

## Licence

MIT — libre réutilisation à des fins d'apprentissage.
