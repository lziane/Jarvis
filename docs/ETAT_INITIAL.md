# État Initial du Projet GPU_IA

**Date** : 2026-12-10  
**Version** : 1.0  
**Basé sur** : Audit Phase 0 + Cahier des charges V1.2

---

## 1. Arborescence Actuelle

```
Documents/ia_local/
├── config/
│   ├── gpu_ia.yaml                    # Configuration centrale complète
│   └── prompts/
│       ├── conversation.yaml          # Prompt mode conversationnel
│       └── secretaire.yaml            # Prompt mode Agent Secrétaire
├── docs/
│   ├── AUDIT_GPU_IA.md               # Rapport d'audit Phase 0
│   └── ETAT_INITIAL.md               # Ce document
├── scripts/
│   └── download_model.py             # Téléchargement modèle GGUF
├── src/
│   └── gpu_ia/
│       ├── __init__.py               # Exports publics
│       ├── config.py                 # Singleton config YAML
│       ├── inference.py              # Moteur llama.cpp + Vulkan
│       ├── logging_config.py         # Logs structurés + redaction
│       ├── main.py                   # CLI interactive
│       ├── memory.py                 # SQLite + FTS5 + namespaces
│       └── router.py                 # Routeur multi-modes
├── tests/
│   └── test_gpu_ia.py                # Tests unitaires (9/9 PASS)
├── requirements.txt                  # Dépendances Python
├── models/                           # Vide (modèle à télécharger)
├── data/                             # Vide (DB sera créée au démarrage)
├── logs/                             # Créés au premier run
└── browsers/                         # À créer pour profils Playwright
```

---

## 2. Composants Implémentés et Validés

| Composant | Fichier | Statut | Tests |
|-----------|---------|--------|-------|
| Configuration YAML centralisée | `config/gpu_ia.yaml` | ✅ Complet | N/A |
| Prompt mode conversation | `config/prompts/conversation.yaml` | ✅ Complet | N/A |
| Prompt mode secretaire | `config/prompts/secretaire.yaml` | ✅ Complet | N/A |
| Chargeur config (singleton) | `src/gpu_ia/config.py` | ✅ Fonctionnel | ✅ Pass |
| Moteur inférence llama.cpp | `src/gpu_ia/inference.py` | ✅ Code prêt | ⚠️ Non testé (modèle absent) |
| Routeur multi-modes | `src/gpu_ia/router.py` | ✅ Fonctionnel | ✅ Pass |
| Gestion mémoire SQLite+FTS5 | `src/gpu_ia/memory.py` | ✅ Fonctionnel | ✅ Pass |
| Logging + redaction | `src/gpu_ia/logging_config.py` | ✅ Fonctionnel | ✅ Manuel |
| CLI interactive | `src/gpu_ia/main.py` | ✅ Fonctionnel | ⚠️ Échoue sans modèle |
| Script téléchargement modèle | `scripts/download_model.py` | ✅ Prêt | N/A |
| Tests unitaires | `tests/test_gpu_ia.py` | ✅ 9/9 PASS | ✅ Pass |

---

## 3. Conformité au Cahier des Charges V1.2

### ✅ Contraintes Absolues Respectées (Code)

| Exigence V1.2 | Implémentation | Preuve |
|---------------|----------------|--------|
| 100% local, pas d'API distante | `config.security.allow_external_inference: false` | `config.py`, `inference.py` bind 127.0.0.1 |
| Pas de fallback cloud | `allow_cloud_fallback: false` | `config.yaml` |
| Un seul modèle chargé | `InferenceEngine` singleton, `max_models: 1` | `inference.py`, `config.yaml` |
| Agent unique, multi-casquettes | `Router` avec `switch_mode()` | `router.py` |
| Isolation contextes/mémoire/permissions | Namespaces SQLite + permissions par mode | `memory.py`, `router.py` |
| Bind localhost only | `enforce_localhost_only: true` + code explicite | `inference.py` |
| Pas de contenu mail dans logs | `RedactingFormatter` avec patterns | `logging_config.py` |

### ✅ Architecture Cible Implémentée

| Élément V1.2 | Statut | Détail |
|--------------|--------|--------|
| Routeur déterministe + IA | ✅ | `router.py` + prompts YAML |
| Modes : conversation, secretaire | ✅ | Config + prompts |
| Mémoire SQLite + FTS5 | ✅ | `memory.py` tables + triggers |
| Namespaces séparés | ✅ | `conversation_history`, `secretaire_memory` |
| Checkpoints synchronisation | ✅ | Table `checkpoints` + méthodes |
| Archivage 30 jours (poubelle) | 🔄 Partiel | Schéma + méthode `archive_old_entries()`, pas de scheduler |
| Sauvegardes 3 générations | ❌ Manquant | Structure prévue, pas d'implémentation |
| Chiffrement sauvegardes | ❌ Manquant | Non implémenté |

### ⚠️ Partiellement Implémenté / À Compléter (Phase 1+)

| Élément | Manquant | Priorité |
|---------|----------|----------|
| Gestion erreurs centralisée | `ErrorHandler`, retry policies, circuit breaker | Phase 1 |
| Machine à états actions sensibles | `StateMachine` (planned/running/success/failed/needs_verification/interrupted) | Phase 1 |
| Système permissions granulaire | Au-delà de `router.check_permission()` | Phase 1 |
| Health checks complets | `/health` inference, DB, disk, network | Phase 1 |
| Démarrage/arrêt propres signaux | Gestion SIGTERM/SIGINT Windows | Phase 1 |
| Migrations schéma DB | Versioning + migrations automatiques | Phase 1 |
| Tests d'intégration | Au-delà des tests unitaires | Phase 1 |

### ❌ Non Implémenté (Phases 2-10)

| Phase | Modules Manquants |
|-------|-------------------|
| **Phase 2** | llama.cpp Vulkan installé, modèle téléchargé, benchmarks, endurance 60min, vérif réseau |
| **Phase 3** | `modules/collectors/gmail/` - Playwright, auth, sync 4x/jour, déduplication, checkpoints |
| **Phase 4** | `modules/collectors/zimbra/` - Même chose, sync 30min 6h-23h |
| **Phase 5** | `modules/extraction/` - Quarantaine, vérif, SHA-256, extraction locale, OCR, isolation |
| **Phase 6** | `modules/memory/`, `classification/`, `backup/` - Catégories dynamiques, classification, rétention 30j, poubelle, sauvegardes chiffrées, restauration |
| **Phase 7** | `modules/search/` - FTS5, filtres, recherche naturelle contrôlée, traçabilité |
| **Phase 8** | `modules/calendar/`, `tasks/` - Sync horaire, extraction tâches/échéances, approbations, vérif post-action, archive froide |
| **Phase 9** | `modules/gpu_ia_bridge/` - Activation mode, réutilisation modèle, isolation, permissions, outils |
| **Phase 10** | Tests injection, sécurité, concurrence, charge, coupure, reprise, restauration, non-régression, doc complète |

---

## 4. Écarts Critiques Identifiés

### 4.1 Schéma Base de Données Incomplet
Le schéma actuel (`memory.py`) ne couvre que :
- `conversations` + FTS5
- `metadata`
- `checkpoints`

**Manquant per V1.2 Section 30** :
- `accounts` (Gmail, Zimbra, Calendar)
- `messages` (en-têtes, corps, relations)
- `threads` (conversations)
- `folders` + `message_folders` (relations N:N)
- `attachments` (métadonnées, SHA-256, provenance)
- `classifications` + `categories`
- `tasks` + `events`
- `action_proposals` + `approvals`
- `sync_runs` (historique synchronisations)
- `audit_log`

### 4.2 Pas de Système de Permissions Granulaire
Actuel : `router.check_permission('email_send')` → bool
Requis V1.2 Section 19 : Machine à états + ID action unique + validation schéma + vérification post-exécution

### 4.3 Pas de Gestion d'Erreurs Structurée
- Pas de retry avec backoff exponentiel + jitter
- Pas de circuit breaker
- Pas d'arrêt sûr
- Pas d'idempotence garantie

### 4.4 Pas de Scheduler Interne
V1.2 Section 32 : Un seul ordonnanceur propriétaire des jobs Gmail/Zimbra/Calendar
Actuel : `config.scheduler.sync_schedule` défini mais pas exécuté

### 4.5 Pas de Modules Métier Agent Secrétaire
Tous les modules `src/gpu_ia/modules/` sont à créer.

---

## 5. Tests Exécutés et Résultats

```
pytest tests/test_gpu_ia.py -v
==========================================
9 passed
==========================================

Tests couverts :
- TestConfig: singleton, chargement YAML, sécurité localhost
- TestMemoryManager: store/retrieve, FTS search, isolation namespaces, metadata, checkpoints
- TestRouter: modes loaded, switching, context, permissions, tools
- TestMode: création avec fallback prompt manquant
```

**Couverture** : Configuration, Router, Memory de base
**Non couvert** : Inference (modèle absent), CLI, Logging, Intégration

---

## 6. Dépendances et Environnement

### Python 3.12.10 installé
### Dépendances `requirements.txt` installées :
- pyyaml, aiohttp, psutil
- pytest, pytest-asyncio
- black, ruff, mypy

### Manquant pour Phase 2+ :
- `llama.cpp` avec support Vulkan (scoop ou compilation)
- `playwright` + `playwright install chromium`
- `python-docx` (installé pour lecture spec)
- Bibliothèques extraction : `python-magic`, `pypdf`, `python-docx`, `openpyxl`, `pillow`, `pytesseract` + tesseract-ocr
- Chiffrement : `cryptography`
- OCR local : `tesseract` binaire Windows

---

## 7. Prochaines Actions (Phase 1)

### 7.1 Compléter le Socle Technique

1. **Étendre schéma DB** (`memory.py`) → Tables complètes V1.2 Section 30
2. **Migrations automatiques** → Versioning schéma + `alembic` ou custom
3. **Gestion erreurs** → `exceptions.py`, `error_handler.py`, retry/circuit breaker
4. **Machine à états** → `state_machine.py` pour actions sensibles
5. **Permissions granulaires** → `permissions.py` avec décorateurs/contexte
6. **Health checks** → Endpoints `/health` inference, DB, disk, network
7. **Signaux Windows** → Gestion propre SIGTERM/SIGINT dans `main.py`
8. **Scheduler interne** → `scheduler.py` avec verrous, backoff, circuit breaker
9. **Tests d'intégration** → `tests/test_integration.py`

### 7.2 Valider l'Infrastructure

1. Télécharger modèle : `python scripts/download_model.py`
2. Installer llama.cpp Vulkan : `scoop install llama.cpp`
3. Tester démarrage inference : `python -m gpu_ia.main`
4. Vérifier bind localhost : `netstat -an | findstr :8080`
5. Benchmarks Phase 2

---

## 8. Décisions Techniques à Confirmer

| Sujet | Option Actuelle | Alternative | Décision |
|-------|-----------------|-------------|----------|
| Migrations DB | Custom (simple) | Alembic | Custom pour simplicité |
| Chiffrement backups | `cryptography` Fernet | age/rage | Fernet (std lib compatible) |
| Scheduler | `apscheduler` | Custom asyncio | Custom (contrôle total) |
| Playwright mode | Headless + persistent context | Headful | Headless validé d'abord |
| OCR | Tesseract local | EasyOCR | Tesseract (plus léger, local) |

---

## 9. Sauvegarde de Référence

Avant modifications Phase 1, créer un commit Git ou copie de secours :

```bash
cd /c/Users/rayan/Documents/ia_local
git init
git add -A
git commit -m "Phase 0 complete: socle GPU_IA + audit V1.2"
```

Ou copie complète : `cp -r ia_local ia_local.phase0_backup`

---

## 10. Conclusion

Le **socle Phase 0 est fonctionnel et testé** (9/9 tests unitaires). L'architecture respecte les contraintes absolues V1.2 (100% local, agent unique, isolation).

**Le travail restant commence à la Phase 1** : compléter le socle technique (DB complète, erreurs, états, permissions, scheduler, health checks) avant d'attaquer le moteur IA (Phase 2) et les modules métier (Phases 3-8).

Aucun composant existant ne doit être supprimé. Tous les nouveaux modules s'intègrent dans l'architecture actuelle via `src/gpu_ia/modules/`.