# Contributing to falcore-python

## Local setup

```bash
uv sync
```

## Checks

```bash
uv run ruff check .
uv run mypy src
uv run pytest --cov=falcore
uv build
```

## Install locally (library + `falcore` CLI)

```bash
pip install -e .
falcore --version
```

## Pull requests

- Follow the repository style enforced by Ruff and strict Mypy.
- Keep API behavior aligned with `docs/standards.md` and `docs/api/openapi.v1.json`.
- Update `CHANGELOG.md` under `## Unreleased` for user-facing changes.
