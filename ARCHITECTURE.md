# Architecture

🇹🇷 [Türkçe](ARCHITECTURE.tr.md)

dokuders is a single-user, self-hosted application. One owner runs it, signs in with `OWNER_KEY` and pays for model calls with their own OpenRouter key. Visitors can read courses only in the read-only showcase.

## Services

| Service | Image / entry point | Role | Local port |
| --- | --- | --- | ---: |
| `web` | `Dockerfile` (`web` stage), `uvicorn dokuders.web.app:app --factory` | Reflex UI and the FastAPI routes in one process, background agent jobs | 3000 |
| `mcp` | `Dockerfile` (`mcp` stage), `python -m dokuders.mcp_server.server` | MCP server (Streamable HTTP, `/mcp`) with `get_toc`, `fetch_page`, `page_outline` | 8001 |
| `postgres` | `pgvector/pgvector:pg17-bookworm` | Relational data, pgvector embeddings, LangGraph checkpoints and Store | 5432 |
| `phoenix` | `arizephoenix/phoenix` | Optional OpenTelemetry tracing and eval experiments | 6006, 4317 |

`docker-compose.yml` binds every port to `127.0.0.1`. It also has an optional nginx `proxy` service (`--profile proxy`, port 8088) for rehearsing a sub-path deployment. `docker-compose.prod.yml` publishes no host ports, runs without Phoenix (`PHOENIX_URL` empty) and attaches only `web` to the reverse proxy network. The schema is applied idempotently by the API at startup (`src/dokuders/db/schema.sql`).

```mermaid
flowchart LR
    owner([Owner browser]) -- "HTTPS, WebSocket" --> web
    visitor([Showcase visitor]) -- "read-only" --> web
    subgraph web["web (Reflex + FastAPI)"]
        ui[Reflex UI] --> api[FastAPI services]
        api --> agents[Agents]
    end
    agents -- "get_toc / fetch_page / page_outline" --> mcp[mcp server]
    mcp -- "SSRF-checked HTTP" --> docs[(Official docs:<br/>llms.txt, Sphinx, HTML)]
    agents -- "chat + embeddings" --> openrouter[(OpenRouter)]
    api --> pg[(PostgreSQL + pgvector<br/>tables, checkpoints, Store)]
    agents -. "traces (optional)" .-> phoenix[Phoenix]
```

### Documentation access (MCP)

Agents never fetch documentation directly; they call the MCP server.

- `get_toc(url, section, query, limit)` discovers a table of contents. It tries three adapters in order: `llms.txt` at the site root, a Sphinx `objects.inv` in the given directory, then the links on the given HTML page and, one level deeper, on the pages it links to. Without filters it returns only section names and counts, so a large index does not flood the agent context.
- `fetch_page(url)` returns Markdown or plain text; HTML main content is converted to Markdown with links and code blocks preserved.
- `page_outline(url)` returns only the headings of a page. It is used before approval, when no page body may be stored or embedded.

### Retrieval

After approval, the pages of the approved modules are fetched, chunked (Markdown-header aware, code blocks are never split) and embedded with `qwen/qwen3-embedding-8b` via OpenRouter into a pgvector collection. Chunks carry their heading path as a prefix. Search is vector-only. A distance threshold of 0.30 marks which hits are relevant; lesson writing and chat also accept a section whose heading matches a query word, up to 0.45; in the `/ask` endpoint a question whose closest hit is above it never reaches the LLM. These choices come from the measurements in `evals/` (see the [evals page](https://dokuders.cemalcici.com)).

## Agents

| Agent | Built with | Code | Skills (`SKILL.md`) | Job |
| --- | --- | --- | --- | --- |
| Course agent (grilling) | `create_deep_agent`, no subagents | `agents/course/agent.py` | `course/skills/grilling` | Asks ≤5 questions via `ask_learner` (`interrupt()`), reads the TOC, ends with a validated `CourseBrief` |
| Course design agent | `create_deep_agent` with two subagents | `agents/course/design.py` | — | Orchestrates the subagents and pauses on `propose_curriculum` for human approval |
| ↳ Source explorer (`kaynak-kesifcisi`) | deepagents `SubAgent` | `agents/course/design.py` | `course/subagent_skills/kapsam-raporu` | Writes the scope report from `get_toc` and `page_outline` |
| ↳ Curriculum designer (`mufredat-tasarimcisi`) | deepagents `SubAgent` | `agents/course/design.py` | `course/subagent_skills/mufredat` | Writes modules, lessons, glossary and deferred topics |
| Lesson writer | `create_deep_agent`, no subagents, read-only filesystem except its teaching note, 60-step limit | `agents/lesson/agent.py` | `lesson/skills/{anlatim,quiz,kod-blogu,alistirma,uyarlama}` | Searches approved pages and submits a lesson with `submit_lesson` |
| Evaluator | `create_agent` (structured output) | `agents/evaluator/agent.py` | `evaluator/degerlendirme` | Marks each rubric line, or two fixed criteria for a code prediction; code rejects a verdict that does not match the marks |
| Lesson chat | `create_agent` | `agents/chat/agent.py` | `chat/ders-sohbeti`, `chat/ipucu` | Answers from course pages; hint mode is injected by middleware |
| Reflector | `create_agent` (structured output) | `agents/reflector/agent.py` | `reflector/yansitma` | Adds, updates or retires evidence-backed observations |
| Path agent | `create_deep_agent`, no subagents | `agents/path/agent.py` | `path/skills/rota` | Asks ≤3 questions, proposes 2–6 single-source stages, skips completed ones |

All paths are under `src/dokuders/`. Procedures live in `SKILL.md` files, not in prompts; see the [skills page](https://dokuders.cemalcici.com). Deep agents get a read-only filesystem backend and no general-purpose subagent (the lesson writer can write one file, the teaching note in the Store), so a prompt injection cannot edit skills or bypass counters. Model choice is per course from `ALLOWED_LLMS` in `src/dokuders/config.py`; the reflector uses `REFLECTOR_LLM_MODEL`.

## Data model

PostgreSQL holds three kinds of data.

**Tables** (`src/dokuders/db/schema.sql`):

| Table | Contents |
| --- | --- |
| `sources` | Registered documentation sources: `slug`, `name`, `docs_url`, `toc_format` (`llms_txt`, `sphinx`, `html`) |
| `learners` | The single owner row |
| `courses` | Goal, level, source, LLM and embedding model, thread id, scope report, brief, deferred topics, status, `is_showcase`, optional path stage |
| `modules` | Ordered modules and the page URLs fetched after approval |
| `lessons` | Ordered lesson plans, generated blocks (JSON validated by Pydantic), adaptation note, status |
| `glossary` | Course terms and explanations |
| `progress` | Per-lesson progress |
| `quiz_attempts`, `exercise_submissions` | Quiz choices and results; exercise answers and code predictions, verdict and feedback |
| `learning_paths` | Approved learning paths and their stages |
| `learning_events` | Append-only event log (see below) |
| `langchain_pg_collection`, `langchain_pg_embedding` | pgvector collections and chunks |

**Event log.** `learning_events` is append-only: the repository has no UPDATE or DELETE for it, and events survive course deletion (`ON DELETE SET NULL`). Kinds include `course_requested`, `grilling_answer`, `quiz_attempt`, `code_prediction`, `exercise_feedback`, `chat_question`, `lesson_completed`, `learner_correction`, `background_imported` and `curriculum_decision`.

**LangGraph Store and checkpoints.** The learner model (concept mastery and observations) is derived from the event log and stored in the LangGraph `PostgresStore` under namespace `("learner", "<id>")`, key `"model"`. Teaching notes live under `("learner", "<id>", "memories")`. Grilling, design and chat threads are persisted with `PostgresSaver`, so an interrupted conversation resumes after a restart.

## Security principles

**The LLM proposes, the code decides.** Models suggest content; deterministic code validates it before anything is saved or shown.

- **Evidence checks.** `finish_grilling` rejects scope items that do not match a TOC entry returned in that run. `report_scope` accepts only pages and headings actually seen. Every lesson block must cite a chunk returned by a search in the same run; at least 80% of meaningful code lines must appear verbatim in that chunk; quiz, code and exercise concepts must be in the glossary. Reflector observations must reference real event ids.
- **Scope accounting.** `submit_curriculum` requires every topic of the scope report to be either in a module or in the deferred list with a reason, and enforces at most 5 modules × 4 lessons.
- **Hint mode on the server.** The server, not the model, decides the chat mode: `ipucu` (hint) until the exercise is submitted, then `normal`. A middleware adds the hint skill to every model call. The chat never sees the rubric.
- **Quiz answers stay on the server.** The browser receives no correct option, rubric or code explanation before the learner answers; the server checks the choice.
- **SSRF protection.** `mcp_server/fetch.py` allows only `http`/`https` on ports 80 and 443, resolves every address of a host and rejects non-global ones (private, loopback, link-local, metadata), re-checks every redirect hop, connects to the approved IP, and caps size (5 MiB), redirects (5) and time (30 s).
- **Safe markdown.** Model and learner text is rendered with raw HTML disabled and remote images not loaded (`safe_markdown` in `web/ui.py`).
- **Owner password.** Startup fails unless `OWNER_KEY` has ≥32 characters and ≥12 distinct characters. Comparison is constant-time; failed attempts are delayed by 0.5 s and limited per minute (429), while the correct key keeps working. The key lives only in server-side UI state and is dropped after 30 minutes idle.
- **Showcase.** Read-only, no model calls, no writes. Quizzes are shown as solved examples (correct option and explanations), not clickable. Per-minute budget: 600 reads.
- **Production hardening.** `DOKUDERS_SECURE_COOKIE=1` disables `/docs`, `/redoc` and `/openapi.json`. The app does not log client IPs; pages and API responses carry a Content Security Policy and other security headers. The web and MCP containers run as a non-root user without Linux capabilities.

## Known limits

Background jobs, rate limit counters and the reflection queue live in a single process (marked `shortcut:` in the code); multiple workers would need shared storage. The 4096-dimension embeddings exceed the pgvector index limit, so search is a full scan (fine for per-course corpora). Code cannot verify that an explanation sentence summarizes its source correctly.
