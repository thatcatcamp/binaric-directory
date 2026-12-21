# binaric-directory

A **verified, cell-level searchable Canon and incremental-mirror-friendly
directory** for [Binaric](https://example.invalid/binaric) packages, served
from GitHub Pages for humans, DuckDB users, and AI agents.

There is **no single giant registry JSON** that contributors edit. Every package
source lives in its own small file under [`sources/`](sources/), and a
stdlib-only Python 3 crawler verifies **every** ML-DSA-87 signature and `.bnr`
bundle with the `binaric` CLI before generating [`docs/`](docs/).

- **Trust is rooted in committed public keys, never in a mirror.** The directory
  commits each author's ML-DSA-87 public key (`author.bpub.json`) and each
  mirror's catalog public key (`<repo>.catalog.bpub.json`). Mirrors are untrusted
  transports; every record is re-verified end-to-end.
- **Zero PR merge conflicts.** One file per repository under `sources/` means two
  contributors submitting different packages never touch the same file.
- **Append-only log.** `docs/v1/log/*.jsonl` is a chunked, immutable log so
  downstream mirrors can sync incrementally (only fetch new chunks).

## Repository layout

```text
binaric-directory/
├── README.md
├── LICENSE                                  # MIT
├── sources/
│   └── <author_fp>/
│       ├── author.bpub.json                 # committed author ML-DSA-87 pubkey
│       ├── <repo_slug>.json                 # source metadata (one file per repo)
│       └── <repo_slug>.catalog.bpub.json    # committed catalog pubkey for that mirror
├── scripts/
│   ├── crawl.py                             # stdlib-only crawler, verifier, site generator
│   └── install-binaric.sh                   # helper to install the binaric CLI (CI/local)
├── web/                                     # static landing page + search UI templates
│   ├── index.html
│   ├── app.js
│   └── style.css
├── docs/                                    # generated GitHub Pages output (gitignored)
│   ├── .nojekyll
│   ├── index.html / app.js / style.css
│   ├── llms.txt                             # <2 KB agent discovery guide
│   ├── topos/                               # static Topos graph browser (CI-downloaded)
│   └── v1/
│       ├── index.json                       # compact package search index
│       ├── cells.json                       # one entry per exported root/cell
│       ├── cells.tsv                        # 1-line-per-cell scan/grep table
│       ├── canon.parquet                    # typed ZSTD Parquet (via DuckDB)
│       ├── keys/<author_fp>/author.bpub.json
│       ├── keys/<author_fp>/<catalog_slug>.catalog.bpub.json
│       ├── packages/<fp[0:2]>/<author_fp>/<name>.json   # sharded metadata + history
│       ├── graphs/<author_fp>/<name>/<seq>.graph.json  # per-version compiler graph JSON
│       └── log/
│           ├── head.json                    # log cursor + per-chunk SHA-256 digests
│           └── 000000.jsonl                 # immutable 100-line chunks
├── tests/
│   ├── fixtures/                            # offline catalog mirror + keys (no network)
│   └── test_crawl.py                        # unittest suite
└── .github/workflows/directory.yml          # PR validation + scheduled/main crawl & deploy
```

`docs/` is generated, not hand-edited. It is gitignored and rebuilt by the
crawler (locally) and by CI (which deploys it to GitHub Pages).

## How verification works

For each `sources/<author_fp>/<repo_slug>.json`, the crawler:

1. Validates the committed `author.bpub.json` (its `pubkey_sha256` must equal the
   directory name `<author_fp>`) and the committed `<repo_slug>.catalog.bpub.json`.
2. Verifies the **mirror catalog snapshot signature** with
   `binaric pkg search --index <url> --trust <repo_slug>.catalog.bpub.json`.
3. Fetches the mirror's signed `catalog/head.json` and snapshot, and cross-checks
   that every record it would ingest was present in the *trusted* listing.
4. For every record, verifies the **record's ML-DSA-87 author signature** and the
   **`.bnr` bundle** with `binaric pkg import-local --trust <author.bpub.json>` and
   `binaric bundle verify --require-signed`.
5. Applies the source's optional `license_policy` and only then emits the record.
6. Exports each verified bundle's compiler graph JSON into
   `docs/v1/graphs/…`, so the portal can link every package to the bundled
   [Topos](https://github.com/lpreimesberger/topos) graph browser (served from
   `docs/topos/`).

A source that fails any step is reported and (by default) fails the run. Records
from other authors inside a shared catalog are ignored — the directory is keyed
by author.

## Cell-level Canon & DuckDB

Alongside the package index, every crawl emits cell (exported root) level
artifacts for the latest verified version of each package:

- `v1/cells.json` (`format: "binaric-directory-cells/1"`) — structured cells
  with signature, args/results, effects, `entry_caps`, install key URLs, and
  graph link.
- `v1/cells.tsv` — compact header + one line per cell, ideal for `curl | grep`
  or agent scanning.
- `v1/canon.parquet` — ZSTD-compressed Parquet with typed columns
  (`VARCHAR`, `BIGINT`, `BOOLEAN`, `VARCHAR[]`), written with DuckDB.
- `v1/keys/<author_fp>/…` — the exact committed ML-DSA-87 author and catalog
  public keys copied from `sources/`, so consumers can verify directly from the
  directory.
- `llms.txt` — discovery guide at the site root for AI agents.

Query the Canon directly over HTTPS with zero server setup:

```sql
SELECT package, cell, signature, effects
FROM read_parquet('https://thatcatcamp.github.io/binaric-directory/v1/canon.parquet')
WHERE is_pure AND cell ILIKE '%der%';
```

## Local usage

Requirements: Python 3.9+ and the `binaric` CLI on `PATH`. Run
`sh scripts/install-binaric.sh` to install it (downloads the prebuilt release
binary by default).

```bash
# Verify all sources and generate docs/ (exit 0 = all sources verified)
python3 scripts/crawl.py

# Verify only — do not write docs/ (used by PR CI)
python3 scripts/crawl.py --check

# Continue past a broken source and still publish the verified ones
python3 scripts/crawl.py --ignore-errors

# Require DuckDB to emit docs/v1/canon.parquet (CI build uses this)
python3 scripts/crawl.py --require-parquet

# Run the test suite (offline fixture; end-to-end tests need the binaric CLI)
python3 -m unittest discover -s tests -v
```

The crawler core stays stdlib-only. DuckDB is optional locally: without it,
`crawl.py` still succeeds with a notice and writes every artifact except
`v1/canon.parquet`; `--require-parquet` makes a missing DuckDB a hard error.

Reproducible output is supported via the standard `SOURCE_DATE_EPOCH`
environment variable (timestamps become deterministic).

## Submitting a package (human or AI agent)

You do **not** edit `docs/`. You add two or three small files and open a PR.
The submission is *verified*, so the files must be cryptographically consistent.

### Prerequisites

You must already have a published **static catalog mirror** produced by
`binaric pkg catalog-export <catalog_dir> -o <static_dir>` and served over
`https://` (for example a GitHub Pages site from your library repo's `docs/`).
You will need:

1. Your **author** ML-DSA-87 public key (`*.bpub.json`).
2. The **catalog** ML-DSA-87 public key that signs that mirror
   (`*.bpub.json` for the catalog key).

### Steps

1. Compute your author fingerprint:

   ```bash
   python3 -c "import json;print(json.load(open('author.bpub.json'))['pubkey_sha256'])"
   ```

2. Create `sources/<author_fp>/` and add:

   **`sources/<author_fp>/author.bpub.json`** — your author public key,
   verbatim. The crawler enforces `pubkey_sha256 == <author_fp>` (the directory
   name).

   **`sources/<author_fp>/<repo_slug>.catalog.bpub.json`** — the catalog public
   key that signs your mirror.

   **`sources/<author_fp>/<repo_slug>.json`** — source metadata (schema below).

3. Open a PR. CI runs `--check`; the crawler verifies your catalog signature,
   every record's author signature, and every `.bnr` bundle before the PR can
   pass.

### `<repo_slug>.json` schema

```json
{
  "schema_version": 1,
  "repo_slug": "acme-codecs",
  "author_fp": "0123…64 hex chars…cdef",
  "index_url": "https://example.com/acme-codecs/",
  "description": "Human-readable description of this repository.",
  "homepage": "https://github.com/acme/acme-codecs",
  "keywords": ["codec", "audio"],
  "license_policy": { "allow": ["MIT", "Apache-2.0"], "deny": [] },
  "packages": {
    "acme-codec-aac": { "description": "Per-package override", "keywords": ["aac"] }
  }
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `schema_version` | yes | `1` |
| `repo_slug` | yes | Must equal the filename (`<repo_slug>.json`). |
| `author_fp` | yes | Must equal the parent directory name. |
| `index_url` | yes | Base URL of the static catalog mirror (trailing slash). May be an `http(s)://` or `file://` URL, or a relative filesystem path (resolved against this file). |
| `mirror_urls` | no | Alternate mirror base URLs, tried in order as fallback. |
| `catalog_trust` | no | Filename of the catalog pubkey; defaults to `<repo_slug>.catalog.bpub.json`. |
| `description` / `homepage` / `keywords` | no | Shown in the web portal. |
| `license_policy` | no | `allow` / `deny` SPDX id lists. `deny` always wins; if `allow` is non-empty, only listed ids are accepted. |
| `packages` | no | Per-package overrides of `description` / `homepage` / `keywords`. |

## Incremental mirroring

The append-only log under `docs/v1/log/` lets a mirror stay in sync cheaply:

1. Fetch `docs/v1/log/head.json` — it lists every chunk file, its line count,
   and its SHA-256 digest.
2. Chunks with `"sealed": true` (100 lines) are **immutable** and cacheable
   forever by digest; only the final unsealed tail chunk may grow.
3. A mirror downloads any chunk it has not seen (by digest), appends it, and
   re-reads `head.json`.

The `index.json` and `packages/*.json` files are derived, compact views
regenerated every crawl; the log is the durable record of record ingestion.

## GitHub Pages

1. In the repository **Settings → Pages**, set *Source* to **GitHub Actions**.
2. By default CI downloads the prebuilt `binaric` release binary from
   `lpreimesberger/Binaric` (see [`scripts/install-binaric.sh`](scripts/install-binaric.sh)).
   Optionally set repository variables `BINARIC_REPO` / `BINARIC_RELEASE`
   (release tag) or `BINARIC_INSTALL_URL` / `BINARIC_INSTALL_PIP` to override.
3. Push to `main` (or let the scheduled workflow run). CI crawls, verifies,
   generates `docs/`, and deploys.

## License

MIT — see [LICENSE](LICENSE).
