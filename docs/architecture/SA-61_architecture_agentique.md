# SA-61 — Architecture agentique SmartCampus AI

> **Statut** : validé — 5 précisions intégrées (§2, §3.1, §3.4, §3.6, §5, §7, §8).
> **Portée** : choix et documentation de l'architecture agentique (SA-61).
> SA-60 (orchestration) et SA-62 (sélection et appel des outils) s'appuient sur ce document.
> **Architecture cible** : Single Agent + Tool Calling + Tool Registry + Conversation Memory + RAG.

---

## 1. Contexte

SmartCampus AI est une plateforme d'orientation universitaire (IIT et ISB, Sfax). Les
briques existantes couvrent déjà l'essentiel d'un RAG de qualité :

| Brique | Fichier | Ce qu'elle apporte |
|---|---|---|
| Recherche vectorielle | `backend/app/services/retrieval.py` | `search_chunks` (filtres de publication, institution, programme ; reranking hybride) |
| Réponse RAG | `backend/app/services/rag_answer.py` | recherche → budget de contexte → prompt → réponse, avec sources |
| Appel LLM | `backend/app/services/llm.py` | `LLMClient.chat` (Ollama), `generer`, `lire_json`, repli |
| Prompts | `backend/app/services/llm_prompt.py` | `SYSTEM_PROMPT`, `RAG_SYSTEM_PROMPT`, `OUTPUT_SCHEMA`, `INTENTIONS` |
| Mémoire conversationnelle | `backend/app/services/visitor_memory.py` | messages + fiche visiteur (Redis, TTL = session) |
| Sessions visiteurs | `backend/app/services/visitor_session.py` | jetons hachés, rate-limit, plafond de messages |
| Catalogue | `backend/app/services/catalogue.py` | offres publiées et valides, matières, frais |
| Modèles métier | `backend/app/models/candidatures.py`, `documents.py` | `AgentRun`, `Recommendation`, `Preregistration`, `InterviewerSlot`, `Appointment`, `Notification` |

Ce qui manque : **aucun orchestrateur, aucun registre d'outils, aucun outil**. Le flux actuel est
**linéaire** (`llm_conversation.repondre`, `rag_answer.repondre`) : le LLM détecte une intention
(`ORIENTATION`, `PREINSCRIPTION`…) mais **rien ne la consomme**.

## 2. Décision (résumé)

| Sujet | Décision | Justification (détaillée en ADR) |
|---|---|---|
| Orchestrateur | **Machine à états maison**, derrière une interface `advance(state)` | Zéro nouvelle dépendance, testable sans Ollama, cohérent avec l'existant — ADR-001 |
| Nombre d'agents | **Mono-agent** | Un seul domaine, pas de bénéfice à un multi-agent prématuré — ADR-003 |
| Sélection d'outil | **Décision JSON structurée** via `format=OUTPUT_SCHEMA` | Cohérent avec `lire_json` et les faux clients LLM des tests — ADR-002 |
| Registre | **Tool Registry** central, source de vérité des outils appelables | Liste blanche, description injectée dans le prompt |
| Mémoire | **Réutilisation** de `visitor_memory` (Redis) | Aucune duplication |
| RAG | **Enveloppé en outil** `search_official_documents` | `search_chunks` n'est jamais contourné |
| Périmètre SA-62 | **Outils en lecture seule** (RAG, catalogue) ; `request_human_help` reporté à un incrément suivant | Registre prêt pour l'écriture (champs `kind`/`requires_consent`) mais aucun outil d'écriture dans cet incrément |

## 3. Architecture retenue

```mermaid
flowchart TD
    C[Candidat / visiteur] -->|HTTP + X-Visitor-Token| API["POST /api/v1/agent/answer"]
    API --> RUN[run: construit le contexte]
    RUN --> MEM[(visitor_memory · Redis<br/>messages + fiche)]
    RUN --> LOOP{"advance(state)<br/>boucle bornée"}
    LOOP -->|prompt: question + historique + fiche + specs d'outils| LLM[LLMClient.chat · Ollama]
    LLM -->|JSON: intention, reponse, action| DEC{action = outil<br/>valide ?}
    DEC -->|non ("none")| FIN[Réponse finale + sources]
    DEC -->|oui| REG[[Tool Registry<br/>liste blanche]]
    REG -->|spec trouvée| EXEC[Exécution sécurisée de l'outil]
    EXEC --> TG{kind}
    TG -->|read| T1[search_official_documents → search_chunks]
    TG -->|read| T2[rechercher_formations / details_formation / matieres / frais → catalogue]
    TG -->|write| T3[request_human_help → Notification]
    T1 --> RES[Résultats d'outil]
    T2 --> RES
    T3 --> RES
    RES -->|données non fiables, non stockées en Redis| LOOP
    FIN --> RUNE[(AgentRun · PostgreSQL<br/>nom, arguments, nb résultats, latence)]
    FIN --> MEM
```

### 3.1 Orchestrateur (cœur de SA-60)

Rôle : **piloter le raisonnement sans contenir de logique métier**.

- Charger le contexte : `visitor_memory.get_memory` → `historique` (N derniers messages) et `fiche`.
- Construire le prompt : `SYSTEM_PROMPT` + fiche + `AGENT_SYSTEM_PROMPT` (qui inclut la
  **description des outils du registre**) + historique + question.
- Appeler le LLM (`llm.generer`) → sortie JSON `{intention, langue, profil, reponse, action}`.
- **Le champ `action` est obligatoire** (présent dans `required` du schéma). La valeur sentinelle
  `{"tool": "none"}` — ou, par tolérance, l'absence de clé — vaut « réponse finale » : la boucle
  s'arrête et `reponse` est renvoyée telle quelle, avec les `sources` accumulées.
- Si `action` désigne un outil valide : exécuter l'outil, réinjecter le résultat et boucler (borné).
- **Bornes de temps** : `AGENT_TOOL_TIMEOUT_SECONDS` (délai maximal d'**un** outil) **et**
  `AGENT_TOTAL_TIMEOUT_SECONDS` (budget total de **la requête entière**, LLM + outils). Dépassement
  ⇒ arrêt propre de la boucle et repli (voir §7).
- Finaliser : mettre à jour la fiche, écrire la trace `AgentRun`, enregistrer la **réponse finale**
  en mémoire (§3.4).

Interface unique : `advance(state) -> state`. Le pilote (`run`) applique la boucle et garantit la
borne ; `advance` reste une fonction pure-ish testable unitairement.

### 3.2 Tool Registry (cœur de SA-62)

Registre central en mémoire, remplit au démarrage du module `app/agents/tools/`. Source de vérité :
**un nom d'outil non enregistré n'est jamais exécutable**.

```python
@dataclass(frozen=True)
class ToolSpec:
    name: str                        # identifiant appelé par le LLM
    description: str                 # injectée dans le prompt
    parameters: dict                 # JSON Schema, validé ensuite par Pydantic
    handler: Callable[[ToolContext, dict], ToolResult]
    kind: Literal["read", "write"]   # "write" = nécessite un garde-fou
    requires_consent: bool = False   # réservé aux futurs outils d'écriture
```

Le registre expose `specs()` (liste des `ToolSpec` lisibles par le LLM), `get(name)` et
`describe_json()` (schémas sérialisés pour le prompt). Les outils sont de **fines enveloppes** :
toute logique reste dans `app/services/`.

### 3.3 Outils (SA-62 — lecture seule)

| Outil | Type | Enveloppe |
|---|---|---|
| `search_official_documents(query, k?, institution_code?, program_id?, doc_types?)` | read | `retrieval.search_chunks` + `llm.limiter_contexte` |
| `rechercher_formations(q?, niveau?, institution?, competence?, bac_section?, frais_max?)` | read | `catalogue.list_catalogue` |
| `details_formation(program_id)` | read | `catalogue.get_catalogue_program` |
| `matieres_formation(program_id, semestre?, q?)` | read | `catalogue.list_public_subjects` |
| `frais_formation(program_id, annee?)` | read | `catalogue.get_valid_offer` |
| `recommander_formations()` | read | `candidate_profile` (informations manquantes) + `orientation` (comparaison aux prérequis) — *ajouté par SA-66* |
| `request_human_help(motif, nom?, email?)` | write (gardée) | marque `needs_human` ; crée une `Notification` **seulement si un `Candidate` existe** (voir §3.6) — *incrément suivant, hors de cette branche* |

> `search_chunks` **n'est jamais contourné** : l'outil l'appelle avec les filtres du `ToolContext`.

### 3.4 Mémoire

Réutilisation intégrale de `visitor_memory` (SA-26) :
- Lecture via `get_memory` (messages récents + fiche).
- La `fiche` du LLM (`profil`) est fusionnée via `update_facts`.
- **Seule la réponse finale est écrite dans l'historique Redis** : les tours intermédiaires de la
  boucle (chaque `action` décidée par le LLM) et les résultats d'outils ne sont **jamais** persistés.
  Le message du visiteur (role=user) est enregistré par le flux existant ; l'agent n'ajoute ensuite
  que la **réponse finale** (role=assistant).
- **Les résultats d'outils ne sont pas stockés en Redis** : ils vivent uniquement le temps de la
  boucle, puis sont présentés au LLM **comme données non fiables** (jamais comme instructions).

### 3.5 Intégration RAG

L'outil `search_official_documents` renvoie des `RetrievedChunk` ; les métadonnées deviennent des
`SourceOut` (schémas existants). La règle « répondre uniquement depuis les sources » reste portée
par `RAG_SYSTEM_PROMPT`. `limiter_contexte` (budget SA-54) s'applique à l'identique.

### 3.6 Escalade humaine (`request_human_help`) et visiteur anonyme

Ce que le modèle de données permet, **sans le modifier** (table `notifications`, SA-13) :

| Champ | Contrainte | Conséquence pour l'escalade |
|---|---|---|
| `candidate_id` | `NOT NULL`, FK `candidates.id` — **destinataire implicite** | Un **visiteur anonyme (aucun `Candidate`) ne peut pas créer de `Notification`** |
| `type` | ENUM `{confirmation, reminder, followup}` | Pas de type « escalade » : le plus proche est `followup` |
| `scheduled_at` | `NOT NULL` | Doit être fourni (`now()` pour un traitement immédiat) |
| `subject` / `body` | nullables | L'agent y place un sujet court et le motif |
| `sent_at` | nullable | `NULL` = non envoyée ⇒ la notification attend un traitement humain |

Signature visée : `request_human_help(motif, nom?, email?)` → `{statut}` et positionne
`AgentState.needs_human = True`. Comportement selon le profil (**solution minimale**) :

1. **Candidat authentifié** (un `Candidate` existe pour `viewer`) : l'outil **crée une `Notification`**
   (`type=followup`, `subject` court, `body=motif`, `scheduled_at=now()`, `sent_at=NULL`) puis renvoie
   un accusé de réception.
2. **Visiteur anonyme** (cas courant du chat, aucun `Candidate`) : l'outil **n'écrit rien en base**.
   Il positionne `needs_human=True`, **journalise le motif dans `AgentRun.tool_calls`** (nom,
   arguments, `ok` — jamais de contenu de document) et renvoie un message orientant vers le **canal
   humain** (contact admissions). Aucune `Notification` n'est créée.

> Pourquoi ne pas créer de `Candidate` « à la volée » ? Cela relèverait d'une écriture soumise à
> consentement (`requires_consent`) et sortirait du périmètre. La solution ci-dessus (tracer + orienter)
> couvre le besoin sans toucher au schéma.
> Évolution possible, **hors périmètre** : rendre `notification.candidate_id` nullable ou ajouter un
> type d'escalade — c'est une migration de schéma, à décider séparément.

## 4. Contrats (interfaces cibles)

```python
@dataclass
class ToolContext:
    """Contexte d'exécution fourni par l'application — JAMAIS par le LLM."""
    db: Session
    provider: EmbeddingProvider
    today: date
    viewer: User | None = None            # identité, rôle et droits : côté serveur uniquement
    include_unpublished: bool = False     # toujours False pour l'agent
    visitor_token: str | None = None

@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]

@dataclass
class ToolResult:
    tool: str
    ok: bool
    data: Any = None                      # résultat structuré (données non fiables côté LLM)
    sources: list[SourceOut] = field(default_factory=list)
    error: str | None = None
    latency_ms: int = 0

@dataclass
class AgentState:
    question: str
    historique: list[dict[str, str]]
    fiche: dict[str, Any]
    intention: str | None = None
    action: ToolCall | None = None
    tool_results: list[ToolResult] = field(default_factory=list)
    reponse: str = ""
    sources: list[SourceOut] = field(default_factory=list)
    needs_human: bool = False
    rounds: int = 0
    repli: bool = False
    error: str | None = None
```

Extension du schéma de sortie du LLM (champ `action` **obligatoire**, ajouté à `required`) :

```json
{
  "langue": "fr",
  "intention": "INFO_FORMATION",
  "profil": {},
  "reponse": "",
  "action": { "tool": "search_official_documents", "arguments": { "query": "frais génie logiciel" } }
}
```

**Aucun outil ⇒ `action = {"tool": "none"}`.** Pourquoi un champ *obligatoire* plutôt qu'optionnel :
le décodage contraint par grammaire d'Ollama n'impose que les champs listés dans `required`. Avec un
`action` optionnel, le modèle `gemma4:e2b-it-qat` **omettait la clé** (ou la plaçait **dans**
`reponse`), si bien qu'aucun outil n'était jamais appelé en conditions réelles. Rendre `action`
obligatoire et imposer la sentinelle `{"tool": "none"}` (plutôt qu'un `null` explicite, peu fiable
en JSON Schema) force le modèle à trancher à chaque tour. `advance` traite `none` — comme l'absence
de clé — comme « réponse finale ».

## 5. Flux d'exécution

1. `POST /api/v1/agent/answer` (en-tête `X-Visitor-Token`) → `run(db, provider, redis, token, question, client, ctx)`.
2. `run` lit la mémoire, construit l'`AgentState` et le `ToolContext`.
3. Boucle : `advance(state)` appelle le LLM puis, si `action` valide, exécute l'outil et réinjecte.
4. Sortie de boucle : réponse finale (ou repli / escalade), sources, trace `AgentRun`.
5. Mise à jour de la fiche (`update_facts`) et enregistrement de la **réponse finale** en mémoire.

Boucle bornée par `AGENT_MAX_TOOL_ROUNDS` (défaut 3) et par un **budget de temps total**
`AGENT_TOTAL_TIMEOUT_SECONDS` (LLM + outils) — jamais d'appel infini.

**Rate limit visiteur** : une requête `POST /api/v1/agent/answer` compte pour **une seule** requête
dans le rate limit de session (`VISITOR_RATE_LIMIT_PER_MINUTE`), quel que soit le nombre d'allers-retours
LLM ↔ outil internes déclenchés par la boucle. Le compteur est incrémenté **une fois**, à l'entrée.

## 6. Sécurité et séparation des responsabilités

- **Identité et droits côté serveur** : le LLM ne fournit jamais `viewer`, le rôle, l'identité, ni
  `include_unpublished`. Ceux-ci proviennent exclusivement du `ToolContext` (session/JWT).
- **Liste blanche stricte** : seul un `name` présent dans le registre est exécutable.
- **Configuration par les responsables (SA-67)** : `GET/PATCH /api/v1/agent/config` autorise ou
  désactive chaque outil prédéfini et chaque source (type de document × institution). Un outil
  désactivé est retiré du registre ; une source désactivée est exclue dans le SQL.
- **Validation d'arguments** : `parameters` (JSON Schema) puis validation Pydantic.
- **Outils d'écriture gardés** : `kind="write"` + `requires_consent` (pose la base pour SA-62 v2).
- **Aucune donnée officielle inventée** : `search_chunks` reste la seule voie d'accès aux documents ;
  les filtres de publication restent dans le SQL.
- **Données d'outil non fiables** : résultats présentés au LLM entre balises, jamais interprétés
  comme instructions ; **non stockés dans Redis**.
- **Journalisation minimale** : `AgentRun.tool_calls` = `{name, arguments, n_results, latency_ms, ok}` ;
  **jamais le contenu des documents**.
- **Tests de non-régression** : `/llm/conversation` et `/llm/answer` restent inchangés (comportement
  et signatures), couverts par des tests dédiés.

## 7. Gestion des erreurs et escalade humaine

| Situation | Comportement |
|---|---|
| LLM indisponible / timeout | `AppError` 503 / 504 (mécanisme existant de `LLMClient`) |
| Outil inconnu | **Une seule** nouvelle tentative (re-prompt), puis **repli** (`MESSAGE_REPLI`) |
| Arguments invalides | Idem : une nouvelle tentative bornée, puis repli |
| Appel d'outil **identique déjà réussi** | **Jamais réexécuté** (garde-fou anti-boucle) : le tour est clos par une réponse finale demandée au modèle (`action: {"tool": "none"}`), sans repli ni sources dupliquées |
| Erreur d'exécution d'outil | Capturée (`ToolResult.ok=False`), message sûr au candidat, proposition d'escalade |
| Dépassement du délai d'un outil | Outil interrompu (`AGENT_TOOL_TIMEOUT_SECONDS`), `ToolResult.ok=False`, on poursuit/on replie |
| Dépassement du budget total | Arrêt de la boucle (`AGENT_TOTAL_TIMEOUT_SECONDS`), réponse partielle ou repli, trace `AgentRun` en `ok=False` |
| Aucune source pertinente | Réponse « information non disponible » (comportement RAG actuel) |
| Admission, paiement, cas sensible | **Jamais** décidé par l'agent → outil `request_human_help` (§3.6) |

## 8. Périmètre et extensions

- **Inclus (SA-62, cette branche)** : le **registre d'outils** et les **outils en lecture seule** —
  `search_official_documents` (RAG) et les outils catalogue (`rechercher_formations`,
  `details_formation`, `matieres_formation`, `frais_formation`).
- **Reporté (incrément suivant, hors de cette branche)** : `request_human_help` (§3.6),
  l'orchestrateur `advance`/`run` (SA-60) et l'endpoint `POST /api/v1/agent/answer`.
- **Hors périmètre (confirmé)** :
  - `preregistration` (préinscription) — aucun outil, pas de `services/preregistration.py` ;
  - `appointment` (rendez-vous d'entretien) — aucun outil, pas de `services/appointments.py` ;
  - `orientation` (recommandations) — hors périmètre de SA-62, **réalisé par SA-66** (outil en lecture seule, aucune écriture dans `recommendations`) ;
  - multi-agent, LangGraph, tool-calling natif Ollama.
  Le registre est seulement **prêt** à accueillir des outils d'écriture (`kind="write"`,
  `requires_consent`) sans qu'aucun ne soit enregistré.

---

## ADR-001 — Orchestrateur maison plutôt que LangGraph

**Statut** : accepté.

**Contexte** : aucun `langchain`/`langgraph` n'est installé ; le backend est en Python/FastAPI pur,
avec une suite de **478 tests verts** exécutables sans Ollama (LLM simulé). Le README mentionne
LangGraph comme perspective.

**Options** :
1. Orchestrateur maison déterministe (machine à états bornée, interface `advance`).
2. LangGraph (graphe de nœuds explicite).

**Décision** : option 1.

**Justification** : (a) zéro dépendance nouvelle ; (b) tests déterministes, sans LLM ni serveur ;
(c) cohérent avec les conventions existantes (`services/`, `schemas/`, faux `LLMClient`) ;
(d) pas de couplage à une abstraction lourde pour un seul agent et une boucle courte.

**Conséquence** : la logique est isolée derrière `advance(state)` et `ToolRegistry`, ce qui rend une
migration ultérieure vers LangGraph peu coûteuse (chaque `advance` ≈ un nœud).

**Critères pour reconsidérer** : apparition de plusieurs agents ou de branches conditionnelles
nombreuses ; besoin de reprise d'exécution/interruption (human-in-the-loop persistant) ; besoin de
parallélisation d'outils ; exigence pédagogique explicite d'un graphe LangGraph.

## ADR-002 — Sélection d'outil en JSON structuré plutôt que tool-calling natif

**Statut** : accepté.

**Contexte** : `LLMClient.chat` utilise déjà `format=OUTPUT_SCHEMA` (sortie JSON contrainte) et
`lire_json`. Le modèle local `gemma4:e2b-it-qat` sert via Ollama ; le tool-calling natif dépend du
modèle et n'est pas couvert par les tests actuels (LLM simulé).

**Options** :
1. Étendre `OUTPUT_SCHEMA` avec un champ `action` (`{tool, arguments}`) **obligatoire**, la valeur
   `{"tool": "none"}` signifiant « aucun outil » (voir §4).
2. Tools natifs Ollama (`tools=[...]`, `message.tool_calls`).

**Décision** : option 1.

**Justification** : cohérence avec `lire_json`/`generer` et les faux clients de test ; robuste pour un
petit modèle ; la validation (liste blanche + schéma) reste côté serveur de toute façon.

**Conséquence** : le prompt doit décrire les outils avec précision ; en cas de sortie non conforme,
on retombe sur le repli existant.

**Critères pour reconsidérer** : adoption d'un modèle à tool-calling fiable, besoin d'appels
d'outils parallèles, ou support officiel stable d'Ollama pour le modèle retenu.

## ADR-003 — Mono-agent plutôt que multi-agent

**Statut** : accepté.

**Contexte** : un seul domaine fonctionnel (orientation), une seule mémoire de session, un seul
catalogue ; pas de sous-tâches réellement indépendantes.

**Décision** : mono-agent avec outils.

**Justification** : contrainte explicite (pas de multi-agent prématuré) ; un multi-agent ajouterait
de la coordination, de la latence et des coûts sans bénéfice démontré.

**Critères pour reconsidérer** : besoin de rôles distincts avec des politiques divergentes
(par ex. un agent « admissions » soumis à validation humaine systématique et un agent
« information » autonome), ou volume d'outils rendant la sélection instable.

---

## Annexe — Configuration prévue (SA-60)

| Clé | Défaut | Rôle |
|---|---|---|
| `AGENT_MAX_TOOL_ROUNDS` | `3` | Nombre maximal d'allers-retours outil ↔ LLM |
| `AGENT_TOOL_TIMEOUT_SECONDS` | `10` | Délai maximal d'exécution d'**un** outil |
| `AGENT_TOTAL_TIMEOUT_SECONDS` | `60` | Budget de temps **total** d'une requête agent (LLM + outils) |

## Annexe — Fichiers prévus

| Fichier | Rôle | SA |
|---|---|---|
| `app/agents/state.py` | `AgentState` (réutilise `ToolCall`/`ToolResult`) | SA-60 |
| `app/agents/prompts.py` | `AGENT_SYSTEM_PROMPT`, schéma de sortie avec `action` | SA-60 |
| `app/agents/orchestrator.py` | `advance`, `run` (boucle bornée) | SA-60 |
| `app/agents/tools/base.py` | `ToolSpec`, `ToolContext`, `ToolCall`, `ToolResult` | SA-62 (cette branche) |
| `app/agents/tools/registry.py` | `ToolRegistry` | SA-62 (cette branche) |
| `app/agents/tools/rag_tools.py` | `search_official_documents` | SA-62 (cette branche) |
| `app/agents/tools/catalogue_tools.py` | outils catalogue (lecture) | SA-62 (cette branche) |
| `app/agents/tools/__init__.py` | enregistrement des outils lecture | SA-62 (cette branche) |
| `app/agents/tools/escalation_tools.py` | `request_human_help` (§3.6) | SA-62 (incrément suivant) |
| `app/services/agent_runs.py` | Écriture des `AgentRun` | SA-60 |
| `app/schemas/agent.py` | Schémas d'entrée/sortie de l'API agent | SA-60 |
| `app/api/v1/agent.py` | `POST /api/v1/agent/answer` | SA-60 |
| `tests/agents/test_tool_registry.py`, `tests/agents/test_read_tools.py` | Tests registre + outils lecture | SA-62 (cette branche) |
| `tests/agents/…` (état, orchestrateur), `tests/api/test_agent_answer.py` | Tests orchestration / API | SA-60 |

## Annexe — Non-régression

`/llm/conversation` et `/llm/answer` **ne sont pas modifiés** (ni comportement, ni signature). Des
tests dédiés garantissent qu'aucune régression n'est introduite par l'ajout de l'agent.
