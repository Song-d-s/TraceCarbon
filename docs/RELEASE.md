# Release Guide

This is the maintainer checklist for a TraceCarbon release. It covers the Python
distribution (`tracecarbon-otel`), the bundled web UI, the GitHub release, the GHCR
container image and the optional PyPI trusted-publishing path.

## Version and names

The distribution name and the import/CLI name are intentionally different:

| Thing | Value |
|---|---|
| Python distribution (PyPI / wheel / sdist) | `tracecarbon-otel` |
| Import package and CLI | `tracecarbon` |
| GitHub repository | `gaurav09x/TraceCarbon` |
| Container image | `ghcr.io/gaurav09x/tracecarbon` |

The unqualified `tracecarbon` project on PyPI belongs to an unrelated project. Do not
publish under that name.

## Before tagging

1. Bump the version in every place that reports it:
   - `pyproject.toml` (`project.version`)
   - `packages/tracecarbon/src/tracecarbon/__init__.py` (`__version__` and
     `ENGINE_VERSION`)
   - `apps/web/package.json` (`version`)
   - `apps/web/src/App.tsx` (the fallback version shown before `/api/v1/health` responds)
   - `README.md` (status line and release-wheel URL, if the tag changed)
   - `docs/index.html` (download link)
2. Move the `[Unreleased]` changelog section to `[VERSION] - YYYY-MM-DD` in
   `CHANGELOG.md`, leaving a fresh `[Unreleased]` section for the next change.
3. Update `docs/PROJECT_STATUS.md` with the commands actually run, test counts and
   coverage.
4. Run the local gates from `CONTRIBUTING.md`: Python tests with coverage, Ruff check and
   format check, mypy, `pip-audit`, web lint, Vitest, web build, `npm audit`, and browser
   e2e if the UI changed.
5. Commit and push to `main`, wait for all CI jobs to be green, then record the CI run in
   `docs/PROJECT_STATUS.md` and push that documentation follow-up. Do not tag a red commit.

## Tag and publish

```powershell
git tag -a v0.2.0 -m "TraceCarbon 0.2.0"
git push origin v0.2.0
```

The `Release` workflow (`.github/workflows/release.yml`) runs on `v*.*.*` tags:

* `build-python` builds `apps/web`, packages the web bundle as
  `tracecarbon-web-<tag>.tar.gz`, copies the UI into
  `packages/tracecarbon/src/tracecarbon/webui`, builds the wheel and sdist with
  `python -m build`, and verifies the wheel contains `tracecarbon/webui/index.html`.
* `container` builds and pushes `ghcr.io/gaurav09x/tracecarbon:<version>`,
  `:sha-<short>` and `:latest`.
* `github-release` publishes the release with the wheel, sdist and web bundle attached
  and the changelog as the release body.
* `publish-pypi` uploads the same wheel and sdist through PyPI trusted publishing when
  the repository variable `PYPI_PUBLISH_ENABLED` is `true`; otherwise it is skipped.

After the workflow finishes, verify:

```powershell
$tag = "v0.2.0"
$version = "0.2.0"
docker pull "ghcr.io/gaurav09x/tracecarbon:$version"
docker run --rm -p 18420:8420 -v tracecarbon-release-check:/data `
  ghcr.io/gaurav09x/tracecarbon:$version tracecarbon demo seed --db /data/tracecarbon.db --reset
docker run --rm -d --name tracecarbon-release-check -p 18420:8420 `
  -v tracecarbon-release-check:/data ghcr.io/gaurav09x/tracecarbon:$version
# open http://127.0.0.1:18420/ and http://127.0.0.1:18420/api/v1/health
docker rm -f tracecarbon-release-check
```

Check the release page at
<https://github.com/gaurav09x/TraceCarbon/releases> and the package at
<https://github.com/gaurav09x/TraceCarbon/pkgs/container/tracecarbon>. If the GHCR package
is private, open its package settings and change visibility to public; anonymous
`docker pull` must work for the README command to be true.

## One-time PyPI trusted-publisher setup

PyPI publishing uses OpenID Connect, so there is no API token stored in this repository.
It needs a one-time setup in the PyPI account that owns the project:

1. Sign in at <https://pypi.org> and create the project name `tracecarbon-otel` as a
   pending trusted publisher (Account settings -> Publishing -> Add a pending publisher).
2. Use these values:
   - PyPI project name: `tracecarbon-otel`
   - Owner: `gaurav09x`
   - Repository name: `TraceCarbon`
   - Workflow name: `release.yml`
   - Environment name: `pypi`
3. In the GitHub repository, create an environment named `pypi` (Settings ->
   Environments). Optionally add required reviewers there.
4. Set the repository variable that enables the release job:

   ```powershell
   gh variable set PYPI_PUBLISH_ENABLED --body "true" --repo gaurav09x/TraceCarbon
   ```

5. Cut the next tag. The `publish-pypi` job will upload `tracecarbon_otel-<version>-py3-none-any.whl`
   and `tracecarbon_otel-<version>.tar.gz`, and the project page will appear at
   <https://pypi.org/project/tracecarbon-otel/>.

If PyPI is enabled after a tag was already published, either publish a new patch tag
(`v0.2.1`) or upload the release assets manually with `twine` using a scoped PyPI API token.
Never commit that token to the repository.

After the first PyPI publication, the install command can become:

```powershell
python -m pip install "tracecarbon-otel[api,demo]"
```

Update `README.md`, `docs/index.html` and `docs/PROJECT_STATUS.md` once PyPI is live.

## Documentation site

The landing page is `docs/index.html`, served by GitHub Pages from the `docs/` folder on
`main` (with `docs/.nojekyll` so the page is served as-is). After changing it, verify
<https://gaurav09x.github.io/TraceCarbon/> and the screenshot paths under
`/TraceCarbon/screenshots/`. The repository homepage should point at that URL.
