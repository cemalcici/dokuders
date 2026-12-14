# Testing and CI

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/development/testing-ci/)

## Run the tests

Start PostgreSQL and run pytest with `TEST_PG_DSN`:

```sh
docker compose up -d postgres
TEST_PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders uv run pytest
```

Run one file or one test while you work:

```sh
TEST_PG_DSN=... uv run pytest tests/test_repo.py -q
uv run pytest tests/test_get_toc.py -k sphinx
```

### Test database isolation

Database tests never write to your development database:

- `tests/conftest.py` derives a separate database by adding `_test` to the name in `TEST_PG_DSN` (`dokuders` → `dokuders_test`), creates it on the same server if needed and applies the schema there.
- Any DSN whose database name does not end in `_test` is refused before a write.
- An autouse fixture removes `PG_DSN` from the environment, so unit tests cannot pick up your development connection by accident.

Without `TEST_PG_DSN`, tests that need PostgreSQL are skipped and the others still run. The documentation site tests also need the docs dependencies: `uv run --group docs pytest`.

### What the tests cover

- Unit tests for chunking, the MCP adapters (`tests/fixtures/` holds saved `llms.txt`, `objects.inv` and HTML samples), schemas and guardrails.
- Repository and API tests against a real PostgreSQL.
- `tests/test_docstrings.py`: every module, class and function in `src/dokuders` and `tests` must have a docstring.
- `tests/security/`: every API route outside the public list requires the owner password, public routes make no outbound calls, and responses carry the security headers.
- Agent tests use fake models; no test calls OpenRouter.

## Lint

```sh
uv run ruff check
```

## Continuous integration

GitHub Actions runs `.github/workflows/ci.yml` on every pull request and every push:

- `uv lock --check` (the lock file matches `pyproject.toml`),
- `ruff` lint,
- pytest with the docs dependencies, a PostgreSQL (pgvector) service container and `TEST_PG_DSN`,
- the docstring test (part of pytest),
- a gitleaks secret scan of the Git history,
- `pip-audit` on the locked Python dependencies,
- a `trivy` scan of the Dockerfile and the image; fixable high and critical findings fail the run. Accepted findings go into `.trivyignore.yaml` with a reason.

Changes are merged into `main` only with a green CI run. Dependabot opens update pull requests for dependencies; they go through the same checks.

## Before you open a pull request

1. Tests pass locally with `TEST_PG_DSN` set.
2. `uv run ruff check` is clean.
3. New behavior has a test; a relaxed guardrail has a test and a reason.
4. If you changed a skill or a model default, you ran the relevant [eval](evals.md) or explain why not.
