# dokuders

🇹🇷 [Türkçe](README.tr.md)

[![CI](https://github.com/cemalcici/dokuders/actions/workflows/ci.yml/badge.svg)](https://github.com/cemalcici/dokuders/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

dokuders turns official technical documentation into a personal course. You say what you want to learn; it reads the documentation (dbt, Apache Spark, PySpark, Apache Airflow, GitHub Actions, Apache Kafka, LangChain, LangGraph, Deep Agents, FastAPI, FastMCP, Jinja), shows what the docs cover and what they do not, proposes a curriculum for your approval and writes source-linked lessons with quizzes, code prediction blocks and exercises. It learns how you learn and adapts the next lesson.

It is a self-hosted, single-user application: you run it on your own machine or server, protect it with an owner password and pay for model calls with your own [OpenRouter](https://openrouter.ai) key.

> The user interface and the generated courses are currently in Turkish. The source documentation stays in English.

Documentation: **<https://dokuders.cemalcici.com>**

## How it works

1. **Grilling.** The course agent asks at most 5 short questions, each with a suggested answer, to learn your goal, level and scope.
2. **Scope report.** It lists what the documentation covers and what it does not, with pages and headings as evidence.
3. **Curriculum.** At most 5 modules × 4 lessons. Every topic in the scope report goes either into a lesson or into "next steps"; nothing is dropped silently.
4. **Your approval.** Approve it or ask for changes (up to three proposals per design run).
5. **Lessons.** Explanation, quiz, "predict the output" code block and an exercise, each tied to a documentation passage.
6. **Evaluator.** Exercise answers are graded against a rubric, code predictions against the expected result.
7. **Lesson chat.** Ask about the lesson; while the exercise is open, the chat only gives hints.
8. **Learner profile.** An event log, a reflector that writes evidence-backed observations, a "How I know you" panel where you can correct them, and adaptation of the next lesson.
9. **Learning path.** Goals that span several tools become a path of single-source courses; stages you have already completed are skipped.

Courses you publish appear in the read-only **showcase**: anyone can read them, quizzes appear as solved examples, and nothing is recorded.

## Quick start (5 minutes)

Requirements: Docker with Compose v2.24 or newer and an OpenRouter API key.

```sh
git clone https://github.com/cemalcici/dokuders.git
cd dokuders
cp .env.example .env
```

Generate an owner password with `openssl rand -hex 32` and fill in two lines of `.env`:

```sh
OWNER_KEY=<output of openssl rand -hex 32>
OPENROUTER_API_KEY=<your OpenRouter key>
```

`OWNER_KEY` must be at least 32 characters long and contain at least 12 distinct characters; otherwise the app does not start.

```sh
docker compose up -d --build
```

Open <http://localhost:3000/giris>, sign in with your `OWNER_KEY` and create your first course. All ports are bound to `127.0.0.1`. Phoenix tracing runs locally at <http://localhost:6006>.

Servers, HTTPS and every setting are covered in the [documentation](https://dokuders.cemalcici.com).

## Architecture

Four Compose services: `web` (Reflex UI and FastAPI in one process), `mcp` (documentation discovery and page fetching over MCP), `postgres` (PostgreSQL with pgvector) and the optional `phoenix` (tracing). Agents are built with deepagents, LangGraph and LangChain; models are called through OpenRouter. The guiding rule is **"the LLM proposes, the code decides"**.

See [ARCHITECTURE.md](ARCHITECTURE.md).

## Contributing

Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers the development setup, tests and commit conventions.

## License

[MIT](LICENSE). Fonts and documentation excerpts keep their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
