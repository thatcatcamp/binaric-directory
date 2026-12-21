/* binaric-directory cell-level Canon search portal (static, no build step). */
(function () {
  "use strict";

  var CELLS_URL = "v1/cells.json";
  var INDEX_URL = "v1/index.json";

  var state = {
    cells: [],
    packages: [],
    loaded: false,
    tab: "cells",
    query: "",
    effectMode: "all",
    license: "",
    effects: new Set()
  };

  var $ = function (sel) { return document.querySelector(sel); };
  var resultsEl = $("#results");
  var statusEl = $("#status");
  var countEl = $("#count");
  var searchEl = $("#search");
  var licenseEl = $("#license-filter");
  var pillsEl = $("#effect-pills");

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fpShort(fp) {
    return fp ? fp.slice(0, 12) + "…" : "";
  }

  function absUrl(rel) {
    try { return new URL(rel, document.baseURI).href; }
    catch (e) { return rel; }
  }

  function sqlQuote(s) {
    return String(s == null ? "" : s).replace(/'/g, "''");
  }

  function status(msg) {
    if (!msg) { statusEl.hidden = true; statusEl.textContent = ""; return; }
    statusEl.hidden = false;
    statusEl.textContent = msg;
  }

  // Render the crawl verification report: a badge per source mirror, plus the
  // underlying error for any source that failed verification last crawl.
  function crawlStatusHtml(crawl) {
    if (!crawl) return "";
    var failed = crawl.sources_failed || [];
    var catalogs = crawl.catalogs || [];

    var rows = catalogs.map(function (c) {
      return (
        '<li class="crawl-item">' +
          '<span class="badge badge-ok">verified</span>' +
          '<a class="crawl-source" href="' + esc(c.mirror_url || "") + '" target="_blank" rel="noopener">' + esc(c.repo_slug) + "</a>" +
          '<span class="crawl-meta">' + esc(c.record_count) + " record" + (c.record_count === 1 ? "" : "s") + " · " + esc(fpShort(c.author_fp)) + "</span>" +
        "</li>"
      );
    }).join("");

    rows += failed.map(function (f) {
      return (
        '<li class="crawl-item crawl-item-fail">' +
          '<span class="badge badge-fail">failed verification</span>' +
          '<code class="crawl-source">' + esc(f.source) + "</code>" +
          '<span class="crawl-error" title="' + esc(f.error) + '">' + esc(f.error) + "</span>" +
        "</li>"
      );
    }).join("");

    var summary = failed.length
      ? "Warning: " + failed.length + " source(s) failed verification last crawl."
      : "All " + (crawl.sources_verified || catalogs.length) + " source(s) verified.";

    return (
      '<details class="crawl-report"' + (failed.length ? " open" : "") + ">" +
        "<summary>" + esc(summary) + "</summary>" +
        '<ul class="crawl-list">' + rows + "</ul>" +
      "</details>"
    );
  }

  function parseQuery(q) {
    var tokens = [];
    String(q || "").trim().split(/\s+/).filter(Boolean).forEach(function (raw) {
      var lower = raw.toLowerCase();
      if (lower === "pure") { tokens.push({ kind: "pure" }); return; }
      var idx = lower.indexOf(":");
      if (idx > 0) {
        var key = lower.slice(0, idx);
        var val = lower.slice(idx + 1);
        if (val && ["pkg", "effect", "cap", "license", "in", "out"].indexOf(key) !== -1) {
          tokens.push({ kind: "filter", key: key, val: val });
          return;
        }
      }
      tokens.push({ kind: "word", val: lower });
    });
    return tokens;
  }

  function packageEffects(pkg) {
    var seen = {};
    (pkg.effects || []).forEach(function (e) { seen[e] = true; });
    return Object.keys(seen).sort();
  }

  function passesEffectFilters(effects, isPure) {
    if (state.effectMode === "pure" && !isPure) return false;
    if (state.effectMode === "effectful" && isPure) return false;
    if (state.effects.size) {
      var lowered = effects.map(function (e) { return e.toLowerCase(); });
      var ok = true;
      state.effects.forEach(function (e) {
        if (lowered.indexOf(e) === -1) ok = false;
      });
      if (!ok) return false;
    }
    return true;
  }

  function cellMatches(cell, tokens) {
    if (!passesEffectFilters(cell.effects || [], !!cell.is_pure)) return false;
    if (state.license && String(cell.license || "").toLowerCase() !== state.license.toLowerCase()) return false;

    for (var i = 0; i < tokens.length; i++) {
      var t = tokens[i];
      if (t.kind === "pure") {
        if (!cell.is_pure) return false;
        continue;
      }
      if (t.kind === "word") {
        var hay = [
          cell.cell, cell.package, cell.summary,
          (cell.keywords || []).join(" "), cell.signature, cell.license
        ].join(" ").toLowerCase();
        if (hay.indexOf(t.val) === -1) return false;
        continue;
      }
      if (t.key === "pkg") {
        if ((cell.package || "").toLowerCase().indexOf(t.val) === -1) return false;
      } else if (t.key === "effect") {
        if (!(cell.effects || []).some(function (e) { return e.toLowerCase() === t.val; })) return false;
      } else if (t.key === "cap") {
        if (!(cell.entry_caps || []).some(function (c) { return c.toLowerCase().indexOf(t.val) !== -1; })) return false;
      } else if (t.key === "license") {
        if ((cell.license || "").toLowerCase().indexOf(t.val) === -1) return false;
      } else if (t.key === "in") {
        if ((cell.args || []).join(",").toLowerCase().indexOf(t.val) === -1) return false;
      } else if (t.key === "out") {
        if ((cell.results || []).join(",").toLowerCase().indexOf(t.val) === -1) return false;
      }
    }
    return true;
  }

  function packageMatches(pkg, tokens) {
    var effects = packageEffects(pkg);
    var isPure = effects.length === 0;
    if (!passesEffectFilters(effects, isPure)) return false;
    if (state.license && String(pkg.license || "").toLowerCase() !== state.license.toLowerCase()) return false;

    var roots = pkg.roots || {};
    for (var i = 0; i < tokens.length; i++) {
      var t = tokens[i];
      if (t.kind === "pure") {
        if (!isPure) return false;
        continue;
      }
      if (t.kind === "word") {
        var hay = [
          pkg.name, pkg.summary, pkg.description, pkg.author_fp, pkg.license,
          (pkg.keywords || []).join(" "), Object.keys(roots).join(" "),
          (pkg.copyright || []).join(" ")
        ].join(" ").toLowerCase();
        if (hay.indexOf(t.val) === -1) return false;
        continue;
      }
      if (t.key === "pkg") {
        if ((pkg.name || "").toLowerCase().indexOf(t.val) === -1) return false;
      } else if (t.key === "effect") {
        if (!effects.some(function (e) { return e.toLowerCase() === t.val; })) return false;
      } else if (t.key === "cap") {
        if (!(pkg.entry_caps || []).some(function (c) { return c.toLowerCase().indexOf(t.val) !== -1; })) return false;
      } else if (t.key === "license") {
        if ((pkg.license || "").toLowerCase().indexOf(t.val) === -1) return false;
      } else if (t.key === "in" || t.key === "out") {
        var field = t.key === "in" ? "args" : "results";
        var matched = Object.keys(roots).some(function (r) {
          var sig = roots[r] || {};
          return (sig[field] || []).join(",").toLowerCase().indexOf(t.val) !== -1;
        });
        if (!matched) return false;
      }
    }
    return true;
  }

  function viewerUrl(item) {
    if (!item.graph_url) return null;
    return "topos/index.html?graph=" + encodeURIComponent("../" + item.graph_url);
  }

  function cellCardHtml(cell) {
    var chips = [];
    if (cell.is_pure) {
      chips.push('<span class="chip pure">pure</span>');
    } else {
      (cell.effects || []).forEach(function (e) {
        chips.push('<span class="chip effect">' + esc(e) + "</span>");
      });
    }
    chips.push('<span class="chip license">' + esc(cell.license || "?") + "</span>");
    if (cell.entry_caps && cell.entry_caps.length) {
      chips.push('<span class="chip cap">' + esc(cell.entry_caps.join(", ")) + "</span>");
    }
    if (viewerUrl(cell)) {
      chips.push('<a class="chip view-link" href="' + esc(viewerUrl(cell)) + '" target="_blank" rel="noopener" title="Open graph in Topos">view ▸</a>');
    }
    return (
      '<article class="card cell-card" data-kind="cell" data-author="' + esc(cell.author_fp) + '" data-package="' + esc(cell.package) + '" data-cell="' + esc(cell.cell) + '">' +
        '<div class="card-head">' +
          '<span class="cell-path"><span class="pkg-part">' + esc(cell.package) + '</span><span class="sep"> / </span><span class="cell-name">' + esc(cell.cell) + "</span></span>" +
          '<span class="card-version">@' + esc(cell.seq) + "</span>" +
        "</div>" +
        '<div class="cell-sig"><code>' + esc(cell.signature) + "</code></div>" +
        (cell.summary ? '<div class="card-summary">' + esc(cell.summary) + "</div>" : "") +
        '<div class="card-meta">' + chips.join("") + "</div>" +
      "</article>"
    );
  }

  function packageCardHtml(pkg) {
    var chips = [];
    var effects = packageEffects(pkg);
    if (!effects.length) {
      chips.push('<span class="chip pure">pure</span>');
    } else {
      effects.forEach(function (e) { chips.push('<span class="chip effect">' + esc(e) + "</span>"); });
    }
    chips.push('<span class="chip license">' + esc(pkg.license || "?") + "</span>");
    chips.push('<span class="chip">' + (pkg.version_count || 1) + " version" + (pkg.version_count === 1 ? "" : "s") + "</span>");
    var roots = Object.keys(pkg.roots || {});
    var rootPreview = roots.length
      ? (roots.length <= 6 ? roots.join(", ") : roots.slice(0, 6).join(", ") + " +" + (roots.length - 6) + " more")
      : "(no roots)";
    chips.push('<span class="chip">' + esc(rootPreview) + "</span>");
    chips.push('<span class="chip fp" title="' + esc(pkg.author_fp) + '">' + esc(fpShort(pkg.author_fp)) + "</span>");
    if (viewerUrl(pkg)) {
      chips.push('<a class="chip view-link" href="' + esc(viewerUrl(pkg)) + '" target="_blank" rel="noopener" title="Open graph in Topos">view ▸</a>');
    }
    return (
      '<article class="card" data-kind="package" data-author="' + esc(pkg.author_fp) + '" data-name="' + esc(pkg.name) + '">' +
        '<div class="card-head">' +
          '<span class="card-name">' + esc(pkg.name) + "</span>" +
          '<span class="card-version">@' + esc(pkg.latest_seq) + "</span>" +
        "</div>" +
        '<div class="card-summary">' + esc(pkg.summary || pkg.description || "") + "</div>" +
        '<div class="card-meta">' + chips.join("") + "</div>" +
      "</article>"
    );
  }

  function render() {
    var tokens = parseQuery(state.query);
    var visible;
    var total;
    if (state.tab === "cells") {
      visible = state.cells.filter(function (c) { return cellMatches(c, tokens); });
      total = state.cells.length;
    } else {
      visible = state.packages.filter(function (p) { return packageMatches(p, tokens); });
      total = state.packages.length;
    }

    if (!state.loaded) {
      resultsEl.innerHTML = '<div class="empty">Loading directory Canon…</div>';
      countEl.textContent = "";
      return;
    }
    if (!visible.length) {
      resultsEl.innerHTML = '<div class="empty">No ' +
        (state.tab === "cells" ? "cells" : "packages") + " match your search.</div>";
    } else if (state.tab === "cells") {
      resultsEl.innerHTML = visible.map(cellCardHtml).join("");
    } else {
      resultsEl.innerHTML = visible.map(packageCardHtml).join("");
    }
    countEl.textContent = visible.length + " / " + total + " " + (state.tab === "cells" ? "cells" : "packages");
  }

  function buildLicenseOptions() {
    var seen = {};
    state.cells.forEach(function (c) { if (c.license) seen[c.license] = true; });
    state.packages.forEach(function (p) { if (p.license) seen[p.license] = true; });
    var licenses = Object.keys(seen).sort();
    licenseEl.innerHTML = '<option value="">All licenses</option>' +
      licenses.map(function (l) { return '<option value="' + esc(l) + '">' + esc(l) + "</option>"; }).join("");
  }

  function buildEffectPills() {
    var seen = {};
    state.cells.forEach(function (c) {
      (c.effects || []).forEach(function (e) { seen[e] = true; });
    });
    state.packages.forEach(function (p) {
      (p.effects || []).forEach(function (e) { seen[e] = true; });
    });
    var effects = Object.keys(seen).sort();
    pillsEl.innerHTML = effects.map(function (e) {
      return '<button type="button" class="pill" data-effect="' + esc(e) + '" aria-pressed="false">' + esc(e) + "</button>";
    }).join("");
  }

  function packageInstallRef(item) {
    var name = item.package || item.name || "";
    var seq = item.seq || item.latest_seq || 1;
    var authorKey = item.author_key_url ||
      ("v1/keys/" + item.author_fp + "/author.bpub.json");
    var catalogSlug = item.catalog_slug || "catalog";
    var catalogKey = item.catalog_key_url ||
      ("v1/keys/" + item.author_fp + "/" + catalogSlug + ".catalog.bpub.json");
    return {
      name: name,
      seq: seq,
      authorKey: absUrl(authorKey),
      catalogKey: absUrl(catalogKey),
      mirror: item.mirror_url || ""
    };
  }

  function installCommands(item) {
    var ref = packageInstallRef(item);
    return [
      'curl -fsSL "' + ref.authorKey + '" -o author.bpub.json',
      'curl -fsSL "' + ref.catalogKey + '" -o catalog.bpub.json',
      'binaric pkg get ' + item.author_fp + "/" + ref.name + "@" + ref.seq +
        ' --index "' + ref.mirror + '"' +
        ' --trust author.bpub.json --catalog-trust catalog.bpub.json --namespace <ns>'
    ].join("\n");
  }

  function duckdbQuery(item, cellName) {
    var url = absUrl("v1/canon.parquet");
    var pkgName = item.package || item.name || "";
    var where = "package = '" + sqlQuote(pkgName) + "'";
    if (cellName) where += " AND cell = '" + sqlQuote(cellName) + "'";
    return "SELECT package, cell, signature, args, results, effects\n" +
      "FROM read_parquet('" + sqlQuote(url) + "')\n" +
      "WHERE " + where + ";";
  }

  function rootSigHtml(roots) {
    if (!roots || !Object.keys(roots).length) return '<span class="dim">none</span>';
    var out = [];
    Object.keys(roots).sort().forEach(function (name) {
      var sig = roots[name] || {};
      out.push(
        "<details class='roots'><summary>" + esc(name) + "</summary><pre>" +
        esc(JSON.stringify(sig, null, 2)) + "</pre></details>"
      );
    });
    return out.join("");
  }

  function versionListHtml(versions) {
    return versions.map(function (v) {
      return (
        '<div class="version-item">' +
          '<span class="seq">@' + esc(v.seq) + "</span>" +
          '<span class="bid" title="' + esc(v.bundle_id) + '">' + esc(v.bundle_id) + "</span>" +
        "</div>"
      );
    }).join("");
  }

  function copyButtonHtml(targetId, label) {
    return '<button class="copy-btn" data-copy-target="' + esc(targetId) + '">' + esc(label || "Copy") + "</button>";
  }

  function wireCopyButtons() {
    document.querySelectorAll(".copy-btn[data-copy-target]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var target = document.getElementById(btn.getAttribute("data-copy-target"));
        if (!target) return;
        var text = target.textContent;
        var done = function () {
          var old = btn.textContent;
          btn.textContent = "Copied!";
          setTimeout(function () { btn.textContent = old; }, 1200);
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(done);
        } else {
          done();
        }
      });
    });
  }

  function detailRow(key, valueHtml) {
    return '<div><span class="k">' + esc(key) + '</span><span class="v">' + valueHtml + "</span></div>";
  }

  function openCellDetails(authorFp, pack, cellName) {
    var cell = state.cells.find(function (c) {
      return c.author_fp === authorFp && c.package === pack && c.cell === cellName;
    });
    if (!cell) return;
    var body = $("#modal-body");
    var effectsHtml = cell.is_pure
      ? '<span class="chip pure">pure</span>'
      : (cell.effects || []).map(function (e) {
          return '<span class="chip effect">' + esc(e) + "</span>";
        }).join(" ");
    var capsHtml = (cell.entry_caps && cell.entry_caps.length)
      ? esc(cell.entry_caps.join(", "))
      : '<span class="dim">none</span>';
    var authorKeyHref = esc(cell.author_key_url);
    var catalogKeyHref = esc(cell.catalog_key_url);
    var viewer = viewerUrl(cell);
    var cmd = installCommands(cell);
    var sql = duckdbQuery(cell, cell.cell);

    body.innerHTML =
      "<h2>" + esc(cell.package) + ' <span class="dim">/</span> ' + esc(cell.cell) + "</h2>" +
      '<div class="sig-block"><code>' + esc(cell.signature) + "</code></div>" +
      (cell.summary ? '<p class="sub">' + esc(cell.summary) + "</p>" : "") +
      '<div class="detail-grid">' +
        detailRow("Args", "(" + esc((cell.args || []).join(", ")) + ")") +
        detailRow("Results", "(" + esc((cell.results || []).join(", ")) + ")") +
        detailRow("Effects", effectsHtml) +
        detailRow("Entry caps", capsHtml) +
        detailRow("License", esc(cell.license || "?")) +
        detailRow("Seq", "@" + esc(cell.seq)) +
        detailRow("Author fingerprint", esc(cell.author_fp)) +
        detailRow("Catalog fingerprint", esc(cell.catalog_fp)) +
        detailRow("Bundle id", esc(cell.bundle_id)) +
        detailRow("Author key", '<a href="' + authorKeyHref + '" target="_blank" rel="noopener">' + authorKeyHref + "</a>") +
        detailRow("Catalog key", '<a href="' + catalogKeyHref + '" target="_blank" rel="noopener">' + catalogKeyHref + "</a>") +
      "</div>" +
      (viewer
        ? '<a class="view-btn" href="' + esc(viewer) + '" target="_blank" rel="noopener">View graph in Topos</a>'
        : "") +
      "<h3>Verified install</h3>" +
      '<pre class="install" id="cell-install-cmd">' + esc(cmd) + "</pre>" +
      copyButtonHtml("cell-install-cmd", "Copy install commands") +
      "<h3>DuckDB query</h3>" +
      '<pre class="install" id="cell-duckdb-sql">' + esc(sql) + "</pre>" +
      copyButtonHtml("cell-duckdb-sql", "Copy SQL") +
      "<h3>Call after import</h3>" +
      '<pre class="install">' + esc("(call @<ns>/" + cell.cell + " ...)") + "</pre>";

    wireCopyButtons();
    $("#modal").hidden = false;
    document.body.style.overflow = "hidden";
  }

  function openPackageDetails(authorFp, name) {
    var pkg = state.packages.find(function (p) {
      return p.author_fp === authorFp && p.name === name;
    });
    if (!pkg) return;
    var body = $("#modal-body");
    var effects = packageEffects(pkg);
    var effectsHtml = effects.length
      ? effects.map(function (e) { return '<span class="chip effect">' + esc(e) + "</span>"; }).join(" ")
      : '<span class="chip pure">pure</span>';
    var capsHtml = (pkg.entry_caps && pkg.entry_caps.length)
      ? esc(pkg.entry_caps.join(", "))
      : '<span class="dim">none</span>';
    var authorKeyHref = esc("v1/keys/" + pkg.author_fp + "/author.bpub.json");
    var catalogKeyHref = esc("v1/keys/" + pkg.author_fp + "/" + (pkg.catalog_slug || "catalog") + ".catalog.bpub.json");
    var viewer = viewerUrl(pkg);
    var cmd = installCommands(pkg);
    var sql = duckdbQuery(pkg);
    var shardUrl = "v1/packages/" + pkg.author_fp.slice(0, 2) + "/" +
      pkg.author_fp + "/" + pkg.name + ".json";

    body.innerHTML =
      "<h2>" + esc(name) + "</h2>" +
      '<p class="sub">' + esc(pkg.summary || pkg.description || "") + "</p>" +
      '<div class="detail-grid">' +
        detailRow("Author fingerprint", esc(pkg.author_fp)) +
        detailRow("Catalog fingerprint", esc(pkg.catalog_fp)) +
        detailRow("Latest seq", "@" + esc(pkg.latest_seq)) +
        detailRow("License", esc(pkg.license || "?")) +
        detailRow("Bundle id", esc(pkg.bundle_id)) +
        detailRow("Effects", effectsHtml) +
        detailRow("Entry caps", capsHtml) +
        detailRow("Author key", '<a href="' + authorKeyHref + '" target="_blank" rel="noopener">' + authorKeyHref + "</a>") +
        detailRow("Catalog key", '<a href="' + catalogKeyHref + '" target="_blank" rel="noopener">' + catalogKeyHref + "</a>") +
        (pkg.homepage ? detailRow("Homepage", '<a href="' + esc(pkg.homepage) + '" target="_blank" rel="noopener">' + esc(pkg.homepage) + "</a>") : "") +
      "</div>" +
      (viewer
        ? '<a class="view-btn" href="' + esc(viewer) + '" target="_blank" rel="noopener">View graph in Topos</a>'
        : "") +
      "<h3>Verified install</h3>" +
      '<pre class="install" id="pkg-install-cmd">' + esc(cmd) + "</pre>" +
      copyButtonHtml("pkg-install-cmd", "Copy install commands") +
      "<h3>DuckDB query</h3>" +
      '<pre class="install" id="pkg-duckdb-sql">' + esc(sql) + "</pre>" +
      copyButtonHtml("pkg-duckdb-sql", "Copy SQL") +
      "<h3>Root signatures</h3>" + rootSigHtml(pkg.roots) +
      '<h3 id="versions-heading">Version history</h3>' +
      '<div class="version-list" id="version-list">Loading…</div>';

    wireCopyButtons();

    // Fetch full version history from the sharded package file.
    fetch(shardUrl)
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (shard) {
        var list = $("#version-list");
        if (!list) return;
        var versions = (shard.versions || []).slice().sort(function (a, b) { return b.seq - a.seq; });
        list.innerHTML = versionListHtml(versions);
      })
      .catch(function () {
        var list = $("#version-list");
        if (list) list.textContent = "Could not load version history.";
      });

    $("#modal").hidden = false;
    document.body.style.overflow = "hidden";
  }

  function closeModal() {
    $("#modal").hidden = true;
    document.body.style.overflow = "";
  }

  function setTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".tab").forEach(function (btn) {
      var active = btn.getAttribute("data-tab") === tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    render();
  }

  function bind() {
    searchEl.addEventListener("input", function () {
      state.query = searchEl.value;
      render();
    });
    licenseEl.addEventListener("change", function () {
      state.license = licenseEl.value;
      render();
    });
    document.querySelectorAll(".tab").forEach(function (btn) {
      btn.addEventListener("click", function () { setTab(btn.getAttribute("data-tab")); });
    });
    document.querySelectorAll("#effect-mode .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.effectMode = btn.getAttribute("data-mode");
        document.querySelectorAll("#effect-mode .seg-btn").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        render();
      });
    });
    pillsEl.addEventListener("click", function (ev) {
      var pill = ev.target.closest(".pill");
      if (!pill) return;
      var effect = pill.getAttribute("data-effect");
      if (state.effects.has(effect)) {
        state.effects.delete(effect);
        pill.classList.remove("active");
        pill.setAttribute("aria-pressed", "false");
      } else {
        state.effects.add(effect);
        pill.classList.add("active");
        pill.setAttribute("aria-pressed", "true");
      }
      render();
    });
    resultsEl.addEventListener("click", function (ev) {
      if (ev.target.closest(".view-link")) return; // let the viewer link navigate
      var card = ev.target.closest(".card");
      if (!card) return;
      if (card.getAttribute("data-kind") === "cell") {
        openCellDetails(
          card.getAttribute("data-author"),
          card.getAttribute("data-package"),
          card.getAttribute("data-cell")
        );
      } else {
        openPackageDetails(card.getAttribute("data-author"), card.getAttribute("data-name"));
      }
    });
    document.querySelectorAll("[data-close]").forEach(function (el) {
      el.addEventListener("click", closeModal);
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closeModal();
    });
  }

  function load() {
    bind();
    Promise.all([
      fetch(CELLS_URL).then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }),
      fetch(INDEX_URL).then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
    ]).then(function (res) {
      state.cells = res[0].cells || [];
      state.packages = res[1].packages || [];
      state.loaded = true;
      $("#cells-count").textContent = state.cells.length;
      $("#packages-count").textContent = state.packages.length;
      buildLicenseOptions();
      buildEffectPills();
      var report = crawlStatusHtml(res[1].crawl);
      if (report) { statusEl.hidden = false; statusEl.innerHTML = report; }
      else { statusEl.hidden = true; statusEl.innerHTML = ""; }
      render();
    }).catch(function (err) {
      state.loaded = true;
      status("Could not load directory Canon (v1/cells.json, v1/index.json): " + err.message +
        ". Run `python3 scripts/crawl.py` to generate it.");
      render();
    });
  }

  document.addEventListener("DOMContentLoaded", load);
})();
