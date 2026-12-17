# Adding a source

Every package source lives in its own small file under a directory named by the
author's ML-DSA-87 fingerprint (`pubkey_sha256`). Nothing here is hand-merged
into a giant registry — one file per repository means PRs never conflict.

```text
sources/
└── <author_fp>/                          # = author.bpub.json's pubkey_sha256
    ├── author.bpub.json                  # your author public key (committed verbatim)
    ├── <repo_slug>.json                  # source metadata (see below)
    └── <repo_slug>.catalog.bpub.json     # the catalog key that signs your mirror
```

## Checklist

- [ ] I have a published static catalog mirror (`binaric pkg catalog-export`)
      served over `https://`.
- [ ] `author.bpub.json` is my author key and its `pubkey_sha256` equals the
      directory name.
- [ ] `<repo_slug>.catalog.bpub.json` is the catalog key that signs that mirror.
- [ ] `<repo_slug>.json` has `repo_slug` equal to the filename and `author_fp`
      equal to the directory name.
- [ ] I ran `python3 scripts/crawl.py --check` locally and it passed.

## Minimal `<repo_slug>.json`

```json
{
  "schema_version": 1,
  "repo_slug": "acme-codecs",
  "author_fp": "0123…64 hex chars…cdef",
  "index_url": "https://example.com/acme-codecs/",
  "description": "Audio codecs for Binaric.",
  "homepage": "https://github.com/acme/acme-codecs",
  "keywords": ["codec", "audio"],
  "license_policy": { "allow": ["MIT", "Apache-2.0"], "deny": [] }
}
```

See the main [`README.md`](../README.md#repo_slugjson-schema) for the full
field reference, including `mirror_urls`, `catalog_trust`, and per-package
`packages` overrides.
