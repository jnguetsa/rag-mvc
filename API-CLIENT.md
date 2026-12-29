# API du RAG pour le web (Angular) et le mobile (React Native)

Base : `http://<hote>:8000/api/v1`. Authentification : **le jeton d'accès SJDOC**, celui reçu à la connexion au backend, envoyé dans `Authorization: Bearer <jwt>`. Sur un 401, rafraîchissez le jeton auprès du backend, puis réessayez.

Identifiants d'espace : `idEspace` du backend. **`0` = corpus commun** (documents publics).

## 1. Sans compte (visiteur)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/public/documents?limit=50&offset=0` | Documents publics |
| GET | `/public/documents/{id}/file` | Le fichier, affiché dans le visualiseur (`inline`) |
| GET | `/public/documents/{id}/file?download=true` | Le fichier à enregistrer sur le téléphone (`attachment`) |

Limite : `PUBLIC_DOWNLOADS_PER_HOUR` téléchargements par heure et par adresse IP (100 par défaut). Au-delà, la réponse est **429** avec l'en-tête `Retry-After`. Les requêtes de reprise (`Range: bytes=N-` avec N > 0) ne sont pas comptées.

## 2. Documents (connecté)

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/documents` | Documents de ses espaces **et** du corpus commun |
| GET | `/documents/{id}/file[?download=true]` | Fichier d'origine |
| POST | `/documents` (multipart `file`, `space_id`, `replace`) | Dépôt : 202, puis suivi avec `GET /jobs/{id}` |
| DELETE | `/documents/{id}` | Suppression (droit de dépôt sur l'espace) |

Chaque document contient `space_id`, `public` (vrai si `space_id = 0`) et `file_url`. Affichez l'espace d'origine de chaque document.

**Reprise d'un téléchargement coupé** : renvoyez la requête avec l'en-tête `Range: bytes=<octets déjà reçus>-`. La réponse est 206 avec la suite du fichier.

## 3. Chat : conversations

Les identifiants sont **générés par l'application** (UUID v4) :
- `conversation_id` : à la création d'une nouvelle conversation, même hors ligne ;
- `id` de la question : au moment où l'utilisateur appuie sur Envoyer, **avant** l'envoi réseau.

### Poser une question

```
POST /conversations/{conversation_id}/messages
Accept: text/event-stream
{ "id": "<uuid de la question>", "question": "Combien d'absences en L4 ?",
  "space_ids": null, "document_id": null, "language": "fr" }
```

- La conversation est créée au premier message ; son titre est la première question.
- `space_ids` : restreint la recherche (sélecteur « Périmètre ») ; `null` = tous ses espaces + le commun.
- `document_id` : « Poser une question sur ce document ».
- `language` : `fr` ou `en`.

**Événements SSE** :

| Événement | `data` | Quand |
|---|---|---|
| `start` | `{conversation_id, question_id, reply}` | Tout de suite. `reply.id` = id de la réponse. |
| `token` (`id: n`) | `{text}` | À chaque morceau : ajouter `text` à la bulle. |
| `done` | `{reply}` | Fin. **Remplacer** la bulle par `reply.content` : si `reply.refused` est vrai, le texte devient « Je ne trouve pas cette information dans les documents. ». |
| `error` | `{error, detail, reply}` | Échec (LLM indisponible…). Renvoyer la même question relance la rédaction. |

Des lignes `: ping` arrivent toutes les 15 s : ignorez-les.

**Navigateur (Angular)** : `EventSource` ne permet pas d'envoyer `Authorization`. Utilisez `@microsoft/fetch-event-source` enveloppé dans un `Observable`. Ne mettez jamais le jeton dans l'URL.

**React Native** : utilisez une bibliothèque SSE qui accepte des en-têtes et le POST, par exemple `react-native-sse`.

Sans `Accept: text/event-stream`, la réponse est un JSON `MessageView`, renvoyé quand la rédaction est finie.

### Coupure réseau pendant la réponse

La rédaction **continue sur le serveur** et y est enregistrée. Au retour du réseau, renvoyez **la même requête**, avec le même `id` de question, plus l'en-tête `Last-Event-ID: <dernier n reçu>` :
- si la rédaction est encore en cours, le flux reprend après ce morceau, sans doublon ;
- si elle est finie, vous recevez directement `done`.

Une question renvoyée plusieurs fois n'est traitée **qu'une fois**.

### File d'attente hors ligne (mobile)

1. Envoyer : enregistrer la question dans SQLite avec son `id` et l'état `en_attente`, puis l'afficher avec « En file d'attente ».
2. Au retour du réseau : envoyer les questions dans l'ordre, chacune avec **son** `id`. Si l'envoi échoue, elle reste en file ; la renvoyer est sans risque.
3. À la déconnexion : prévenir si des questions sont encore en attente, car elles seront perdues.

### Arrêter, gérer

| Méthode | Route | Rôle |
|---|---|---|
| POST | `/messages/{id de la question}/stop` | « Arrêter » : la réponse garde le texte déjà écrit (`status: stopped`, sans citations) |
| GET | `/conversations?saved=true&limit=50` | Historique (★ sauvegardées avec `saved=true`) |
| GET | `/conversations/{id}/messages` | Messages d'une conversation |
| PATCH | `/conversations/{id}` `{title?, saved?, reset_context?}` | Renommer, ★, « Réinitialiser le contexte » |
| DELETE | `/conversations/{id}` | Supprimer (propagé aux autres appareils) |

Mémoire : l'assistant tient compte des **3 derniers échanges** (`MEMORY_EXCHANGES`). Les refus ne comptent pas. « Réinitialiser le contexte » efface la mémoire, mais pas les messages.

## 4. Synchronisation (historique sur plusieurs appareils)

```
GET /sync?since=<curseur>&limit=500
→ { conversations: [...], messages: [...], cursor: 1234, has_more: false }
```

1. Première fois : `since=0`.
2. Enregistrer (upsert par `id`) les conversations et messages reçus. Une conversation avec `deleted: true` doit être **effacée** de l'appareil.
3. Garder `cursor` pour la prochaine fois. Si `has_more` est vrai, rappeler tout de suite avec le nouveau curseur.
4. Quand synchroniser : au démarrage, au retour du réseau, après chaque réponse reçue.

Statuts d'une réponse : `complete`, `generating` (en cours), `stopped` (arrêtée), `failed` (renvoyer la question).

## 5. Citations et visualiseur

Chaque citation contient :
- `label` : le texte du bouton, par exemple « Règlement.pdf, p. 9 » ;
- `document_id` ;
- `page` : PDF seulement ;
- `section` : Word, Markdown ;
- `space_id`.

Pour ouvrir la source, chargez `GET /documents/{document_id}/file`, ou la route `/public/...` si `space_id = 0`, et ouvrez le PDF à `page`. Le passage n'est pas surligné en v1.

## 6. Codes d'erreur

| Code | Sens | Que faire |
|---|---|---|
| 401 | Jeton absent, expiré ou compte désactivé | Rafraîchir le jeton, sinon reconnexion |
| 403 | Droit insuffisant (dépôt) | Message à l'utilisateur |
| 404 | Introuvable **ou** non autorisé (on ne révèle pas l'existence) | Message à l'utilisateur |
| 409 | Même nom de fichier, contenu différent | Proposer de remplacer (`replace=true`) |
| 413 / 415 / 422 | Fichier trop gros, format non pris en charge, vide | Message à l'utilisateur |
| 429 | Trop de téléchargements sans compte | Attendre `Retry-After` secondes |
| 503 | Backend SJDOC ou LLM indisponible | Réessayer plus tard |
