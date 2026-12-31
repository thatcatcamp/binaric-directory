#!/usr/bin/env python3
"""binaric-directory crawler, verifier, and static site/index generator.

This is a stdlib-only Python 3 program. It:

  1. Walks ``sources/`` and validates every committed trust anchor
     (``author.bpub.json``) and catalog pubkey (``<repo>.catalog.bpub.json``).
  2. For each source mirror, verifies the mirror's catalog snapshot signature
     with the ``binaric`` CLI (``binaric pkg search --trust <catalog.bpub>``),
     then fetches the full snapshot and verifies **every** record's ML-DSA-87
     author signature and its ``.bnr`` bundle (``binaric pkg import-local`` and
     ``binaric bundle verify --require-signed``).
  3. Generates the ``docs/`` GitHub Pages tree: a compact search index, sharded
     per-package metadata, and an append-only, chunked, incremental-mirror log.

Run locally::

    python3 scripts/crawl.py                 # full crawl -> ./docs
    python3 scripts/crawl.py --check         # verify only (no docs written)
    python3 scripts/crawl.py --ignore-errors # continue past a broken source

The module is also importable so the test suite can exercise individual
functions (validation, chunking, index building) without the network.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SCHEMA_VERSION = 1
CHUNK_SIZE = 100

LOG_HEAD_FORMAT = "binaric-directory-log-head/1"
LOG_LINE_FORMAT = "binaric-directory-log-entry/1"
INDEX_FORMAT = "binaric-directory-index/1"
PACKAGE_FORMAT = "binaric-directory-package/1"
PUBKEY_FORMAT = "binaric-pubkey-v1"
RECORD_FORMAT = "binaric-pkg-record/1"
SNAPSHOT_FORMAT = "binaric-pkg-snapshot/1"
CATALOG_HEAD_FORMAT = "binaric-pkg-head/1"
CELLS_FORMAT = "binaric-directory-cells/1"
DIRECTORY_BASE_URL = "https://thatcatcamp.github.io/binaric-directory/"
CELLS_TSV_COLUMNS = [
    "package", "cell", "signature", "effects", "license",
    "mirror_url", "catalog_key_url", "author_key_url", "summary",
]

# 64 lowercase hex chars (SHA-256 fingerprint / bundle id / snapshot hash).
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
# Contiguous zero-padded chunk filenames inside v1/log/.
CHUNK_FILE_RE = re.compile(r"^[0-9]{6}\.jsonl$")
# Package / repo slugs.
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

SPDX_LICENSES = {
    "MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "GPL-2.0-only",
    "GPL-2.0-or-later", "GPL-3.0-only", "GPL-3.0-or-later", "LGPL-2.1-only",
    "LGPL-2.1-or-later", "LGPL-3.0-only", "LGPL-3.0-or-later", "MPL-2.0",
    "ISC", "0BSD", "Zlib", "Unlicense", "CC0-1.0", "EPL-2.0", "CDDL-1.0",
    "AGPL-3.0-only", "AGPL-3.0-or-later", "BSL-1.0", "WTFPL", "LicenseRef-Proprietary",
}


class CrawlError(Exception):
    """A recoverable, per-source (or global) verification error."""


# ---------------------------------------------------------------------------
# Small stdlib helpers
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: str, obj, indent: int = 2) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=indent, sort_keys=False)
        f.write("\n")
    os.replace(tmp, path)


def write_bytes(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def now_iso() -> str:
    """UTC ISO-8601 timestamp; honors SOURCE_DATE_EPOCH for reproducibility."""
    raw = os.environ.get("SOURCE_DATE_EPOCH")
    ts = int(raw) if raw else int(_dt.datetime.now(_dt.timezone.utc).timestamp())
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).isoformat().replace("+00:00", "Z")


def fetch_bytes(url: str, timeout: int = 60) -> bytes:
    """Fetch ``url`` (file:// or http(s)://) into memory."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "file":
        path = urllib.request.url2pathname(parsed.path)
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            path = "//" + parsed.netloc + path
        with open(path, "rb") as f:
            return f.read()
    if parsed.scheme in ("http", "https"):
        req = urllib.request.Request(url, headers={"User-Agent": "binaric-directory-crawler/1"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    raise CrawlError("unsupported URL scheme: %r" % url)


def join_url(base: str, *parts: str) -> str:
    """Join a base URL with relative path parts, preserving scheme."""
    if base.startswith("file://"):
        # file:///abs/base + parts
        path = urllib.parse.urlparse(base).path.rstrip("/")
        for p in parts:
            path += "/" + p
        return "file://" + path
    return base.rstrip("/") + "/" + "/".join(parts)


def to_file_url(abs_path: str) -> str:
    return "file://" + abs_path


# ---------------------------------------------------------------------------
# binaric CLI runner
# ---------------------------------------------------------------------------

class Binaric:
    """Thin wrapper around the ``binaric`` CLI."""

    def __init__(self, executable: str | None = None):
        self.executable = executable or shutil.which("binaric")
        if not self.executable:
            raise CrawlError("binaric CLI not found on PATH; install it or pass --binaric")

    def run(self, *args: str, check: bool = False, timeout: int = 300):
        cmd = [self.executable, *args]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        if check and proc.returncode != 0:
            raise CrawlError(
                "binaric %s failed (exit %d): %s"
                % (" ".join(args), proc.returncode, proc.stderr.strip())
            )
        return proc

    def search(self, index_url: str, catalog_trust: str):
        """Verify the mirror catalog signature and return the record listing.

        ``pkg search`` caches per-catalog verdicts in a ``--store`` dir keyed by
        ``snapshot_hash`` (which does not change when a catalog is re-signed).
        Use a fresh store per call so a previously-untrusted verdict never
        sticks and hides a now-valid catalog.
        """
        with tempfile.TemporaryDirectory(prefix="bnr-search-") as store:
            proc = self.run(
                "pkg", "search", "--index", index_url,
                "--trust", catalog_trust, "--store", store, "--json", check=True,
            )
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise CrawlError("binaric pkg search returned invalid JSON: %s" % exc)
        if not isinstance(data, list):
            raise CrawlError("binaric pkg search returned %s, expected a list" % type(data).__name__)
        return data

    def verify_record_and_bundle(self, record_path: str, bundle_path: str, trust: str) -> None:
        """Verify a record's author signature and the bundle against ``trust``."""
        with tempfile.TemporaryDirectory(prefix="bnr-verify-") as store:
            self.run(
                "pkg", "import-local",
                "--bundle", bundle_path,
                "--record", record_path,
                "--trust", trust,
                "--store", store,
                check=True,
            )

    def verify_bundle(self, bundle_path: str, trust: str) -> None:
        self.run(
            "bundle", "verify", bundle_path,
            "--trust", trust, "--require-signed",
            check=True,
        )

    def graph_json(self, bundle_path: str) -> str:
        """Export the compiler graph JSON for a verified bundle."""
        proc = self.run("bundle", "inspect", bundle_path, "--graph-json", check=True)
        return proc.stdout


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate_pubkey(obj, context: str) -> str:
    """Validate a binaric public key JSON and return its SHA-256 fingerprint."""
    if not isinstance(obj, dict):
        raise CrawlError("%s: expected a JSON object" % context)
    if obj.get("format") != PUBKEY_FORMAT:
        raise CrawlError("%s: expected format %r" % (context, PUBKEY_FORMAT))
    if obj.get("alg") != "ml-dsa-87" or obj.get("alg_id") != 2:
        raise CrawlError("%s: expected alg ml-dsa-87 (alg_id 2)" % context)
    pubkey_hex = obj.get("pubkey_hex")
    if not isinstance(pubkey_hex, str) or not re.fullmatch(r"[0-9a-f]+", pubkey_hex):
        raise CrawlError("%s: pubkey_hex must be a hex string" % context)
    fp = obj.get("pubkey_sha256")
    if not isinstance(fp, str) or not HEX64_RE.fullmatch(fp):
        raise CrawlError("%s: pubkey_sha256 must be 64 hex chars" % context)
    # The committed fingerprint must actually be the SHA-256 of the raw pubkey.
    if sha256_bytes(bytes.fromhex(pubkey_hex)) != fp:
        raise CrawlError("%s: pubkey_sha256 does not match pubkey_hex" % context)
    return fp


def validate_source_meta(obj, expected_slug: str, expected_fp: str, context: str) -> dict:
    """Validate ``<repo_slug>.json`` source metadata and return it."""
    if not isinstance(obj, dict):
        raise CrawlError("%s: expected a JSON object" % context)
    if obj.get("schema_version") != SCHEMA_VERSION:
        raise CrawlError("%s: schema_version must be %d" % (context, SCHEMA_VERSION))
    slug = obj.get("repo_slug")
    if slug != expected_slug:
        raise CrawlError("%s: repo_slug %r != filename %r" % (context, slug, expected_slug))
    if not SLUG_RE.fullmatch(slug or ""):
        raise CrawlError("%s: repo_slug %r is not a valid slug" % (context, slug))
    author_fp = obj.get("author_fp")
    if not isinstance(author_fp, str) or not HEX64_RE.fullmatch(author_fp):
        raise CrawlError("%s: author_fp must be 64 hex chars" % context)
    if author_fp != expected_fp:
        raise CrawlError(
            "%s: author_fp %r != parent directory %r" % (context, author_fp, expected_fp)
        )
    index_url = obj.get("index_url")
    if not isinstance(index_url, str) or not index_url.strip():
        raise CrawlError("%s: index_url is required" % context)
    mirror_urls = obj.get("mirror_urls", [])
    if not isinstance(mirror_urls, list) or not all(isinstance(u, str) for u in mirror_urls):
        raise CrawlError("%s: mirror_urls must be a list of strings" % context)
    keywords = obj.get("keywords", [])
    if not isinstance(keywords, list) or not all(isinstance(k, str) for k in keywords):
        raise CrawlError("%s: keywords must be a list of strings" % context)
    packages = obj.get("packages", {})
    if not isinstance(packages, dict):
        raise CrawlError("%s: packages must be an object" % context)
    policy = obj.get("license_policy", {})
    if not isinstance(policy, dict):
        raise CrawlError("%s: license_policy must be an object" % context)
    for key in ("allow", "deny"):
        if key in policy and not isinstance(policy[key], list):
            raise CrawlError("%s: license_policy.%s must be a list" % (context, key))
    return obj


def discover_sources(repo_root: str) -> list[dict]:
    """Return a sorted list of source descriptors parsed from ``sources/``."""
    sources_dir = os.path.join(repo_root, "sources")
    if not os.path.isdir(sources_dir):
        raise CrawlError("sources/ directory not found: %s" % sources_dir)

    out: list[dict] = []
    for author_fp in sorted(os.listdir(sources_dir)):
        author_dir = os.path.join(sources_dir, author_fp)
        if not os.path.isdir(author_dir):
            continue
        if author_fp.startswith(".") or not HEX64_RE.fullmatch(author_fp):
            raise CrawlError("sources/%s: directory name must be a 64-hex author fingerprint" % author_fp)

        pubkey_path = os.path.join(author_dir, "author.bpub.json")
        if not os.path.isfile(pubkey_path):
            raise CrawlError("sources/%s/author.bpub.json is missing" % author_fp)
        committed_fp = validate_pubkey(read_json(pubkey_path), "sources/%s/author.bpub.json" % author_fp)
        if committed_fp != author_fp:
            raise CrawlError(
                "sources/%s: author.bpub.json fingerprint %s != directory name"
                % (author_fp, committed_fp)
            )

        for fname in sorted(os.listdir(author_dir)):
            if fname in ("author.bpub.json",) or fname.endswith(".catalog.bpub.json"):
                continue
            if not fname.endswith(".json"):
                continue
            slug = fname[: -len(".json")]
            meta_path = os.path.join(author_dir, fname)
            meta = validate_source_meta(read_json(meta_path), slug, author_fp, "sources/%s/%s" % (author_fp, fname))

            catalog_trust_name = meta.get("catalog_trust", slug + ".catalog.bpub.json")
            catalog_trust_path = os.path.join(author_dir, catalog_trust_name)
            if not os.path.isfile(catalog_trust_path):
                raise CrawlError(
                    "sources/%s/%s: catalog trust file %s is missing"
                    % (author_fp, fname, catalog_trust_name)
                )
            catalog_obj = read_json(catalog_trust_path)
            catalog_fp = validate_pubkey(catalog_obj, "sources/%s/%s" % (author_fp, catalog_trust_name))

            out.append({
                "author_fp": author_fp,
                "repo_slug": slug,
                "source_path": meta_path,
                "author_pubkey_path": pubkey_path,
                "catalog_pubkey_path": catalog_trust_path,
                "catalog_fp": catalog_fp,
                "meta": meta,
                "index_url": meta["index_url"],
                "mirror_urls": meta.get("mirror_urls", []),
            })
    return out


# ---------------------------------------------------------------------------
# Crawling a single source (mirror)
# ---------------------------------------------------------------------------

def _resolve_index_url(raw: str, source_path: str) -> str:
    """Allow a relative filesystem path, resolved against the source file dir."""
    if raw.startswith("file://") or raw.startswith("http://") or raw.startswith("https://"):
        return raw
    # Relative filesystem path -> absolute file:// URL.
    base = os.path.dirname(os.path.abspath(source_path))
    return to_file_url(os.path.normpath(os.path.join(base, raw)))


def _license_allowed(license_id: str | None, policy: dict) -> bool:
    if not policy:
        return True
    allow = set(policy.get("allow") or [])
    deny = set(policy.get("deny") or [])
    # "deny" always wins; otherwise a package must be explicitly allowed.
    if license_id in deny:
        return False
    if allow and license_id not in allow:
        return False
    return True


def crawl_source(src: dict, binaric: Binaric, workdir: str) -> dict:
    """Verify one source mirror and return its normalized, verified records."""
    author_fp = src["author_fp"]
    slug = src["repo_slug"]
    author_trust = src["author_pubkey_path"]
    catalog_trust = src["catalog_pubkey_path"]
    policy = src["meta"].get("license_policy", {})

    urls = [src["index_url"]] + src["mirror_urls"]
    last_err: Exception | None = None

    for raw_url in urls:
        index_url = _resolve_index_url(raw_url, src["source_path"])
        try:
            return _crawl_one_url(src, binaric, workdir, index_url, author_trust,
                                  catalog_trust, policy)
        except CrawlError as exc:  # try the next mirror
            last_err = exc
        except Exception as exc:  # network/timeout/etc -> try the next mirror
            last_err = exc
    raise CrawlError("all mirrors failed for %s/%s: %s" % (author_fp, slug, last_err))


def _crawl_one_url(src, binaric, workdir, index_url, author_trust, catalog_trust, policy) -> dict:
    author_fp = src["author_fp"]
    slug = src["repo_slug"]

    catalog_fp_expected = src["catalog_fp"]

    # 1. Verify the catalog snapshot signature via ``binaric pkg search``.
    #    ``search`` only returns records from catalogs whose snapshot signature
    #    verifies against the committed catalog pubkey. It returns [] (exit 0)
    #    for an untrusted or empty catalog, so we cross-check against the
    #    directly-fetched snapshot below.
    listing = binaric.search(index_url, catalog_trust)
    trusted = set()
    for entry in listing:
        if entry.get("catalog_fp") != catalog_fp_expected:
            raise CrawlError(
                "%s/%s: mirror reports catalog_fp %r, expected committed %r"
                % (author_fp, slug, entry.get("catalog_fp"), catalog_fp_expected)
            )
        key = (entry.get("author"), entry.get("name"), entry.get("seq"), entry.get("bundle_id"))
        trusted.add(key)

    # 2. Fetch the signed catalog head + snapshot (full version history).
    head = json.loads(fetch_bytes(join_url(index_url, "catalog", "head.json")))
    if not isinstance(head, dict) or head.get("format") != CATALOG_HEAD_FORMAT:
        raise CrawlError("%s/%s: catalog head.json has unexpected format" % (author_fp, slug))
    snapshot_hash = head.get("snapshot_hash")
    if not isinstance(snapshot_hash, str) or not HEX64_RE.fullmatch(snapshot_hash):
        raise CrawlError("%s/%s: catalog head.json missing valid snapshot_hash" % (author_fp, slug))

    snapshot = json.loads(fetch_bytes(join_url(index_url, "catalog", snapshot_hash + ".json")))
    if not isinstance(snapshot, dict) or snapshot.get("format") != SNAPSHOT_FORMAT:
        raise CrawlError("%s/%s: snapshot %s has unexpected format" % (author_fp, slug, snapshot_hash))

    records = snapshot.get("records", [])
    if not isinstance(records, list):
        raise CrawlError("%s/%s: snapshot records is not a list" % (author_fp, slug))

    # Cross-check the snapshot's signed head against head.json.
    snap_head = snapshot.get("head", {})
    if snap_head.get("snapshot_hash") != snapshot_hash:
        raise CrawlError("%s/%s: snapshot/head mismatch" % (author_fp, slug))

    # If the mirror serves records but ``search`` trusted none of them, the
    # catalog snapshot is not signed by the committed catalog key.
    if not listing and records:
        raise CrawlError(
            "%s/%s: catalog snapshot is not trusted under the committed catalog key"
            % (author_fp, slug)
        )

    records_by_key = {}
    for rec in records:
        if not isinstance(rec, dict) or rec.get("format") != RECORD_FORMAT:
            raise CrawlError("%s/%s: non-record object in snapshot" % (author_fp, slug))
        author = rec.get("author", {})
        rec_fp = author.get("pubkey_sha256") if isinstance(author, dict) else None
        key = (rec_fp, rec.get("name"), rec.get("seq"), rec.get("bundle_id"))
        records_by_key[key] = rec

    verified = []
    for key in sorted(trusted, key=lambda k: (k[0] or "", k[1] or "", k[2] or 0)):
        rec_fp, name, seq, bundle_id = key
        if rec_fp != author_fp:
            # Mirror may host other authors; only ingest this author's records.
            continue
        rec = records_by_key.get(key)
        if rec is None:
            raise CrawlError("%s/%s: catalog listing record %r@%r missing from snapshot"
                            % (author_fp, slug, name, seq))
        if not (isinstance(name, str) and SLUG_RE.fullmatch(name)
                and isinstance(seq, int) and seq >= 1
                and isinstance(bundle_id, str) and HEX64_RE.fullmatch(bundle_id)):
            raise CrawlError("%s/%s: malformed record %r seq=%r" % (author_fp, slug, name, seq))

        license_id = rec.get("license")
        if not _license_allowed(license_id, policy):
            continue  # license denied by this source's policy

        # 3. Fetch + verify the bundle and record author signature.
        bundle_url = join_url(index_url, "bundles", bundle_id + ".bnr")
        bundle_bytes = fetch_bytes(bundle_url)
        bundle_sha = sha256_bytes(bundle_bytes)

        rec_dir = os.path.join(workdir, "verify", author_fp, slug, name, str(seq))
        os.makedirs(rec_dir, exist_ok=True)
        rec_path = os.path.join(rec_dir, "record.pkg.json")
        bundle_path = os.path.join(rec_dir, "bundle.bnr")
        write_json(rec_path, rec)
        write_bytes(bundle_path, bundle_bytes)

        binaric.verify_record_and_bundle(rec_path, bundle_path, author_trust)
        binaric.verify_bundle(bundle_path, author_trust)
        graph_json = binaric.graph_json(bundle_path)

        verified.append({
            "author_fp": author_fp,
            "name": name,
            "seq": seq,
            "bundle_id": bundle_id,
            "bundle_sha256": bundle_sha,
            "record": rec,
            "catalog_slug": slug,
            "catalog_fp": src["catalog_fp"],
            "snapshot_hash": snapshot_hash,
            "mirror_url": index_url,
            "graph_json": graph_json,
        })

    return {
        "repo_slug": slug,
        "author_fp": author_fp,
        "catalog_fp": src["catalog_fp"],
        "snapshot_hash": snapshot_hash,
        "mirror_url": index_url,
        "records": verified,
        "total_in_snapshot": len(records),
    }


# ---------------------------------------------------------------------------
# Per-package metadata enrichment (directory-maintainer provided)
# ---------------------------------------------------------------------------

def enrichment_for(meta: dict, name: str) -> dict:
    """Merge top-level source metadata with per-package overrides."""
    base = {
        "description": meta.get("description"),
        "homepage": meta.get("homepage"),
        "keywords": meta.get("keywords", []),
    }
    pkg = (meta.get("packages") or {}).get(name, {})
    if isinstance(pkg, dict):
        for key in ("description", "homepage"):
            if pkg.get(key) is not None:
                base[key] = pkg[key]
        if isinstance(pkg.get("keywords"), list):
            base["keywords"] = pkg["keywords"]
    return base


def _dedupe_sorted(values) -> list[str]:
    """Return a sorted, de-duplicated list of strings."""
    return sorted({str(v) for v in (values or [])})


def _format_cell_signature(args, results) -> str:
    return "(%s) -> (%s)" % (", ".join(args or []), ", ".join(results or []))


def _cell_entries_for_package(author_fp, name, latest, enrich) -> list[dict]:
    """Build one Canon row per exported root of a package's latest version."""
    record = latest["record"]
    roots = record.get("root_signatures") or {}
    root_hashes = record.get("root_hashes") or {}
    author_key_url = "v1/keys/%s/author.bpub.json" % author_fp
    catalog_slug = latest["catalog_slug"]
    catalog_key_url = "v1/keys/%s/%s.catalog.bpub.json" % (author_fp, catalog_slug)
    kw = list(enrich.get("keywords") or [])
    entries = []
    for cell in sorted(roots):
        sig = roots.get(cell) or {}
        args = list(sig.get("args") or [])
        results = list(sig.get("results") or [])
        effects = _dedupe_sorted(sig.get("derived_effects") or [])
        entry_caps = _dedupe_sorted(sig.get("entry_caps") or [])
        raw_hash = root_hashes.get(cell)
        core_hash = raw_hash if isinstance(raw_hash, str) and HEX64_RE.fullmatch(raw_hash) else None
        entries.append({
            "cell": cell,
            "package": name,
            "seq": latest["seq"],
            "author_fp": author_fp,
            "bundle_id": latest["bundle_id"],
            "core_hash": core_hash,
            "license": record.get("license"),
            "summary": record.get("summary") or "",
            "keywords": kw,
            "args": args,
            "results": results,
            "signature": _format_cell_signature(args, results),
            "effects": effects,
            "is_pure": len(effects) == 0,
            "entry_caps": entry_caps,
            "mirror_url": latest["mirror_url"],
            "catalog_slug": catalog_slug,
            "catalog_fp": latest["catalog_fp"],
            "author_key_url": author_key_url,
            "catalog_key_url": catalog_key_url,
            "graph_url": latest.get("graph_url"),
        })
    return entries


def _tsv_escape(value) -> str:
    text = "" if value is None else str(value)
    return (text.replace("\\", "\\\\")
                .replace("\t", "\\t")
                .replace("\r", "\\r")
                .replace("\n", "\\n"))


def _cells_tsv(cells: list[dict]) -> str:
    lines = ["\t".join(CELLS_TSV_COLUMNS)]
    for c in cells:
        effects = ",".join(c.get("effects") or []) if c.get("effects") else "pure"
        row = [
            c.get("package") or "",
            c.get("cell") or "",
            c.get("signature") or "",
            effects,
            c.get("license") or "",
            c.get("mirror_url") or "",
            c.get("catalog_key_url") or "",
            c.get("author_key_url") or "",
            _tsv_escape(c.get("summary")),
        ]
        lines.append("\t".join(row))
    return "\n".join(lines) + "\n"


def _llms_txt() -> str:
    base = DIRECTORY_BASE_URL.rstrip("/")
    return (
        "# binaric-directory Canon\n\n"
        "Verified Binaric packages and cell-level signatures. Trust anchors are "
        "ML-DSA-87 public keys copied to `v1/keys/`.\n\n"
        "## Endpoints\n"
        "- `v1/cells.tsv` — fastest scan/grep: one line per cell.\n"
        "- `v1/cells.json` — structured cells (args, results, effects, entry_caps, graph_url).\n"
        "- `v1/canon.parquet` — typed ZSTD Parquet for DuckDB and agents.\n"
        "- `v1/index.json` — package index and crawl verification report.\n"
        "- `v1/keys/<author_fp>/...` — author and catalog ML-DSA-87 public keys.\n"
        "- `llms.txt` — this discovery guide.\n\n"
        "## DuckDB over HTTPS (zero server)\n"
        "```sql\n"
        "SELECT package, cell, signature, effects\n"
        "FROM read_parquet('%s/v1/canon.parquet')\n"
        "WHERE is_pure AND cell ILIKE '%%der%%';\n"
        "```\n\n"
        "## Verified install (3 steps)\n"
        "```bash\n"
        "curl -fsSL %s/<author_key_url> -o author.bpub.json\n"
        "curl -fsSL %s/<catalog_key_url> -o catalog.bpub.json\n"
        "binaric pkg get <package> --index <mirror_url> --trust author.bpub.json "
        "--catalog-trust catalog.bpub.json --namespace <ns>\n"
        "```\n\n"
        "`<author_key_url>` / `<catalog_key_url>` are the site-relative fields in "
        "`cells.json` / `cells.tsv` (e.g. `v1/keys/<author_fp>/author.bpub.json`). "
        "Prefix `%s` as shown above.\n\n"
        "## Call an imported cell\n"
        "```sexpr\n"
        "(call @<ns>/<cell> %%arg1 %%arg2)\n"
        "```\n"
    ) % (base, base, base, base)


def _write_parquet(cells: list[dict], path: str, require_parquet: bool = False) -> bool:
    """Write the Canon Parquet file via DuckDB when available."""
    try:
        import duckdb  # type: ignore
    except ImportError:
        if require_parquet:
            raise CrawlError(
                "DuckDB is required for --require-parquet but is not installed; "
                "install it with: python3 -m pip install duckdb"
            )
        print(
            "[notice] duckdb not installed; skipping %s "
            "(install duckdb or pass --require-parquet in CI)" % path,
            file=sys.stderr,
        )
        if os.path.exists(path):
            os.remove(path)
        return False

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    con = duckdb.connect()
    try:
        con.execute(
            """CREATE TABLE canon (
  cell VARCHAR,
  package VARCHAR,
  seq BIGINT,
  author_fp VARCHAR,
  bundle_id VARCHAR,
  core_hash VARCHAR,
  license VARCHAR,
  summary VARCHAR,
  keywords VARCHAR[],
  args VARCHAR[],
  results VARCHAR[],
  signature VARCHAR,
  effects VARCHAR[],
  is_pure BOOLEAN,
  entry_caps VARCHAR[],
  mirror_url VARCHAR,
  catalog_slug VARCHAR,
  catalog_fp VARCHAR,
  author_key_url VARCHAR,
  catalog_key_url VARCHAR,
  graph_url VARCHAR
)"""
        )
        rows = [
            (
                c.get("cell"), c.get("package"), int(c.get("seq") or 0),
                c.get("author_fp"), c.get("bundle_id"), c.get("core_hash"),
                c.get("license"),
                c.get("summary"), c.get("keywords") or [],
                c.get("args") or [], c.get("results") or [],
                c.get("signature"), c.get("effects") or [],
                bool(c.get("is_pure")), c.get("entry_caps") or [],
                c.get("mirror_url"), c.get("catalog_slug"), c.get("catalog_fp"),
                c.get("author_key_url"), c.get("catalog_key_url"),
                c.get("graph_url"),
            )
            for c in cells
        ]
        if rows:
            placeholders = ", ".join(["?"] * 21)
            con.executemany("INSERT INTO canon VALUES (%s)" % placeholders, rows)
        target = os.path.abspath(path).replace("'", "''")
        con.execute(
            "COPY (SELECT * FROM canon ORDER BY package, cell, author_fp) "
            "TO '%s' (FORMAT PARQUET, COMPRESSION ZSTD)" % target
        )
    finally:
        con.close()
    return True


def _package_index_entry(author_fp, name, versions, enrich):
    latest = versions[-1]  # versions sorted by seq
    record = latest["record"]
    roots = record.get("root_signatures") or {}
    return {
        "author_fp": author_fp,
        "name": name,
        "latest_seq": latest["seq"],
        "bundle_id": latest["bundle_id"],
        "summary": record.get("summary"),
        "description": enrich.get("description"),
        "homepage": enrich.get("homepage"),
        "keywords": enrich.get("keywords", []),
        "license": record.get("license"),
        "copyright": record.get("copyright", []),
        "roots": roots,
        "effects": record.get("effects", []),
        "entry_caps": _dedupe_sorted(record.get("entry_caps", [])),
        "version_count": len(versions),
        "mirror_url": latest["mirror_url"],
        "catalog_slug": latest["catalog_slug"],
        "catalog_fp": latest["catalog_fp"],
        "snapshot_hash": latest["snapshot_hash"],
        "graph_url": latest.get("graph_url"),
    }


# ---------------------------------------------------------------------------
# Append-only chunked log
# ---------------------------------------------------------------------------

def _normalize_prior_log_url(prior_log: str) -> str:
    raw = prior_log.strip()
    if raw.startswith(("https://", "http://", "file://")):
        return raw.rstrip("/")
    return to_file_url(os.path.abspath(raw)).rstrip("/")


def _validate_log_head(head) -> list[dict]:
    if not isinstance(head, dict):
        raise CrawlError("prior log head.json must be a JSON object")
    if head.get("format") != LOG_HEAD_FORMAT:
        raise CrawlError("unexpected log head format %r (expected %r)" % (head.get("format"), LOG_HEAD_FORMAT))
    if head.get("chunk_size") != CHUNK_SIZE:
        raise CrawlError("unexpected log chunk_size %r (expected %d)" % (head.get("chunk_size"), CHUNK_SIZE))
    chunks = head.get("chunks")
    if not isinstance(chunks, list):
        raise CrawlError("log head.json chunks must be a list")
    for idx, chunk in enumerate(chunks):
        if not isinstance(chunk, dict):
            raise CrawlError("log chunk metadata at index %d must be an object" % idx)
        fname = chunk.get("file")
        expected_name = _chunk_file_name(idx)
        if not isinstance(fname, str) or not CHUNK_FILE_RE.fullmatch(fname) or fname != expected_name:
            raise CrawlError("invalid log chunk filename %r at index %d (expected %r)" % (fname, idx, expected_name))
        sha = chunk.get("sha256")
        if not isinstance(sha, str) or not HEX64_RE.fullmatch(sha):
            raise CrawlError("log chunk %s has invalid sha256 %r" % (fname, sha))
        lines = chunk.get("lines")
        if isinstance(lines, bool) or not isinstance(lines, int) or lines < 1:
            raise CrawlError("log chunk %s has invalid line count %r" % (fname, lines))
        sealed = chunk.get("sealed")
        if not isinstance(sealed, bool):
            raise CrawlError("log chunk %s has invalid sealed flag %r" % (fname, sealed))
        is_last = idx == len(chunks) - 1
        if not is_last and (not sealed or lines != CHUNK_SIZE):
            raise CrawlError("non-final log chunk %s must be sealed with %d lines" % (fname, CHUNK_SIZE))
        if sealed and lines != CHUNK_SIZE:
            raise CrawlError("sealed log chunk %s must have %d lines (got %d)" % (fname, CHUNK_SIZE, lines))
        if not sealed and lines >= CHUNK_SIZE:
            raise CrawlError("unsealed log chunk %s must have fewer than %d lines (got %d)" % (fname, CHUNK_SIZE, lines))
    return chunks


def _parse_and_verify_chunk(fname: str, raw: bytes, chunk: dict, start_seq: int) -> list[dict]:
    actual_sha = sha256_bytes(raw)
    if actual_sha != chunk["sha256"]:
        raise CrawlError(
            "log chunk %s sha256 mismatch: expected %s, got %s" % (fname, chunk["sha256"], actual_sha)
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CrawlError("log chunk %s is not valid UTF-8: %s" % (fname, exc)) from exc
    entries = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CrawlError("log chunk %s line %d invalid JSON: %s" % (fname, line_no, exc)) from exc
        if not isinstance(obj, dict):
            raise CrawlError("log chunk %s line %d must be a JSON object" % (fname, line_no))
        expected_seq = start_seq + len(entries)
        if obj.get("log_seq") != expected_seq:
            raise CrawlError(
                "log chunk %s line %d has log_seq %r (expected %d)"
                % (fname, line_no, obj.get("log_seq"), expected_seq)
            )
        for field in ("author_fp", "name", "seq"):
            if field not in obj:
                raise CrawlError("log chunk %s line %d missing %r" % (fname, line_no, field))
        entries.append(obj)
    if len(entries) != chunk["lines"]:
        raise CrawlError(
            "log chunk %s line count mismatch: expected %d, got %d"
            % (fname, chunk["lines"], len(entries))
        )
    return entries


def restore_prior_log(prior_log: str, log_dir: str, verbose: bool = False) -> bool:
    """Fetch and verify a prior ``v1/log`` tree into ``log_dir``.

    Returns ``False`` only when ``head.json`` does not exist yet (404 / missing
    file bootstrap). Any corruption, schema mismatch, or other fetch error
    raises ``CrawlError`` rather than silently resetting the append-only log.
    """
    origin = _normalize_prior_log_url(prior_log)
    head_url = join_url(origin, "head.json")
    try:
        head_raw = fetch_bytes(head_url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            if verbose:
                print("[notice] prior log not found at %s (404); starting fresh" % head_url, file=sys.stderr)
            return False
        raise CrawlError("failed to fetch prior log head %s: HTTP %d" % (head_url, exc.code)) from exc
    except FileNotFoundError:
        if verbose:
            print("[notice] prior log not found at %s; starting fresh" % head_url, file=sys.stderr)
        return False
    except Exception as exc:
        raise CrawlError("failed to fetch prior log head %s: %s" % (head_url, exc)) from exc

    try:
        head = json.loads(head_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CrawlError("invalid prior log head JSON from %s: %s" % (head_url, exc)) from exc

    chunks = _validate_log_head(head)
    stage_dir = tempfile.mkdtemp(prefix="bnr-log-restore-")
    try:
        total_lines = 0
        for chunk in chunks:
            fname = chunk["file"]
            chunk_url = join_url(origin, fname)
            try:
                raw = fetch_bytes(chunk_url)
            except Exception as exc:
                raise CrawlError("failed to fetch prior log chunk %s: %s" % (chunk_url, exc)) from exc
            entries = _parse_and_verify_chunk(fname, raw, chunk, total_lines)
            total_lines += len(entries)
            write_bytes(os.path.join(stage_dir, fname), raw)

        if head.get("total_records") != total_lines:
            raise CrawlError(
                "prior log total_records mismatch: expected %r, got %d"
                % (head.get("total_records"), total_lines)
            )
        write_bytes(os.path.join(stage_dir, "head.json"), head_raw)

        os.makedirs(log_dir, exist_ok=True)
        for chunk in chunks:
            fname = chunk["file"]
            shutil.copy2(os.path.join(stage_dir, fname), os.path.join(log_dir, fname))
        shutil.copy2(os.path.join(stage_dir, "head.json"), os.path.join(log_dir, "head.json"))
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    if verbose:
        print(
            "[ok]   restored prior log (%d records, %d chunk(s)) from %s"
            % (total_lines, len(chunks), origin),
            file=sys.stderr,
        )
    return True


def _load_existing_log(log_dir: str):
    """Return (head, sealed_chunk_metas, tail_lines, total_lines, set_of_keys)."""
    head_path = os.path.join(log_dir, "head.json")
    if not os.path.isfile(head_path):
        return None, [], [], 0, set()
    try:
        head = read_json(head_path)
    except (OSError, json.JSONDecodeError) as exc:
        raise CrawlError("invalid existing log head %s: %s" % (head_path, exc)) from exc

    chunks = _validate_log_head(head)
    sealed_chunks = []
    tail_lines = []
    total_lines = 0
    keys = set()
    for idx, chunk in enumerate(chunks):
        fname = chunk["file"]
        cpath = os.path.join(log_dir, fname)
        if not os.path.isfile(cpath):
            raise CrawlError("existing log chunk %s is missing from %s" % (fname, log_dir))
        with open(cpath, "rb") as f:
            raw = f.read()
        entries = _parse_and_verify_chunk(fname, raw, chunk, total_lines)
        total_lines += len(entries)
        for obj in entries:
            keys.add((obj["author_fp"], obj["name"], obj["seq"]))
        if idx == len(chunks) - 1 and not chunk["sealed"]:
            tail_lines = entries
        else:
            sealed_chunks.append(dict(chunk))

    if head.get("total_records") != total_lines:
        raise CrawlError(
            "existing log total_records mismatch: expected %r, got %d"
            % (head.get("total_records"), total_lines)
        )
    return head, sealed_chunks, tail_lines, total_lines, keys


def _chunk_file_name(index: int) -> str:
    return "%06d.jsonl" % index


def build_log(log_dir: str, records: list[dict], generated_at: str) -> dict:
    """Append new records to the chunked log, preserving immutable chunks.

    Sealed (100-line) chunks are never rewritten on disk; only the final,
    unsealed tail chunk may be extended (or a new chunk created after a sealed
    last chunk). Returns the new ``head.json`` object.
    """
    head, sealed_chunks, tail_lines, existing_total, existing_keys = _load_existing_log(log_dir)

    new_records = []
    seen_keys = set(existing_keys)
    for r in records:
        key = (r["author_fp"], r["name"], r["seq"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        new_records.append(r)
    new_records.sort(key=lambda r: (r["author_fp"], r["name"], r["seq"]))

    os.makedirs(log_dir, exist_ok=True)

    if not new_records:
        if head is None:
            head = {
                "format": LOG_HEAD_FORMAT,
                "chunk_size": CHUNK_SIZE,
                "generated_at": generated_at,
                "total_records": 0,
                "chunks": [],
            }
        else:
            head["generated_at"] = generated_at
        write_json(os.path.join(log_dir, "head.json"), head)
        return head

    log_seq = existing_total
    queue = list(tail_lines)
    for rec in new_records:
        entry = {
            "format": LOG_LINE_FORMAT,
            "log_seq": log_seq,
            "author_fp": rec["author_fp"],
            "name": rec["name"],
            "seq": rec["seq"],
            "bundle_id": rec["bundle_id"],
            "bundle_sha256": rec["bundle_sha256"],
            "catalog_slug": rec["catalog_slug"],
            "catalog_fp": rec["catalog_fp"],
            "snapshot_hash": rec["snapshot_hash"],
            "mirror_url": rec["mirror_url"],
            "ingested_at": generated_at,
            "record": rec["record"],
        }
        log_seq += 1
        queue.append(entry)

    # Keep already-sealed chunks completely untouched on disk.
    chunk_infos = list(sealed_chunks)
    next_index = len(sealed_chunks)

    i = 0
    idx = next_index
    while i < len(queue):
        part = queue[i:i + CHUNK_SIZE]
        fname = _chunk_file_name(idx)
        _write_chunk(log_dir, fname, part)
        sealed = len(part) == CHUNK_SIZE
        chunk_infos.append({
            "file": fname, "lines": len(part),
            "sha256": sha256_file(os.path.join(log_dir, fname)),
            "sealed": sealed,
        })
        i += CHUNK_SIZE
        idx += 1

    total = sum(c["lines"] for c in chunk_infos)
    head = {
        "format": LOG_HEAD_FORMAT,
        "chunk_size": CHUNK_SIZE,
        "generated_at": generated_at,
        "total_records": total,
        "chunks": chunk_infos,
    }
    write_json(os.path.join(log_dir, "head.json"), head)
    return head


def _write_chunk(log_dir: str, fname: str, entries: list[dict]) -> None:
    path = os.path.join(log_dir, fname)
    with open(path, "w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, sort_keys=False) + "\n")


# ---------------------------------------------------------------------------
# docs/ generation
# ---------------------------------------------------------------------------

def build_docs(repo_root: str, out_dir: str, verified_records: list[dict],
               crawl_report: dict, generated_at: str,
               require_parquet: bool = False) -> dict:
    """Generate the complete ``docs/`` tree and return the index object."""
    # Dedup by (author_fp, name, seq), keeping the first (deterministic) source.
    deduped: dict[tuple, dict] = {}
    for r in sorted(verified_records, key=lambda x: (x["author_fp"], x["name"], x["seq"], x["catalog_slug"])):
        key = (r["author_fp"], r["name"], r["seq"])
        deduped.setdefault(key, r)

    # Group versions per package.
    packages: dict[tuple, list[dict]] = {}
    for r in deduped.values():
        packages.setdefault((r["author_fp"], r["name"]), []).append(r)
    for key in packages:
        packages[key].sort(key=lambda r: r["seq"])

    # Source metadata lookup for enrichment and copying committed trust keys.
    sources = discover_sources(repo_root)
    sources_meta = {}
    for src in sources:
        sources_meta[(src["author_fp"], src["repo_slug"])] = src["meta"]
        author_key_dst = os.path.join(
            out_dir, "v1", "keys", src["author_fp"], "author.bpub.json"
        )
        catalog_key_dst = os.path.join(
            out_dir, "v1", "keys", src["author_fp"],
            src["repo_slug"] + ".catalog.bpub.json",
        )
        with open(src["author_pubkey_path"], "rb") as f:
            write_bytes(author_key_dst, f.read())
        with open(src["catalog_pubkey_path"], "rb") as f:
            write_bytes(catalog_key_dst, f.read())

    cells: list[dict] = []
    index_packages = []
    for (author_fp, name), versions in packages.items():
        # Export each version's compiler graph JSON into the site tree and
        # record its site-root-relative URL for the viewer link.
        for v in versions:
            graph_json = v.get("graph_json")
            if graph_json is None:
                v["graph_url"] = None
                continue
            graph_rel = "v1/graphs/%s/%s/%s.graph.json" % (author_fp, name, v["seq"])
            write_bytes(os.path.join(out_dir, *graph_rel.split("/")),
                        graph_json.encode("utf-8"))
            v["graph_url"] = graph_rel

        latest = versions[-1]
        enrich = enrichment_for(
            sources_meta.get((author_fp, latest["catalog_slug"]), {}), name
        )
        index_packages.append(_package_index_entry(
            author_fp, name, versions, enrich
        ))
        cells.extend(_cell_entries_for_package(author_fp, name, latest, enrich))

        shard = {
            "format": PACKAGE_FORMAT,
            "author_fp": author_fp,
            "name": name,
            "latest_seq": latest["seq"],
            "description": enrich.get("description"),
            "homepage": enrich.get("homepage"),
            "keywords": enrich.get("keywords", []),
            "versions": [
                {
                    "seq": v["seq"],
                    "bundle_id": v["bundle_id"],
                    "bundle_sha256": v["bundle_sha256"],
                    "record": v["record"],
                    "catalog_slug": v["catalog_slug"],
                    "catalog_fp": v["catalog_fp"],
                    "snapshot_hash": v["snapshot_hash"],
                    "mirror_url": v["mirror_url"],
                    "graph_url": v["graph_url"],
                }
                for v in versions
            ],
        }
        shard_path = os.path.join(
            out_dir, "v1", "packages", author_fp[:2], author_fp, name + ".json"
        )
        write_json(shard_path, shard)

    index_packages.sort(key=lambda p: (p["author_fp"], p["name"]))

    cells.sort(key=lambda c: (c["package"], c["cell"], c["author_fp"]))
    cells_doc = {
        "format": CELLS_FORMAT,
        "generated_at": generated_at,
        "cell_count": len(cells),
        "cells": cells,
    }
    write_json(os.path.join(out_dir, "v1", "cells.json"), cells_doc)
    write_bytes(
        os.path.join(out_dir, "v1", "cells.tsv"),
        _cells_tsv(cells).encode("utf-8"),
    )
    _write_parquet(
        cells, os.path.join(out_dir, "v1", "canon.parquet"),
        require_parquet=require_parquet,
    )
    write_bytes(
        os.path.join(out_dir, "llms.txt"),
        _llms_txt().encode("utf-8"),
    )

    index = {
        "format": INDEX_FORMAT,
        "generated_at": generated_at,
        "package_count": len(index_packages),
        "crawl": crawl_report,
        "packages": index_packages,
    }
    write_json(os.path.join(out_dir, "v1", "index.json"), index)

    # Append-only chunked log.
    log_dir = os.path.join(out_dir, "v1", "log")
    build_log(log_dir, [r for r in deduped.values()], generated_at)

    # Copy web assets.
    web_dir = os.path.join(repo_root, "web")
    if os.path.isdir(web_dir):
        for fname in os.listdir(web_dir):
            src = os.path.join(web_dir, fname)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(out_dir, fname))

    # GitHub Pages: disable Jekyll.
    write_bytes(os.path.join(out_dir, ".nojekyll"), b"")

    return index


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def crawl(repo_root: str, out_dir: str | None, binaric: Binaric,
          ignore_errors: bool = False, check_only: bool = False,
          verbose: bool = False, require_parquet: bool = False,
          prior_log: str | None = None) -> int:
    """Run the full crawl. Returns a process exit code."""
    if require_parquet:
        try:
            import duckdb  # noqa: F401  # type: ignore
        except ImportError as exc:
            raise CrawlError(
                "DuckDB is required for --require-parquet but is not installed; "
                "install it with: python3 -m pip install duckdb"
            ) from exc
    generated_at = now_iso()
    sources = discover_sources(repo_root)

    workdir = tempfile.mkdtemp(prefix="bnr-crawl-")
    verified_records: list[dict] = []
    report = {
        "sources_checked": len(sources),
        "sources_verified": 0,
        "sources_failed": [],
        "records_verified": 0,
    }
    catalogs = []

    try:
        for src in sources:
            label = "%s/%s" % (src["author_fp"], src["repo_slug"])
            try:
                result = crawl_source(src, binaric, workdir)
                report["sources_verified"] += 1
                report["records_verified"] += len(result["records"])
                catalogs.append({
                    "repo_slug": result["repo_slug"],
                    "author_fp": result["author_fp"],
                    "catalog_fp": result["catalog_fp"],
                    "snapshot_hash": result["snapshot_hash"],
                    "mirror_url": result["mirror_url"],
                    "record_count": len(result["records"]),
                })
                verified_records.extend(result["records"])
                if verbose:
                    print("[ok]   %s (%d records)" % (label, len(result["records"])), file=sys.stderr)
            except CrawlError as exc:
                report["sources_failed"].append({"source": label, "error": str(exc)})
                print("[fail] %s: %s" % (label, exc), file=sys.stderr)
                if not ignore_errors:
                    return 1
            except Exception as exc:  # unexpected -> surface, but keep going if allowed
                report["sources_failed"].append({"source": label, "error": repr(exc)})
                print("[fail] %s: unexpected %r" % (label, exc), file=sys.stderr)
                if not ignore_errors:
                    return 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    report["catalogs"] = catalogs

    if not check_only and out_dir is not None:
        if prior_log:
            log_dir = os.path.join(out_dir, "v1", "log")
            if not os.path.isfile(os.path.join(log_dir, "head.json")):
                restore_prior_log(prior_log, log_dir, verbose=verbose)
        index = build_docs(
            repo_root, out_dir, verified_records, report, generated_at,
            require_parquet=require_parquet,
        )
        if verbose:
            print(
                "[done] wrote %d packages to %s" % (index.get("package_count", 0), out_dir),
                file=sys.stderr,
            )

    if report["sources_failed"]:
        return 1 if not ignore_errors else 0
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parser.add_argument("--repo-root", default=default_root,
                        help="repository root (default: parent of scripts/)")
    parser.add_argument("--out", default=None,
                        help="output directory (default: <repo-root>/docs)")
    parser.add_argument("--binaric", default=None, help="path to the binaric CLI")
    parser.add_argument("--check", action="store_true",
                        help="verify only; do not write docs/")
    parser.add_argument("--ignore-errors", action="store_true",
                        help="continue past failed sources and exit 0")
    parser.add_argument("--require-parquet", action="store_true",
                        help="fail if DuckDB is unavailable so canon.parquet is emitted")
    parser.add_argument("--prior-log", default=None,
                        help="restore and verify an existing v1/log URL or directory before appending")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)

    repo_root = os.path.abspath(args.repo_root)
    out_dir = os.path.abspath(args.out) if args.out else os.path.join(repo_root, "docs")

    try:
        binaric = Binaric(args.binaric)
    except CrawlError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2

    try:
        return crawl(repo_root, out_dir, binaric,
                     ignore_errors=args.ignore_errors,
                     check_only=args.check,
                     verbose=args.verbose,
                     require_parquet=args.require_parquet,
                     prior_log=args.prior_log)
    except CrawlError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
