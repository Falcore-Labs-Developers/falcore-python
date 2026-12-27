# Releasing `falcore` (Python / PyPI)

This package follows [Semantic Versioning](https://semver.org/). The single source of truth for the version is `src/falcore/_version.py` (referenced dynamically by `pyproject.toml`).

## One-time setup: PyPI Trusted Publishing (OIDC)

No PyPI API tokens are required. Configure Trusted Publishing once:

1. On [PyPI](https://pypi.org/manage/account/publishing/) (and optionally [TestPyPI](https://test.pypi.org/manage/account/publishing/)), add a **Pending Publisher**:
   - **PyPI Project Name**: `falcore`
   - **Owner**: `Falcore-Labs-Developers`
   - **Repository name**: `falcore-python`
   - **Workflow name**: `publish.yml`
   - **Environment name**: `pypi` (or `testpypi` on TestPyPI)
2. On GitHub (`Settings -> Environments`), create environments named `pypi` and `testpypi` (optionally add required reviewers on `pypi`).

## Release steps

1. Ensure `main` is green and up to date:
   ```bash
   git checkout main && git pull
   ```
2. Bump the version (updates `src/falcore/_version.py` and `uv.lock`):
   ```bash
   python scripts/bump_version.py 0.3.0
   ```
3. Move entries in `CHANGELOG.md` from `## Unreleased` under `## 0.3.0`.
4. Commit, tag, and push:
   ```bash
   git add src/falcore/_version.py uv.lock CHANGELOG.md
   git commit -m "chore(release): v0.3.0"
   git tag -a v0.3.0 -m "v0.3.0"
   git push origin main v0.3.0
   ```
5. GitHub Actions (`publish.yml`) will:
   - verify the git tag matches `src/falcore/_version.py`,
   - run Ruff, Mypy, pytest, `uv build`, `twine check`, and CLI smoke test,
   - publish to PyPI via Trusted Publishing,
   - create a GitHub Release with wheels, sdist, and generated release notes.

Once published, users install with:

```bash
pip install falcore
uv add falcore
```

## Dry run via TestPyPI

Run **Actions -> Publish to PyPI -> Run workflow** and select `testpypi`.
