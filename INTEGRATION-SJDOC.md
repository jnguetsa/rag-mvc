# Intégration avec le backend SJDOC

Le RAG ne gère **plus aucun droit lui-même**. Le backend SJDOC émet les jetons et calcule
les droits ; le RAG les applique. Il n'y a qu'une seule règle, et elle se trouve dans le backend.

## 1. Parcours d'une requête

```
Front (web / mobile) ──Bearer <jwt SJDOC>──▶ RAG
  1. RAG vérifie le JWT localement : HS256, même JWT_SECRET, iss = JWT_ISSUER (sjdoc),
     sub = id utilisateur (entier). Sinon 401, sans appeler le backend.
  2. RAG ──même Bearer──▶ GET {SJDOC_API_URL}/sjdoc/rbac/me/espaces-lisibles
     ◀── { "lecture": [1, 2, 3], "depot": [2], "depotCommun": false }
     Réponse gardée RIGHTS_CACHE_SECONDS (30 s par défaut, 60 max) par utilisateur.
  3. RAG applique :
     - liste, recherche, chat, téléchargement : space_id ∈ lecture ∪ {0} ;
     - dépôt, remplacement, suppression : space_id ∈ depot (∪ {0} si depotCommun).

Visiteur SANS compte : /api/v1/public/* seulement, corpus commun (space_id = 0),
liste et téléchargement, pas de chat.
```

| Réponse du backend | Réponse du RAG |
|---|---|
| 200 avec deux listes d'entiers positifs | traitement normal |
| 401 (jeton refusé, compte suspendu ou inconnu) | **401** |
| autre statut, délai dépassé, redirection, JSON inattendu | **503**, jamais « tout autoriser » |

## 2. Règles (calculées par SJDOC)

- **Membre d'un espace** : lit son espace et **tous ses ancêtres** jusqu'à la racine. Il ne lit ni ses frères ni ses enfants, et ne dépose **jamais**.
- **Admin d'un espace** : lit et dépose dans son espace **et toute sa descendance** ; il lit aussi ses ancêtres, sans pouvoir y déposer.
- **Rôle global** (super admin) : selon ses permissions, `DOCUMENT_READ` pour lire et `ESPACE_DOC_MANAGE` pour déposer, dans tous les espaces. C'est aussi le **seul** à déposer dans le corpus commun (`depotCommun`).
- **Corpus commun** (`space_id = 0`) : règlement, emplois du temps, présentation de l'école. Lisible par **tout le monde, même sans compte**.
- Un espace désactivé dans SJDOC, ou dont un ancêtre l'est, disparaît des deux listes.

## 3. Ce qui a changé dans le RAG

| Avant | Après |
|---|---|
| `space_id` en UUID, `NULL` = corpus commun | `space_id` = **idEspace SJDOC** (entier), **0 = corpus commun** public. |
| Droits dans le jeton (`spaces`, `admin`) | Droits demandés au backend (`Principal.readable` / `writable`) |
| Un membre pouvait déposer | Seul celui qui a `depot` sur l'espace dépose |
| `JWT_ISSUER` facultatif | Obligatoire (`sjdoc` par défaut) |
| `POST /api/v1/documents` sans `space_id` = corpus commun | `space_id` **obligatoire** (422 sinon), `0` pour le corpus commun |
| Fichier d'origine effacé après indexation | Fichier **conservé** (`STORAGE_DIR`) : téléchargement et visualiseur |
| `/ask` sans mémoire, réponse d'un bloc | **Conversations** côté serveur : mémoire, streaming SSE, synchronisation (voir API-CLIENT.md) |

Nouveaux fichiers :
- **v3** : `core/sjdoc_rights.py` (client HTTP), `migrations/004_espaces_sjdoc.sql`, `tests/test_security.py`.
- **v4** :
  - migration : `migrations/005_corpus_commun_conversations.sql` ;
  - dépôts : `repositories/file_storage.py`, `repositories/conversation_repository.py` ;
  - services : `services/conversation_service.py`, `services/generation_hub.py` ;
  - contrôleur : `controllers/conversation_controller.py` ;
  - limite de téléchargement : `core/rate_limit.py` ;
  - guide : `API-CLIENT.md`.

## 4. Mise en place

1. **Configuration (`.env` du RAG)** :
   - `JWT_SECRET` : la **même valeur** que dans le backend ;
   - `JWT_ISSUER=sjdoc` ;
   - `SJDOC_API_URL=http://localhost:3000`.
2. **Base du RAG** : la migration 004 **refuse de tourner** s'il reste des documents ou des jobs, car les anciens UUID ne correspondent à aucun espace. Sur une base de test :
   ```sql
   TRUNCATE rag_ingestion_jobs, rag_chunks, rag_documents;
   ```
   puis exécuter `migrations/004_espaces_sjdoc.sql`.
3. **Migration 005** (corpus commun, conversations) : à exécuter après la 004.
   - Les documents indexés **avant** la v4 n'ont pas de fichier d'origine : le téléchargement répond 404 (« Redéposez le document »).
   - Un nouveau dépôt du même fichier le complète, sans réindexer.
4. **Réindexer** :
   ```
   python scripts/ingest_folder.py ./docs --space <idEspace>
   ```
5. **Dépendance** : `httpx` fait maintenant partie des dépendances principales (`pip install -e .`).
6. **Stockage des fichiers** : `STORAGE_DIR` doit être le **même dossier** pour l'API et le worker (volume `files` dans docker-compose). Sauvegardez-le avec la base.
7. **Un seul processus API** (`uvicorn` sans `--workers`) : les réponses en cours de rédaction sont partagées en mémoire. Au-delà, il faudrait Redis.

## 5. Pour le front

- Envoyer au RAG **le même jeton d'accès** que celui utilisé pour le backend.
- Pour un dépôt, envoyer `space_id` = `idEspace` choisi parmi les espaces où l'utilisateur est admin.
- `space_ids` dans `/search` et `/ask` est facultatif : il ne peut que **restreindre** la recherche.
- Le jeton d'accès SJDOC expire (15 min par défaut) : sur un 401, rafraîchir le jeton auprès du backend, puis réessayer.

## 6. Limites assumées

- **Délai** : un droit retiré dans SJDOC reste valable côté RAG pendant au plus `RIGHTS_CACHE_SECONDS`. Avec `0`, le RAG fait un appel au backend à chaque requête.
- **Espace supprimé** : ses documents restent dans la base du RAG, mais personne ne les lit (l'espace n'apparaît plus dans aucune liste). Il n'y a pas encore de nettoyage automatique.
- **Fichier téléchargé** : une fois sur le téléphone, il échappe au RAG. Il reste après la déconnexion ou le retrait d'un droit. C'est acceptable parce que la plateforme ne contient pas de documents sensibles (pas d'épreuves).
- **Synchronisation** : le curseur repose sur une séquence PostgreSQL. Deux modifications simultanées du même utilisateur peuvent, très rarement, être validées dans le désordre. Une resynchronisation complète (`since=0`) rattrape tout.
- **Scripts en ligne de commande** : `ingest_folder.py` n'interroge pas SJDOC ; il agit avec les droits de l'opérateur du serveur.
- **`make_dev_token.py`** : il signe des jetons que le backend accepte aussi. Il refuse de tourner si `APP_ENV=production`. Ne l'utilisez **jamais** avec le secret de production.
