# Releasing

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/development/releasing/)

Releases are automated from commit messages. Maintainers do not edit version numbers or the changelog by hand.

## Versioning

dokuders follows [Semantic Versioning](https://semver.org/): `MAJOR.MINOR.PATCH`.

| Change | Commit | Version bump |
| --- | --- | --- |
| Bug fix | `fix: ...` | patch |
| New feature | `feat: ...` | minor |
| Breaking change | `feat!: ...` or a `BREAKING CHANGE:` footer | major |
| Docs, tests, chores | `docs:`, `test:`, `chore:`, `ci:`, `refactor:` | none on its own |

Commit messages are in English and follow [Conventional Commits](https://www.conventionalcommits.org/). Development before the first public release is tagged retroactively as `v0.1.0` … `v0.17.0`. `v1.0.0` is the first version that goes through the flow below; earlier tags have no container image and no docs version.

## Release flow

1. Pull requests are merged into `main` with Conventional Commit messages.
2. [release-please](https://github.com/googleapis/release-please) keeps a release pull request open. It collects the merged commits, proposes the next version and updates `CHANGELOG.md` and the version in `pyproject.toml` and `uv.lock` (configured in `release-please-config.json`).
3. When a maintainer merges the release pull request, release-please creates the tag `vX.Y.Z` and a GitHub Release with the changelog.
4. The release and its tag trigger the publishing workflows:
    - `image.yml` runs when the release is published, builds the Docker image and pushes it to the GitHub Container Registry as `ghcr.io/cemalcici/dokuders:X.Y.Z` and `:latest`;
    - `docs.yml` runs when the tag is pushed, builds the documentation and publishes it with mike as version `X.Y.Z`, moving the `latest` alias to it.

## Versioned documentation

The site at <https://dokuders.cemalcici.com> is built with MkDocs Material and published to GitHub Pages with [mike](https://github.com/jimporter/mike). Each release adds its own version of the docs, and `latest` points to the newest release, so readers of an older installation can still read matching instructions. English and Turkish are built side by side from `docs/en/` and `docs/tr/`; every page exists in both languages under the same file name.

Preview the docs locally (configuration in `mkdocs.yml`; the build runs in strict mode, so broken links fail it):

```sh
uv run --group docs mkdocs serve
```

## Deploying a release

- **Your own server with Compose:** check out the release tag and rebuild (`git checkout vX.Y.Z && docker compose up -d --build`). Take a database backup first; see [Install on a server](../usage/install-vds.md#operations).
- **Dokploy:** deploy the release tag instead of a moving branch, so a rollback is a redeploy of the previous tag.

The GHCR image is built with the Dockerfile defaults: root path and `DOKUDERS_API_URL=http://localhost:3000`. Because Reflex bakes these into the frontend, the published image suits local use; for a public domain or a sub-path, build from the tag with your own values.

## Checklist for maintainers

1. CI is green on `main`.
2. The release pull request's changelog reads well; fix wording in the original PR titles next time rather than editing generated text.
3. Merge the release pull request.
4. Confirm the GitHub Release, the GHCR image and the new docs version exist.
