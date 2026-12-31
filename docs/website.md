# Documentation website

The documentation site is built with **MkDocs + Material** from the same `docs/`
directory that ships in the repository — the markdown files are the website, there
is no second copy to keep in sync.

## Build and preview locally

MkDocs is a docs-only dependency (not in `pyproject.toml`), installed once:

```bash
uv pip install --python .venv/bin/python "mkdocs>=1.6" "mkdocs-material>=9.5"
.venv/bin/python -m mkdocs serve          # http://127.0.0.1:8000, live reload
.venv/bin/python -m mkdocs build --strict # writes site/ ; fails on any warning
```

`--strict` is on in `mkdocs.yml` too: a missing page in the nav, a broken internal
link or a bad anchor fails the build. The test
`tests/test_docs_site.py` runs a strict build into a temp directory, so the site
stays buildable.

## What is where

| Path | Purpose |
|---|---|
| `mkdocs.yml` | site config: theme, palette, extensions, nav |
| `docs/index.md` | landing page (cards, quick start, where to go next) |
| `docs/getting-started.md`, `docs/guide.md`, `docs/paseo-plugin.md` | the site's own guide pages |
| `docs/user.md`, `architecture.md`, `api.md`, `acp.md`, `deploy.md`, … | the existing reference docs, used as-is |
| `docs/changelog.md`, `docs/credits.md` | one-line include pages that pull in the repository's `CHANGELOG.md` / `CREDITS.md` (via `pymdownx.snippets`), so those stay the single source |
| `docs/assets/logo.svg`, `favicon.svg` | the bird mark (amber on dark) and the favicon |
| `docs/stylesheets/extra.css` | two small tweaks on top of Material |
| `site/` | build output — **not committed** (in `.gitignore`) |

## Publishing on GitHub Pages

A workflow is ready at `.github/workflows/docs.yml`. When the repository is public:

1. Push to `main` (touching `docs/`, `mkdocs.yml`, `README.md`, `CREDITS.md`,
   `CHANGELOG.md`, or the workflow) — or run **Actions → Docs → Run workflow**
   manually.
2. The job installs MkDocs Material, runs `mkdocs build --strict`, and uploads the
   built `site/` as the Pages artefact (`actions/upload-pages-artifact`), then
   deploys with `actions/deploy-pages`.
3. In **Settings → Pages**, set **Source** to **GitHub Actions** (one-time).
4. Set `site_url` in `mkdocs.yml` to the real URL
   (`https://<owner>.github.io/roost/`); `repo_url` and `repo_name` are already set
   for `Vality/roost`.

No `gh-pages` branch is created — the Pages artefact is uploaded directly.

## Custom domain (roost.blue)

The site is served on **https://roost.blue/** (registered at EuroDNS, renews 2029):

- `docs/CNAME` contains `roost.blue`; `mkdocs build` copies it into `site/`, so every
  deploy carries the custom domain to GitHub Pages. `site_url` in `mkdocs.yml` is
  `https://roost.blue/` so canonical links and the sitemap use the domain.
- At the DNS provider (EuroDNS) point the apex at GitHub Pages' four A records
  (`185.199.108.153`, `185.199.109.153`, `185.199.110.153`, `185.199.111.153`) and
  `www` as a CNAME to `vality.github.io`. Then in **Settings → Pages** enter
  `roost.blue` as the custom domain and tick **Enforce HTTPS** once the certificate
  is issued.
- One-time, outside the repo: the DNS records and the Pages setting are operator
  actions; the repo side is the `docs/CNAME` file plus `site_url`.

## Adding a page

1. Add `docs/my-page.md` (with a top-level `#` heading).
2. Add it to `nav:` in `mkdocs.yml` (a page missing from the nav fails `--strict`).
3. Link to it from wherever it belongs (`docs/index.md`, `docs/guide.md`, …) with a
   relative path like `my-page.md`.
4. Run `mkdocs build --strict` (or the test) to catch broken links.

## When the licence changes

No licence text is baked into the site theme: `CREDITS.md` is included into the
site's Credits page at build time, and the footer says "AGPL-3.0 licensed" in
`mkdocs.yml`. The project was relicensed to **GNU AGPL-3.0-or-later** when it was
opened publicly (2026-12-30): the root `LICENSE` is the AGPL-3.0 text,
`CREDITS.md` keeps the attribution and dependency table, the `copyright:` line in
`mkdocs.yml` and `license = { text = "AGPL-3.0-or-later" }` in `pyproject.toml`
reflect it, and the site shows the licence on the Credits page and footer. Future
licence changes touch those same four places.
