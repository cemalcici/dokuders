# Architecture

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/development/architecture/)

The summary lives in the repository: [ARCHITECTURE.md](https://github.com/cemalcici/dokuders/blob/main/ARCHITECTURE.md) (services, agents, data model, security principles and a diagram). This page adds the details you need when reading or changing the code.

## Code map

| Path (`src/dokuders/`) | Contents |
| --- | --- |
| `web/` | Reflex pages and state (`app.py` registers routes and mounts FastAPI) |
| `api/` | FastAPI routers and services: courses, lessons, paths, profile, showcase, owner access |
| `agents/` | One package per agent, each with its `SKILL.md` files |
| `mcp_server/` | MCP server, SSRF-safe fetcher, `llms.txt`, Sphinx and HTML adapters, HTML-to-Markdown |
| `rag/` | Chunking, ingestion through MCP, pgvector store, search |
| `db/` | `schema.sql` and the repository (all SQL) |
| `lessons/schemas.py` | Pydantic models for briefs, scope reports, curricula, lesson blocks, feedback |
| `memory.py` | Learner model, Store and checkpointer setup, event replay |
| `teaching_notes.py` | Teaching notes kept in the Store |
| `observability.py` | Optional Phoenix tracing |
| `evals/` | Retrieval and grilling evaluation scripts |
| `config.py` | Models, thresholds and defaults |

## One process, two front doors

`web` runs Reflex with the FastAPI app mounted inside it. The UI calls the same service functions in-process; HTTP clients use the FastAPI routes. Owner access is checked in one place (`api/learner.py`): HTTP clients send `X-Owner-Key`, the UI keeps the key in server-side state. Long work (course design, page ingestion, lesson writing, evaluation, reflection) runs in background jobs inside that process and the UI polls or receives updates over the WebSocket.

## Course lifecycle

```mermaid
stateDiagram-v2
    [*] --> grilling: POST /courses
    grilling --> designing: finish_grilling (validated brief)
    designing --> proposal: propose_curriculum (interrupt)
    proposal --> designing: reject + feedback
    proposal --> ingesting: approve
    ingesting --> ready: pages embedded, first lesson written
    ready --> [*]
```

- Grilling and design run as LangGraph graphs with a PostgreSQL checkpointer. `ask_learner` and `propose_curriculum` call `interrupt()`; the answer or decision arrives in a separate request and the graph resumes from the checkpoint.
- Approval saves the scope report and curriculum in one transaction. Ingestion fetches each page through MCP, chunks it and embeds it; pages already in the collection are shared, and a retry skips finished pages.
- The first lesson is written after ingestion. A later lesson is written once the previous one is complete, evaluated and reflected on, or when the learner asks for it. Each lesson stores its blocks as one JSON document validated by Pydantic; quiz attempts and exercise and code prediction submissions reference blocks by index.

## Learner model

1. Every meaningful action appends a row to `learning_events`.
2. `refresh_learner_model` (in `memory.py`) is the only writer of the learner model. It replays new events in order: quiz, code prediction and exercise results update concept mastery; learner corrections are applied.
3. When a lesson is complete and its exercise evaluated, the reflector reads recent events and proposes observation changes; it also runs after a curriculum is approved. Each must cite event ids; code rejects those that do not.
4. The lesson writer reads mastery, observations, and the results and adaptation notes of up to two earlier lessons, and records an `adaptation_note` for the next lesson.

Because the model is derived, it can be rebuilt from the log if the reflector or the mastery formula changes.

## Guardrails in code

| Rule | Where |
| --- | --- |
| Grilling ≤8 questions (safety cap; the real limit is in the skill), ≤2 inside a path stage | `agents/course/tools.py` `ask_learner` |
| Brief scope must match TOC entries seen in the run | `agents/course/tools.py` `finish_grilling` |
| Scope evidence must be pages and headings seen; "not in the docs" requires a heading search by the server | `agents/course/design.py` `report_scope` |
| Every scope topic in a module or deferred; ≤5 modules × 4 lessons | `agents/course/design.py` `submit_curriculum`, `lessons/schemas.py` |
| At most three proposals per design run | `agents/course/design.py` |
| Lesson blocks cite searched chunks; ≥80% of code lines verbatim; glossary concepts | `agents/lesson/tools.py` `submit_lesson` |
| Lesson writer step limit 60, read-only filesystem except its teaching note | `agents/lesson/agent.py` |
| Verdict must match the rubric marks | `agents/evaluator/agent.py` |
| Hint mode chosen by the server | `agents/chat/agent.py`, `api/lessons.py` |
| Observations need event evidence | `memory.py` |
| Path: registered sources, seen focus topics, 2–6 stages, ≤3 questions | `agents/path/tools.py` |
| SSRF, size, redirect and time limits | `mcp_server/fetch.py` |

Changes that relax any of these need a test and a clear reason in the pull request.
