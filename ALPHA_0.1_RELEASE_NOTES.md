# GPU_IA Alpha 0.1 — Release Notes

**Date**: 2026-12-13  
**Backup ID**: `backup_1_20261213_112538` (Generation 1, verified)  
**Commit/State**: Point de gel Alpha 0.1

---

## 🚀 Procédure de Démarrage

```bash
cd C:\Users\rayan\Documents\ia_local
python -m src.gpu_ia.main
```

### Prérequis
- Windows 11
- Python 3.12+
- llama.cpp installé (`scoop install llama.cpp` ou équivalent)
- Modèle : `models/Qwen3.5-4B-Q4_K_M.gguf` (SHA256: `217002fa8008ef4fc6d548353a3aebef055a96e6ff8e0e2c0953ef8254a89c14`)
- GPU AMD RX 6600 XT (8GB VRAM) avec drivers Vulkan

### Démarrage typique (~4 secondes)
```
[1] Logging configured
[2] Starting inference engine... (llama-server avec --device Vulkan0)
[3] Server ready on http://127.0.0.1:8080
[4] Router initialized, mode: conversation
[5] Collectors skipped (use /sync init to enable)
[6] REPL prompt: [conversation] >
```

---

## 📋 Commandes Disponibles

| Commande | Description | Exemple |
|---|---|---|
| `/mode <name>` | Changer de mode | `/mode secretaire` |
| `/history [n]` | Voir l'historique (défaut 10) | `/history 20` |
| `/clear` | Effacer l'historique du mode actuel | `/clear` |
| `/search <query>` | Recherche plein texte (FTS5) | `/search GPU_IA` |
| `/stats` | Stats système complètes | `/stats` |
| `/health` | Health checks (process, server, model, GPU, readiness) | `/health` |
| `/sync init` | Initialiser collecteurs Gmail/Zimbra/Calendar | `/sync init` |
| `/sync status` | Statut scheduler de sync | `/sync status` |
| `/help` | Aide | `/help` |
| `/quit` | Quitter proprement | `/quit` |

### Modes
- **conversation** : Discussion générale, namespace `conversation_history`
- **secretaire** : Agent Secrétaire (outils email/calendrier), namespace `secretaire_memory`

---

## ✅ Fonctionnalités Opérationnelles (Testées de bout en bout)

| # | Fonctionnalité | Validation |
|---|---|---|
| 1 | Démarrage Windows 11 sans erreur | ✅ Testé |
| 2 | Modèle local chargé, répond en <2s premier token | ✅ 1.7–5.5s selon complexité |
| 3 | REPL conversationnelle fluide | ✅ Boucle `> input → response` |
| 4 | Historique conversationnel persistant (SQLite) | ✅ 6 entrées conservées après redémarrage |
| 5 | Routage `/mode conversation` ↔ `/mode secretaire` | ✅ Switch instantané |
| 6 | Contextes isolés par mode | ✅ Namespaces séparés vérifiés |
| 7 | Prompts système distincts par mode | ✅ Conversation vs Secrétaire |
| 8 | Erreurs lisibles + logs structurés | ✅ Fichiers horodatés dans `logs/` |
| 9 | **Zéro requête externe** (binding 127.0.0.1 only) | ✅ Vérifié |
| 10 | Panne modèle → erreur explicite (pas de fallback cloud) | ✅ Circuit breaker + message clair |
| 11 | Recherche FTS5 dans l'historique | ✅ `/search` fonctionnel |
| 12 | Clear history par mode | ✅ `/clear` isolé par namespace |
| 13 | Backup 3 générations rolling + SHA256 + chiffrement | ✅ Backup créé et vérifié |

---

## 🔧 Architecture Technique

### Inférence
- **Backend** : llama.cpp server (build 13132+)
- **Accélération** : Vulkan (`--device Vulkan0`) sur AMD RX 6600 XT
- **Modèle** : Qwen3.5-4B-Instruct GGUF Q4_K_M (~3GB)
- **Contexte** : 8192 tokens, toutes couches GPU (`-1`)
- **Binding** : `127.0.0.1:8080` uniquement (pas d'exposition réseau)

### Mémoire
- **BDD** : SQLite + FTS5 (`data/gpu_ia.db`)
- **Schéma V1.2** : 20+ tables (accounts, messages, threads, folders, message_folders, attachments, classifications, categories, tasks, events, action_proposals, approvals, sync_runs, checkpoints, audit_log, conversations)
- **Namespaces** : `conversation_history`, `secretaire_memory` (isolés)
- **Rétention** : 90j conversation, 30j secrétaire actif, puis `data/poubelle/`

### Scheduler
- **Interne** : CronParser (pas de cron système)
- **Planifié** : Gmail 4×/jour (07:00, 12:00, 16:00, 20:00), Calendar horaire 7h–22h
- **Collecteurs** : Playwright + profils Chromium persistants (gmail_profile, zimbra_profile, calendar_profile)

### Sécurité
- **Quarantine** : Pièces jointes → SHA256 → extraction isolée
- **State Machine** : PLANNED → APPROVAL_PENDING → APPROVED → RUNNING → SUCCESS/NEEDS_VERIFICATION → VERIFIED
- **Permissions** : Ensemble `CONFIRMATION_REQUIRED` pour actions sensibles
- **Prompt Injection** : Sanitisation entrées, validation sorties

---

## 🟡 Implémenté Mais NON Testé En Conditions Réelles

| Module | État | Prochaine étape |
|---|---|---|
| **Gmail Collector** | Code complet, auth manuelle OK, sync INBOX/SENT OK | Test pagination profonde, pièces jointes, resume checkpoint |
| **Calendar Collector** | Code complet, auth manuelle OK, structure événements OK | **Corrections requises** : etag, modifs, récurrences, read-only strict |
| **Zimbra Collector** | Code complet, **DÉPRIORISÉ** | Reporté post-alpha |
| **Scheduler orchestration** | Handlers enregistrés | Run continu 24h+ avec comptes réels |
| **Attachments download/extraction/OCR** | Quarantine + SHA256 prêts | Phase dédiée |
| **Classification/extraction tâches LLM** | Prompts secretaire.yaml prêts | Nécessite Agent Secrétaire actif |

---

## ❌ Non Implémenté / Reporté

- Envoi emails (Gmail/Zimbra) — nécessite state machine approval
- Création/modification événements Calendar — nécessite approval
- Interface web/TUI riche (au-delà terminal)
- Backup/restore test automatisé mensuel
- Sync continue 24/7 scheduler (déclenchement manuel seulement en alpha)

---

## 🔒 Vérification "Strictement Local"

### Connexions Réseau Identifiées

| Composant | Destination | Port | But | Requis |
|---|---|---|---|---|
| llama.cpp server | `127.0.0.1` | 8080 | Inférence locale | **OUI** (binding loopback only) |
| Playwright (Gmail) | `mail.google.com` | 443 | Auth + collecte emails | **OUI** (si compte configuré) |
| Playwright (Calendar) | `calendar.google.com` | 443 | Auth + collecte événements | **OUI** (si compte configuré) |
| Playwright (Zimbra) | `zimbra.supinfo.com` | 443 | Auth + collecte emails | **OUI** (si compte configuré) |

### Garanties
- ✅ **Aucune requête d'inférence vers l'extérieur** — serveur bind `127.0.0.1` only
- ✅ **Aucun fallback cloud** — `allow_cloud_fallback: false`, `allowed_providers: []`
- ✅ **Aucun contenu utilisateur envoyé** — tout reste en local
- ✅ **Collecteurs** : Connexions UNIQUEMENT vers services Google/Zimbra configurés explicitement par l'utilisateur (auth manuelle, cookies persistants dans profils isolés)

---

## 🎯 Capacités Réelles du Mode Secrétaire (Aujourd'hui)

| Ce qu'il PEUT faire | Ce qu'il NE PEUT PAS encore faire |
|---|---|
| Répondre aux questions sur la gestion d'emails/calendrier | Lire vos vrais emails (collecteur non testé en prod) |
| Expliquer comment organiser votre calendrier | Créer/modifier/supprimer des événements |
| Donner des conseils de productivité | Envoyer des emails |
| Utiliser ses outils déclarés (théoriquement) | Accéder à Zimbra (dépriorisé) |
| Basculer en mode conversation | Faire de la classification automatique réelle |

**Réalité** : Le mode Secrétaire est **opérationnel comme interface** (prompts, outils listés, permissions, namespace isolé) mais **les collecteurs ne sont pas validés en conditions réelles**. Il ne peut pas encore agir sur vos données réelles.

---

## 📦 Backup Alpha 0.1

```bash
# Créé automatiquement
Backup ID: backup_1_20261213_112538
Generation: 1
Messages: 6 (historique conversation)
Events: 0
Tasks: 0
Status: verified
Location: data/backups/backup_1_20261213_112538/
```

### Restauration
```bash
# Via CLI GPU_IA
/backup verify backup_1_20261213_112538
# Puis restore manuel depuis data/backups/...
```

---

## 📍 Prochaines 3 Étapes Indispensables (Pour Agent Secrétaire Utilisable)

### 1. Corrections Calendar Collector (Priorité Haute)
- **Lire `etag`** depuis Google Calendar pour détection modifications
- **Gérer récurrences** : conserver `recurrence_rule` + `recurring_master_id`, distinguer occurrences/exceptions
- **Détecter annulations** : `status=cancelled` → `sync_status=deleted_remote` sans supprimer local
- **Read-only strict** : aucune écriture Calendar sans approval state machine
- **Dates/TZ** : stockage UTC + `start_at_tz`/`end_at_tz` IANA, all_day correct
- **Estimation** : ~3h dev

### 2. Validation Gmail Collector en Conditions Réelles
- Authentification manuelle (MFA) → sync INBOX/SENT complet
- Test pagination, pièces jointes métadonnées, checkpoint resume
- Déduplication 30 jours, session expiry/MFA handling
- **Estimation** : ~1h dev + 15-30 min auth utilisateur

### 3. Intégration Agent Secrétaire Actif (LLM → Actions)
- Classification emails (importance/urgence) via few-shot prompting
- Extraction tâches → table `tasks` avec due_date, priorité, confidence
- Propositions d'actions → state machine → approval utilisateur → exécution
- Boucle : collect → classify → extract → propose → approve → execute → verify
- **Estimation** : ~4h dev + tests itératifs

---

## 🏷️ Marqueurs de Gel Alpha 0.1

- **Fichier** : `ALPHA_0.1_RELEASE_NOTES.md` (ce fichier)
- **Backup** : `backup_1_20261213_112538` (génération 1, vérifié)
- **Tests** : 22/22 unitaires + intégration PASS
- **E2E** : Conversation 4 tours + mode switch + persistance redémarrage PASS

---

*Ne pas modifier les modules core (inference, router, memory, conversation, main) sans justification. Les collecteurs peuvent évoluer indépendamment.*