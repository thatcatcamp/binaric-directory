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
try:
    import duckdb as _duckdb  # noqa: F401
    HAVE_DUCKDB = True
except ImportError:
    HAVE_DUCKDB = False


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

    def test_sealed_chunk_byte_immutable_with_earlier_author(self):
        with tempfile.TemporaryDirectory() as tmp:
            late_fp = "f" * 64
            early_fp = "0" * 64
            first = [make_record(late_fp, "late", i) for i in range(1, 101)]
            head1 = crawl.build_log(tmp, first, "T1")
            self.assertEqual(len(head1["chunks"]), 1)
            self.assertTrue(head1["chunks"][0]["sealed"])

            chunk0 = os.path.join(tmp, "000000.jsonl")
            with open(chunk0, "rb") as f:
                raw_before = f.read()
            stat_before = os.stat(chunk0)

            earlier = [make_record(early_fp, "early", i) for i in range(1, 6)]
            head2 = crawl.build_log(tmp, earlier + first, "T2")
            self.assertEqual(head2["total_records"], 105)
            self.assertEqual(len(head2["chunks"]), 2)
            self.assertEqual(head2["chunks"][0]["sha256"], head1["chunks"][0]["sha256"])

            with open(chunk0, "rb") as f:
                raw_after = f.read()
            stat_after = os.stat(chunk0)
            self.assertEqual(raw_before, raw_after)
            self.assertEqual(stat_before.st_mtime_ns, stat_after.st_mtime_ns)
            self.assertEqual(stat_before.st_ino, stat_after.st_ino)

            with open(os.path.join(tmp, "000001.jsonl"), "r", encoding="utf-8") as f:
                tail = [json.loads(line) for line in f if line.strip()]
            self.assertEqual([e["log_seq"] for e in tail], [100, 101, 102, 103, 104])
            self.assertTrue(all(e["author_fp"] == early_fp for e in tail))

    def test_existing_log_corrupt_sha_and_missing_chunk_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawl.build_log(tmp, self._records(120), "T1")
            chunk0 = os.path.join(tmp, "000000.jsonl")
            with open(chunk0, "ab") as f:
                f.write(b" ")
            with self.assertRaises(crawl.CrawlError):
                crawl.build_log(tmp, self._records(120), "T2")

        with tempfile.TemporaryDirectory() as tmp:
            crawl.build_log(tmp, self._records(120), "T1")
            os.remove(os.path.join(tmp, "000000.jsonl"))
            with self.assertRaises(crawl.CrawlError):
                crawl.build_log(tmp, self._records(120), "T2")

    def test_restore_prior_log_roundtrip_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            dst_url = os.path.join(tmp, "dst_url")
            dst_path = os.path.join(tmp, "dst_path")
            empty = os.path.join(tmp, "empty")
            os.makedirs(empty)

            # Missing head.json bootstraps cleanly (returns False).
            self.assertFalse(crawl.restore_prior_log(empty, dst_path))

            crawl.build_log(src, self._records(105), "T1")
            self.assertTrue(crawl.restore_prior_log("file://" + src, dst_url))
            self.assertTrue(crawl.restore_prior_log(src, dst_path))

            more = [make_record(AUTHOR_FP, "pkg", i) for i in range(106, 111)]
            head = crawl.build_log(dst_url, more, "T2")
            self.assertEqual(head["total_records"], 110)

            # Tampered chunk sha256 fails closed.
            bad_sha = os.path.join(tmp, "bad_sha")
            shutil.copytree(src, bad_sha)
            with open(os.path.join(bad_sha, "000000.jsonl"), "ab") as f:
                f.write(b"\n")
            with self.assertRaises(crawl.CrawlError):
                crawl.restore_prior_log(bad_sha, os.path.join(tmp, "out1"))

            # Path-traversal chunk name fails closed.
            bad_name = os.path.join(tmp, "bad_name")
            shutil.copytree(src, bad_name)
            bad_head = crawl.read_json(os.path.join(bad_name, "head.json"))
            bad_head["chunks"][0]["file"] = "../evil.jsonl"
            crawl.write_json(os.path.join(bad_name, "head.json"), bad_head)
            with self.assertRaises(crawl.CrawlError):
                crawl.restore_prior_log(bad_name, os.path.join(tmp, "out2"))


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


class CanonArtifactTests(unittest.TestCase):
    def _build_fixture(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        repo = os.path.join(tmp, "repo")
        out = os.path.join(tmp, "docs")

        author = fake_pubkey("aa")
        fp = author["pubkey_sha256"]
        cat = fake_pubkey("bb")
        author_dir = os.path.join(repo, "sources", fp)
        os.makedirs(author_dir)
        with open(os.path.join(author_dir, "author.bpub.json"), "w") as f:
            json.dump(author, f)
        with open(os.path.join(author_dir, "lib.catalog.bpub.json"), "w") as f:
            json.dump(cat, f)
        with open(os.path.join(author_dir, "lib.json"), "w") as f:
            json.dump({
                "schema_version": 1, "repo_slug": "lib", "author_fp": fp,
                "index_url": "https://example.com/mirror",
                "description": "Demo library", "keywords": ["demo", "math"],
            }, f)

        r1 = make_record(fp, "lib", 1, catalog_slug="lib")
        r1["record"]["summary"] = "Line1\twith tab\nnewline"
        r1["record"]["entry_caps"] = ["key:hmac_sha256", "args", "key:hmac_sha256"]
        r1["record"]["effects"] = ["io", "crypto", "io"]
        r1["record"]["root_hashes"] = {
            "z_cell": "1" * 64,
            "a_pure": "2" * 64,
        }
        r1["record"]["root_signatures"] = {
            "z_cell": {
                "args": ["bytes", "i64"],
                "results": ["bool", "bytes"],
                "declared_effects": ["crypto", "clock"],
                "derived_effects": ["crypto", "clock", "crypto"],
                "entry_caps": ["key:hmac_sha256", "key:hmac_sha256"],
            },
            "a_pure": {
                "args": ["str"],
                "results": ["bool"],
                "declared_effects": [],
                "derived_effects": [],
                "entry_caps": [],
            },
        }
        r2 = make_record(fp, "other", 2, catalog_slug="lib")
        r2["record"]["summary"] = "Other package"
        r2["record"]["entry_caps"] = ["args", "args"]
        r2["record"]["effects"] = ["io"]
        r2["record"]["root_hashes"] = {
            "b_cell": "3" * 64,
        }
        r2["record"]["root_signatures"] = {
            "b_cell": {
                "args": ["i64"],
                "results": ["i64"],
                "declared_effects": ["io"],
                "derived_effects": ["io"],
                "entry_caps": ["args", "args"],
            },
        }
        report = {"sources_checked": 1, "sources_verified": 1,
                  "sources_failed": [], "records_verified": 2}
        index = crawl.build_docs(repo, out, [r1, r2], report, "T")
        return repo, out, fp, index

    def test_cells_keys_tsv_llms(self):
        repo, out, fp, index = self._build_fixture()

        # Trust anchors copied verbatim into v1/keys/.
        for name, src_name in [
            ("author.bpub.json", "author.bpub.json"),
            ("lib.catalog.bpub.json", "lib.catalog.bpub.json"),
        ]:
            with open(os.path.join(repo, "sources", fp, src_name), "rb") as f:
                expected = f.read()
            with open(os.path.join(out, "v1", "keys", fp, name), "rb") as f:
                self.assertEqual(f.read(), expected)

        cells_doc = crawl.read_json(os.path.join(out, "v1", "cells.json"))
        self.assertEqual(cells_doc["format"], "binaric-directory-cells/1")
        self.assertEqual(cells_doc["cell_count"], 3)
        cells = cells_doc["cells"]
        self.assertEqual(
            [(c["package"], c["cell"]) for c in cells],
            [("lib", "a_pure"), ("lib", "z_cell"), ("other", "b_cell")],
        )
        pure = cells[0]
        self.assertEqual(pure["core_hash"], "2" * 64)
        self.assertEqual(pure["signature"], "(str) -> (bool)")
        self.assertTrue(pure["is_pure"])
        self.assertEqual(pure["effects"], [])
        self.assertEqual(pure["entry_caps"], [])
        self.assertEqual(pure["author_key_url"], "v1/keys/%s/author.bpub.json" % fp)
        self.assertEqual(pure["catalog_key_url"], "v1/keys/%s/lib.catalog.bpub.json" % fp)
        self.assertEqual(pure["keywords"], ["demo", "math"])

        z = cells[1]
        self.assertEqual(z["core_hash"], "1" * 64)
        self.assertEqual(z["signature"], "(bytes, i64) -> (bool, bytes)")
        self.assertFalse(z["is_pure"])
        self.assertEqual(z["effects"], ["clock", "crypto"])
        self.assertEqual(z["entry_caps"], ["key:hmac_sha256"])
        self.assertEqual(cells[2]["core_hash"], "3" * 64)

        lib = next(p for p in index["packages"] if p["name"] == "lib")
        self.assertEqual(lib["entry_caps"], ["args", "key:hmac_sha256"])

        with open(os.path.join(out, "v1", "cells.tsv"), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], "\t".join(crawl.CELLS_TSV_COLUMNS))
        self.assertEqual(lines[0], (
            "package\tcell\tsignature\teffects\tlicense\tmirror_url\t"
            "catalog_key_url\tauthor_key_url\tsummary"
        ))
        self.assertEqual(len(lines), 4)
        rows = [line.split("\t") for line in lines[1:]]
        self.assertTrue(all(len(row) == 9 for row in rows))
        self.assertEqual(rows[0][0], "lib")
        self.assertEqual(rows[0][1], "a_pure")
        self.assertEqual(rows[0][3], "pure")
        self.assertEqual(rows[0][8], "Line1\\twith tab\\nnewline")
        self.assertEqual(rows[1][3], "clock,crypto")
        self.assertEqual(rows[2][3], "io")

        with open(os.path.join(out, "llms.txt"), "rb") as f:
            llms_bytes = f.read()
        self.assertLessEqual(len(llms_bytes), 2048)
        llms = llms_bytes.decode("utf-8")
        for needle in (
            "v1/cells.tsv", "v1/cells.json", "v1/canon.parquet", "v1/index.json",
            "v1/keys/", "read_parquet('https://thatcatcamp.github.io/binaric-directory/v1/canon.parquet')",
            "curl -fsSL", "binaric pkg get", "--namespace <ns>", "(call @<ns>/<cell>",
        ):
            self.assertIn(needle, llms)

    @unittest.skipUnless(HAVE_DUCKDB, "duckdb not installed")
    def test_canon_parquet_schema_and_rows(self):
        import duckdb
        _repo, out, _fp, _index = self._build_fixture()
        path = os.path.join(out, "v1", "canon.parquet")
        self.assertTrue(os.path.isfile(path))
        qpath = path.replace("'", "''")
        con = duckdb.connect()
        try:
            described = con.execute(
                "DESCRIBE SELECT * FROM read_parquet('%s')" % qpath
            ).fetchall()
            types = {row[0]: row[1] for row in described}
            expected = {
                "cell": "VARCHAR", "package": "VARCHAR", "seq": "BIGINT",
                "author_fp": "VARCHAR", "bundle_id": "VARCHAR",
                "core_hash": "VARCHAR",
                "license": "VARCHAR", "summary": "VARCHAR",
                "keywords": "VARCHAR[]", "args": "VARCHAR[]",
                "results": "VARCHAR[]", "signature": "VARCHAR",
                "effects": "VARCHAR[]", "is_pure": "BOOLEAN",
                "entry_caps": "VARCHAR[]", "mirror_url": "VARCHAR",
                "catalog_slug": "VARCHAR", "catalog_fp": "VARCHAR",
                "author_key_url": "VARCHAR", "catalog_key_url": "VARCHAR",
                "graph_url": "VARCHAR",
            }
            for col, typ in expected.items():
                self.assertEqual(types.get(col), typ, col)
            count = con.execute(
                "SELECT COUNT(*) FROM read_parquet('%s')" % qpath
            ).fetchone()[0]
            self.assertEqual(count, 3)
            hashes = con.execute(
                "SELECT cell, core_hash FROM read_parquet('%s') ORDER BY cell" % qpath
            ).fetchall()
            self.assertEqual(
                hashes,
                [("a_pure", "2" * 64), ("b_cell", "3" * 64), ("z_cell", "1" * 64)],
            )
            pure_cells = con.execute(
                "SELECT cell FROM read_parquet('%s') WHERE is_pure ORDER BY cell" % qpath
            ).fetchall()
            self.assertEqual([r[0] for r in pure_cells], ["a_pure"])
            z = con.execute(
                "SELECT effects, entry_caps, args FROM read_parquet('%s') WHERE cell = 'z_cell'" % qpath
            ).fetchone()
            self.assertEqual(z[0], ["clock", "crypto"])
            self.assertEqual(z[1], ["key:hmac_sha256"])
            self.assertEqual(z[2], ["bytes", "i64"])
        finally:
            con.close()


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

            cells_doc = crawl.read_json(os.path.join(out, "v1", "cells.json"))
            by_cell = {c["cell"]: c for c in cells_doc["cells"]}
            self.assertEqual(set(by_cell), {"double", "triple", "add"})
            for name, cell in by_cell.items():
                self.assertRegex(cell.get("core_hash") or "", r"^[0-9a-f]{64}$", name)

            help_out = b.run("--help").stdout
            if "canon" in help_out:
                cache_dir = os.path.join(tmp, "canon-cache")
                sync_proc = b.run(
                    "canon", "sync", "--directory", "file://" + out, "--cache", cache_dir
                )
                self.assertEqual(sync_proc.returncode, 0, sync_proc.stderr + sync_proc.stdout)
                search_proc = b.run("canon", "search", "--cache", cache_dir, "--json")
                self.assertEqual(search_proc.returncode, 0, search_proc.stderr + search_proc.stdout)
                payload = json.loads(search_proc.stdout)
                matches = payload["matches"] if isinstance(payload, dict) else payload
                found = {m["cell"]: m for m in matches}
                self.assertEqual(set(found), {"double", "triple", "add"})
                for name, expected_cell in by_cell.items():
                    self.assertEqual(found[name]["core_hash"], expected_cell["core_hash"])
                    self.assertEqual(found[name]["advisory_status"], "clean")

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
