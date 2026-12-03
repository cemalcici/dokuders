# Contributing

🇹🇷 [Türkçe](CONTRIBUTING.tr.md)

Thanks for helping. Bug reports, documentation fixes and pull requests are welcome. For larger changes, open an issue first so we can agree on the approach.

## Development setup

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker with Compose v2.24 or newer, an OpenRouter API key for anything that calls a model.

```sh
git clone https://github.com/cemalcici/dokuders.git
cd dokuders
uv sync
cp .env.example .env   # set OWNER_KEY and OPENROUTER_API_KEY
```

Run the whole stack in Docker:

```sh
docker compose up -d --build
```

Or run the supporting services in Docker and the Reflex app from your checkout with hot reload:

```sh
docker compose up -d postgres mcp phoenix
REFLEX_ENV_FILE=.env PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders \
  MCP_URL=http://localhost:8001/mcp PHOENIX_URL=http://localhost:6006 uv run reflex run
```

In development mode the UI listens on port 3000 and the API on port 8000. More detail: [local development](https://dokuders.cemalcici.com).

## Tests

```sh
TEST_PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders uv run pytest
```

- Without `TEST_PG_DSN`, database tests are skipped and the rest still run.
- Tests never touch your development data. If the DSN names a database that does not end in `_test`, the test setup creates and uses `<name>_test` (here `dokuders_test`) on the same server and refuses any other target.
- `tests/test_docstrings.py` requires a docstring on every module, class and function in `src/dokuders` and `tests`.
- Lint with `uv run ruff check`.

CI runs the same checks on every pull request.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/) in English:

```text
feat: add Sphinx inventory caching
fix(mcp): reject redirects to private addresses
docs: explain OWNER_KEY rules
```

`feat` and `fix` appear in the changelog and drive the version number; `feat!` or a `BREAKING CHANGE:` footer marks a breaking change. Other useful types: `docs`, `test`, `refactor`, `chore`, `ci`. Older commits in the history are in Turkish and stay as they are.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Keep the change focused. Add or update tests for behavior changes.
3. Make sure tests and lint pass locally.
4. Open a pull request with a Conventional Commit style title and fill in the PR template: what changed and how you tested it.
5. A maintainer reviews it and merges it once CI is green.

`main` is protected: direct pushes and force pushes are blocked, and changes land only through pull requests with passing CI.

## Language of the code

Python docstrings and comments are currently in Turkish; an English translation is planned for v1.1.0. New code may follow the surrounding style. User-facing text in the UI and the generated courses is Turkish.

## Changing agent skills

Each agent's procedure lives in its own `SKILL.md` under `src/dokuders/agents/` (list them with `find src/dokuders/agents -name SKILL.md`). Change behavior there instead of in the Python prompts. Keep the YAML frontmatter (`name`, `description`) intact; tests check it. Rules that must never be broken belong in code, not only in a skill: the code is what enforces limits and evidence. See [skills](https://dokuders.cemalcici.com) for an example.

After changing a skill, rebuild the image (`docker compose up -d --build web`) or restart `reflex run`, then try the flow and, where possible, rerun the relevant eval.

## Security issues

Please do not open public issues for vulnerabilities. Report them privately through the repository's **Security** tab (GitHub security advisories).

## License

By contributing you agree that your contributions are licensed under the [MIT License](LICENSE).
