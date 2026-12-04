# Architecture

How a question becomes an answer, what a Rebuild puts in the index, and where everything lives. For running an instance see [`DOCKER.md`](DOCKER.md); for adding a dataset see [`ONBOARDING.md`](ONBOARDING.md).

## The parts

```
browser ── chat page (chat-with-context web component)
   │  POST /chat (streamed)            GET /matgui/ (query editor, runs queries itself)
   ▼
FastAPI app (src/sparql_llm/agent/main.py)
   ├─ accounts, saved chats, admin page        users.db (SQLite)
   ├─ LangGraph agent (agent/graph.py)  ──────►  LLM (OpenAI-compatible: GPUStack, OpenAI, Ollama…)
   │     ├─ retrieval  ─────────────────────►  Qdrant, embedded (data/vectordb), one index per dataset
   │     └─ SPARQL queries ─────────────────►  the dataset's endpoint
   ├─ MCP server per dataset (/mcp/<id>)
   └─ Rebuild (indexing/rebuild.py) ───────►  endpoint + curators' GitHub repo → new index
```

One process serves every dataset. Embeddings are computed in the process with fastembed (`intfloat/multilingual-e5-large`); the LLM is the only outside service an answer needs, besides the endpoint.

## One chat turn

`POST /chat` (`agent/main.py`) checks the user, picks the dataset the request names (`agent/request_project.py`: only datasets the user may see), picks the user's LLM key and model, and runs one of two graphs. It streams LangGraph's updates and message chunks to the chat page, which shows the answer, the steps (click to inspect) and a **Run or edit the query** link.

### Default mode: a fixed pipeline

`extract_user_question → resolve_entities → retrieve → call_model → validate_output`, with a loop back to `call_model` (`agent/graph.py`, nodes in `agent/nodes/`).

1. **extract_user_question** (`llm_extraction.py`). A first LLM call turns the question into JSON: intent (`general_information` or `access_resources`), the classes and entity names it mentions, and the steps to answer it.
2. **resolve_entities** (`retrieval_entities.py`). Each entity name is matched (rapidfuzz) against the dataset's `entity_names.json`. The candidates and their URIs go to the model as a message, so it can use the URI instead of a label filter. Birth and death years tell homonyms apart.
3. **retrieve** (`retrieval_docs.py`). The question and each step are embedded and searched in the selected dataset's index only. It returns example queries and class schemas, plus general-information docs for meta questions. The number per search is the admin's Top-K.
4. **call_model** (`call_model.py`). The answering call: system prompt (`agent/prompts.py`), the retrieved docs and the conversation. The model writes an explanation and a SPARQL query in a ```sparql block. Typographic hyphens and no-break spaces are turned into plain ones here.
5. **validate_output** (`validation.py`). The query is checked against the dataset's schema (`validate_sparql.py`): missing prefixes are added silently; unknown classes or properties send the model back to fix the query. A valid query is run on the dataset's endpoint (GET or POST, as the dataset says; time and size limits). The results, at most 50 rows, go back to the model, which then writes the final answer from them. An empty result or an endpoint error counts as a try; after `max_try_fix_sparql` tries the run stops with a message.

The query shown under the answer, and opened by **Run or edit the query**, is the one that ran, always on the selected dataset's endpoint, whatever endpoint the model wrote.

### Tools mode: the model decides (MCP)

With `use_tools` (the tools switch in the chat header, or `USE_TOOLS` for the default), the graph is `call_model ⇄ tools` (ReAct). The model calls the dataset's MCP tools (`mcp_server.py`) until it answers:

| Tool | What it does |
|---|---|
| `search_sparql_docs`, `get_examples` | retrieve example queries and docs |
| `get_classes_schema`, `list_classes_for_endpoint` | the schema of classes |
| `resolve_entity_uri` | names to URIs, like `resolve_entities` |
| `validate_sparql_query`, `execute_sparql_query` | check and run a query |
| `explain_query_results`, `get_resources_info`, `list_available_endpoints` | help with the answer |

The number of tool rounds is limited (`max_tool_iterations`). On the way out, `show_query_that_ran` makes the answer's last sparql block the query `execute_sparql_query` last ran, so the answer matches the link and the results. The same MCP server is open to outside clients at `/mcp/<dataset-id>`.

### Query editor

**Run or edit the query** opens `query_editor_url` (default `/matgui/`, set on `/admin` or with `QUERY_EDITOR_URL`) with `endpoint`, `requestMethod` and `query` in the URL. `/matgui/` is a MatGUI page the app serves (`agent/webapp/matgui/`): the browser loads MatGUI from jsDelivr and sends the query straight to the endpoint. Its endpoint buttons are the published datasets.

## What a Rebuild puts in the index

A dataset is three files uploaded on `/admin` (`project.json`, `dataset.md`, `examples.md`; see [`ONBOARDING.md`](ONBOARDING.md)). **Check** runs the preflight only; **Rebuild** (`indexing/rebuild.py`) runs in the background:

1. **Preflight** (`preflight.py`): endpoint reachable, graphs, entity config, files, examples. An error stops here.
2. **Curator examples** (`sync_examples.py`): when configured, example queries from the curators' GitHub repository are fetched and each is run on the endpoint; failing ones are rejected and listed.
3. **Schema** (`void_gen.py`): a VoID description generated from the endpoint (classes, instance counts, properties per class) into `void.ttl`.
4. **Entity names** (`entity_names.py`): every nameable entity of the configured classes into `entity_names.json`. A failure keeps the old file.
5. **Index** (`index_resources.py`): the docs are built and embedded into a new versioned Qdrant collection:
   - one doc per example query (`examples.md` and the synced curator examples);
   - one doc per class, from the VoID, with labels, definitions and SHACL shapes read from the endpoint when `ontology_from_endpoint` is on (`loaders/`);
   - general-information docs: one per `##` section of `dataset.md`, the endpoint's schema.org description, and what the service covers.
6. **Publish**: the alias `<id>__docs` is switched to the new collection. Until then the previous index keeps serving; a failed or stopped Rebuild changes nothing.

Publishing has one commit point, `<id>/publish.json`: after it the publish only rolls forward, finished by the Rebuild or at the next start (`recover_after_restart`). One Rebuild runs at a time per instance. A fingerprint of the endpoint (`drift.py`) is saved with the index, so the admin page can say when the endpoint has changed since.

A dataset is visible to plain users once an admin **publishes** it (`data/datasets.json`). Curators and admins also see datasets that are rebuilt but not published.

## Where things live

| Path (under `DATA_DIR`, default `data/`) | What |
|---|---|
| `datasets.json` | the datasets, their order and whether each is published |
| `<id>/project.json`, `dataset.md`, `examples.md` | a dataset's files (uploads are staged in `<id>/` until a Rebuild uses them) |
| `<id>/void.ttl`, `entity_names.json`, `fingerprint.json` | generated by Rebuild |
| `<id>/publish.json`, `<id>/reindex_job.json` | the publish commit point, the Rebuild status |
| `reindex.lock` | one Rebuild at a time per instance |
| `vectordb/` | Qdrant (embedded, path mode): one collection per dataset version, alias `<id>__docs` |
| `users.db` | accounts, roles, saved chats, users' encrypted LLM keys |
| `settings.runtime.json` | settings saved on `/admin` (Top-K, query editor URL) |
| `logs/` | the questions asked |

Settings come from, first found wins: environment and `.env`, `settings.runtime.json`, the install file named by `SETTINGS_FILEPATH`, the defaults in `src/sparql_llm/config.py`.

## Security in brief

- Pages and `/chat` need a login (`agent/auth.py`, roles in `agent/roles.py`); `/healthz`, `/readyz` and `/matgui/` don't.
- Every outbound connection the server makes (endpoints, LLM providers, homepages, GitHub) goes through `outbound.py`: private, loopback and link-local addresses are refused even after a redirect or a DNS change, unless listed in `OUTBOUND_ALLOW`.
- A query only ever runs on the selected dataset's endpoint (`project.allowed_endpoint`).

## The chat page

`chat-with-context/` is a Solid web component (from upstream, extended here). Its built bundle is committed in `src/sparql_llm/agent/webapp/assets/` and loaded by the Jinja template `webapp/index.html`. To rebuild it, see the README. The other pages (`login`, `register`, `admin`, `api-settings`, `change-password`, `matgui/`) are plain Jinja templates.
