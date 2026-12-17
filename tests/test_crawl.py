#!/usr/bin/env python3
"""Unit tests for the binaric-directory crawler.

The pure validation / chunking / index tests run with no network and no
``binaric`` binary. The end-to-end crawl tests use the committed offline
fixture (``tests/fixtures/mirror``) and are skipped when the ``binaric`` CLI
is not installed.
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import crawl  # noqa: E402  (the module under test)

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
AUTHOR_FP = "d569ef211c4d8a42515ecc736a0c7356df2aab6295f129e495bed5d1decac150"
CATALOG_FP = "31fd25d15eea224d4555822bf1ba92bb29f17f10f9cc017130b5f6226e7aec2a"
MIRROR_URL = "file://" + os.path.join(FIXTURES, "mirror")

HAVE_BINARIC = shutil.which("binaric") is not None


def fake_pubkey(seed_hex: str) -> dict:
    """A structurally valid (but not cryptographically real) pubkey dict."""
    return {
        "format": "binaric-pubkey-v1",
        "alg": "ml-dsa-87",
        "alg_id": 2,
        "pubkey_hex": seed_hex,
        "pubkey_sha256": hashlib.sha256(bytes.fromhex(seed_hex)).hexdigest(),
    }


def make_record(fp, name, seq, bundle_id=None, catalog_slug="test"):
    bid = bundle_id or hashlib.sha256(("%s/%s/%d" % (fp, name, seq)).encode()).hexdigest()
    return {
        "author_fp": fp,
        "name": name,
        "seq": seq,
        "bundle_id": bid,
        "bundle_sha256": hashlib.sha256(bid.encode()).hexdigest(),
        "record": {
            "format": "binaric-pkg-record/1",
            "name": name,
            "seq": seq,
            "bundle_id": bid,
            "license": "MIT",
            "summary": "test package",
            "copyright": ["Test"],
            "root_signatures": {},
            "effects": [],
            "entry_caps": [],
        },
        "catalog_slug": catalog_slug,
        "catalog_fp": CATALOG_FP,
        "snapshot_hash": "a" * 64,
        "mirror_url": "https://example.com/mirror",
    }


def write_sources_tree(root, meta_overrides=None):
    """Create a valid sources/<fp>/ tree for the offline fixture mirror."""
    author_dir = os.path.join(root, "sources", AUTHOR_FP)
    os.makedirs(author_dir)
    shutil.copy2(os.path.join(FIXTURES, "author.bpub.json"),
                 os.path.join(author_dir, "author.bpub.json"))
    shutil.copy2(os.path.join(FIXTURES, "catalog.bpub.json"),
                 os.path.join(author_dir, "demo-lib.catalog.bpub.json"))
    meta = {
        "schema_version": 1,
        "repo_slug": "demo-lib",
        "author_fp": AUTHOR_FP,
        "index_url": MIRROR_URL,
        "description": "Demo library fixture",
        "homepage": "https://example.com/demo-lib",
        "keywords": ["demo", "math"],
        "license_policy": {"allow": ["MIT"], "deny": ["GPL-3.0-only"]},
    }
    if meta_overrides:
        meta.update(meta_overrides)
    with open(os.path.join(author_dir, "demo-lib.json"), "w") as f:
        json.dump(meta, f)


class ValidationTests(unittest.TestCase):
    def test_validate_pubkey_valid(self):
        fp = crawl.validate_pubkey(
            crawl.read_json(os.path.join(FIXTURES, "author.bpub.json")), "ctx")
        self.assertEqual(fp, AUTHOR_FP)

    def test_validate_pubkey_sha_mismatch(self):
        bad = fake_pubkey("abcd")
        bad["pubkey_sha256"] = "0" * 64
        with self.assertRaises(crawl.CrawlError):
            crawl.validate_pubkey(bad, "ctx")

    def test_validate_pubkey_wrong_alg(self):
        bad = fake_pubkey("abcd")
        bad["alg"] = "ed25519"
        with self.assertRaises(crawl.CrawlError):
            crawl.validate_pubkey(bad, "ctx")

    def test_validate_source_meta_ok(self):
        meta = {
            "schema_version": 1, "repo_slug": "x", "author_fp": AUTHOR_FP,
            "index_url": "https://example.com/", "keywords": ["a"],
        }
        crawl.validate_source_meta(meta, "x", AUTHOR_FP, "ctx")

    def test_validate_source_meta_wrong_fp(self):
        meta = {
            "schema_version": 1, "repo_slug": "x",
            "author_fp": "0" * 64, "index_url": "https://example.com/",
        }
        with self.assertRaises(crawl.CrawlError):
            crawl.validate_source_meta(meta, "x", AUTHOR_FP, "ctx")

    def test_validate_source_meta_missing_index_url(self):
        meta = {"schema_version": 1, "repo_slug": "x", "author_fp": AUTHOR_FP}
        with self.assertRaises(crawl.CrawlError):
            crawl.validate_source_meta(meta, "x", AUTHOR_FP, "ctx")

    def test_validate_source_meta_bad_slug(self):
        meta = {
            "schema_version": 1, "repo_slug": "BAD SLUG!",
            "author_fp": AUTHOR_FP, "index_url": "https://example.com/",
        }
        with self.assertRaises(crawl.CrawlError):
            crawl.validate_source_meta(meta, "BAD SLUG!", AUTHOR_FP, "ctx")

    def test_license_allowed(self):
        self.assertTrue(crawl._license_allowed("MIT", {}))
        self.assertTrue(crawl._license_allowed("MIT", {"allow": ["MIT"]}))
        self.assertFalse(crawl._license_allowed("Apache-2.0", {"allow": ["MIT"]}))
        self.assertFalse(crawl._license_allowed("GPL-3.0-only", {"deny": ["GPL-3.0-only"]}))
        # deny wins over allow
        self.assertFalse(crawl._license_allowed(
            "MIT", {"allow": ["MIT"], "deny": ["MIT"]}))

    def test_enrichment_for(self):
        meta = {
            "description": "top", "homepage": "https://top", "keywords": ["a"],
            "packages": {"p": {"description": "pkg", "keywords": ["b"]}},
        }
        self.assertEqual(crawl.enrichment_for(meta, "other")["description"], "top")
        self.assertEqual(crawl.enrichment_for(meta, "p")["description"], "pkg")
        self.assertEqual(crawl.enrichment_for(meta, "p")["keywords"], ["b"])
        self.assertEqual(crawl.enrichment_for(meta, "p")["homepage"], "https://top")


class DiscoverTests(unittest.TestCase):
    def test_discover_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_sources_tree(tmp)
            srcs = crawl.discover_sources(tmp)
            self.assertEqual(len(srcs), 1)
            s = srcs[0]
            self.assertEqual(s["author_fp"], AUTHOR_FP)
            self.assertEqual(s["repo_slug"], "demo-lib")
            self.assertEqual(s["catalog_fp"], CATALOG_FP)

    def test_discover_sources_fp_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_sources_tree(tmp)
            # Corrupt the committed author pubkey fingerprint.
            path = os.path.join(tmp, "sources", AUTHOR_FP, "author.bpub.json")
            obj = crawl.read_json(path)
            obj["pubkey_sha256"] = "0" * 64
            with open(path, "w") as f:
                json.dump(obj, f)
            with self.assertRaises(crawl.CrawlError):
                crawl.discover_sources(tmp)


class LogChunkingTests(unittest.TestCase):
    def _records(self, n, name="pkg"):
        return [make_record(AUTHOR_FP, name, i) for i in range(1, n + 1)]

    def test_empty_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            head = crawl.build_log(tmp, [], "T")
            self.assertEqual(head["total_records"], 0)
            self.assertEqual(head["chunks"], [])
            self.assertTrue(os.path.isfile(os.path.join(tmp, "head.json")))

    def test_chunk_sizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            head = crawl.build_log(tmp, self._records(250), "T")
            sizes = [c["lines"] for c in head["chunks"]]
            self.assertEqual(sizes, [100, 100, 50])
            self.assertEqual(head["total_records"], 250)
            self.assertTrue(head["chunks"][0]["sealed"])
            self.assertTrue(head["chunks"][1]["sealed"])
            self.assertFalse(head["chunks"][2]["sealed"])

    def test_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawl.build_log(tmp, self._records(120), "T")
            first = [c["sha256"] for c in crawl.read_json(os.path.join(tmp, "head.json"))["chunks"]]
            crawl.build_log(tmp, self._records(120), "T")
            second = [c["sha256"] for c in crawl.read_json(os.path.join(tmp, "head.json"))["chunks"]]
            self.assertEqual(first, second)

    def test_append_preserves_sealed_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawl.build_log(tmp, self._records(150), "T")
            head1 = crawl.read_json(os.path.join(tmp, "head.json"))
            sealed_before = [c["sha256"] for c in head1["chunks"] if c["sealed"]]

            # Add 10 more records (seq 151..160).
            more = [make_record(AUTHOR_FP, "pkg", i) for i in range(151, 161)]
            crawl.build_log(tmp, self._records(150) + more, "T2")
            head2 = crawl.read_json(os.path.join(tmp, "head.json"))

            self.assertEqual(head2["total_records"], 160)
            sealed_after = [c["sha256"] for c in head2["chunks"] if c["sealed"]]
            self.assertEqual(sealed_before, sealed_after)
            # Tail grew from 50 -> 60 lines.
            self.assertEqual(head2["chunks"][-1]["lines"], 60)

    def test_dedup_by_author_name_seq(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = make_record(AUTHOR_FP, "pkg", 1)
            crawl.build_log(tmp, [r, r, r], "T")
            head = crawl.read_json(os.path.join(tmp, "head.json"))
            self.assertEqual(head["total_records"], 1)


class IndexGenerationTests(unittest.TestCase):
    def test_build_docs_shards_and_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            out = os.path.join(tmp, "docs")
            # A minimal valid sources tree for enrichment (fake pubkeys).
            seed = "00"
            pub = fake_pubkey(seed)
            fp = pub["pubkey_sha256"]
            author_dir = os.path.join(repo, "sources", fp)
            os.makedirs(author_dir)
            with open(os.path.join(author_dir, "author.bpub.json"), "w") as f:
                json.dump(pub, f)
            cat = fake_pubkey("01")
            with open(os.path.join(author_dir, "lib.catalog.bpub.json"), "w") as f:
                json.dump(cat, f)
            with open(os.path.join(author_dir, "lib.json"), "w") as f:
                json.dump({
                    "schema_version": 1, "repo_slug": "lib", "author_fp": fp,
                    "index_url": "https://example.com/mirror",
                    "description": "desc", "keywords": ["k"],
                }, f)

            recs = [
                make_record(fp, "lib", 1, catalog_slug="lib"),
                make_record(fp, "lib", 2, catalog_slug="lib"),
                make_record(fp, "other", 1, catalog_slug="lib"),
            ]
            report = {"sources_checked": 1, "sources_verified": 1,
                      "sources_failed": [], "records_verified": 3}
            index = crawl.build_docs(repo, out, recs, report, "T")

            self.assertEqual(index["package_count"], 2)
            names = {p["name"] for p in index["packages"]}
            self.assertEqual(names, {"lib", "other"})
            lib = next(p for p in index["packages"] if p["name"] == "lib")
            self.assertEqual(lib["latest_seq"], 2)
            self.assertEqual(lib["description"], "desc")

            shard_path = os.path.join(out, "v1", "packages", fp[:2], fp, "lib.json")
            shard = crawl.read_json(shard_path)
            self.assertEqual([v["seq"] for v in shard["versions"]], [1, 2])

            self.assertTrue(os.path.isfile(os.path.join(out, ".nojekyll")))
            self.assertTrue(os.path.isfile(os.path.join(out, "v1", "log", "head.json")))


@unittest.skipUnless(HAVE_BINARIC, "binaric CLI not installed")
class EndToEndCrawlTests(unittest.TestCase):
    def test_full_crawl(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_sources_tree(tmp)
            out = os.path.join(tmp, "docs")
            b = crawl.Binaric()
            code = crawl.crawl(tmp, out, b)
            self.assertEqual(code, 0)

            index = crawl.read_json(os.path.join(out, "v1", "index.json"))
            self.assertEqual(index["package_count"], 1)
            pkg = index["packages"][0]
            self.assertEqual(pkg["name"], "demo-lib")
            self.assertEqual(pkg["author_fp"], AUTHOR_FP)
            self.assertEqual(pkg["latest_seq"], 2)
            self.assertEqual(set(pkg["roots"]), {"double", "triple", "add"})
            self.assertEqual(pkg["license"], "MIT")

            head = crawl.read_json(os.path.join(out, "v1", "log", "head.json"))
            self.assertEqual(head["total_records"], 2)

            shard = crawl.read_json(os.path.join(
                out, "v1", "packages", AUTHOR_FP[:2], AUTHOR_FP, "demo-lib.json"))
            self.assertEqual([v["seq"] for v in shard["versions"]], [1, 2])

    def test_wrong_catalog_trust_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_sources_tree(tmp)
            # Point catalog trust at the *author* key -> catalog sig must fail.
            author_dir = os.path.join(tmp, "sources", AUTHOR_FP)
            shutil.copy2(os.path.join(FIXTURES, "author.bpub.json"),
                         os.path.join(author_dir, "demo-lib.catalog.bpub.json"))
            b = crawl.Binaric()
            with self.assertRaises(crawl.CrawlError):
                crawl.crawl_source(crawl.discover_sources(tmp)[0], b,
                                   tempfile.mkdtemp())

    def test_wrong_author_fp_metadata_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_sources_tree(tmp, {"author_fp": "0" * 64})
            with self.assertRaises(crawl.CrawlError):
                crawl.discover_sources(tmp)


class FetchTests(unittest.TestCase):
    def test_fetch_file_url(self):
        data = crawl.fetch_bytes(
            "file://" + os.path.join(FIXTURES, "mirror", "catalog", "head.json"))
        obj = json.loads(data)
        self.assertEqual(obj["format"], "binaric-pkg-head/1")
        self.assertEqual(obj["record_count"], 2)

    def test_join_url(self):
        self.assertEqual(
            crawl.join_url("https://x.test/mirror/", "catalog", "head.json"),
            "https://x.test/mirror/catalog/head.json")
        self.assertEqual(
            crawl.join_url("file:///a/b", "catalog", "head.json"),
            "file:///a/b/catalog/head.json")


if __name__ == "__main__":
    unittest.main(verbosity=2)
