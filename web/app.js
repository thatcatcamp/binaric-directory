/* binaric-directory search portal (static, no build step). */
(function () {
  "use strict";

  var INDEX_URL = "v1/index.json";
  var state = { packages: [], filterEffectful: false, query: "" };

  var $ = function (sel) { return document.querySelector(sel); };
  var resultsEl = $("#results");
  var statusEl = $("#status");
  var countEl = $("#count");
  var searchEl = $("#search");
  var filterEl = $("#filter-io");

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

  function matches(pkg) {
    var q = state.query.trim().toLowerCase();
    if (state.filterEffectful) {
      var effects = (pkg.effects || []).length;
      if (!effects) return false;
    }
    if (!q) return true;
    var hay = [
      pkg.name, pkg.summary, pkg.description, pkg.author_fp, pkg.license,
      (pkg.keywords || []).join(" "),
      Object.keys(pkg.roots || {}).join(" "),
      (pkg.copyright || []).join(" ")
    ].join(" ").toLowerCase();
    return q.split(/\s+/).every(function (tok) { return hay.indexOf(tok) !== -1; });
  }

  function viewerUrl(pkg) {
    if (!pkg.graph_url) return null;
    // The viewer lives in the sibling topos/ directory; the graph URL is
    // site-root-relative, so step up one level from the viewer page.
    return "topos/index.html?graph=" + encodeURIComponent("../" + pkg.graph_url);
  }

  function cardHtml(pkg) {
    var chips = [];
    chips.push('<span class="chip license">' + esc(pkg.license || "?") + "</span>");
    chips.push('<span class="chip">' + (pkg.version_count || 1) + " version" +
      (pkg.version_count === 1 ? "" : "s") + "</span>");
    var roots = Object.keys(pkg.roots || {});
    chips.push('<span class="chip">' + esc(roots.length ? roots.join(", ") : "(no roots)") + "</span>");
    chips.push('<span class="chip fp" title="' + esc(pkg.author_fp) + '">' + esc(fpShort(pkg.author_fp)) + "</span>");
    if (viewerUrl(pkg)) {
      chips.push('<a class="chip view-link" href="' + esc(viewerUrl(pkg)) + '" target="_blank" rel="noopener" title="Open graph in Topos">view ▸</a>');
    }
    return (
      '<article class="card" data-author="' + esc(pkg.author_fp) + '" data-name="' + esc(pkg.name) + '">' +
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
    var visible = state.packages.filter(matches);
    if (!state.packages.length) {
      resultsEl.innerHTML = '<div class="empty">Loading directory index…</div>';
    } else if (!visible.length) {
      resultsEl.innerHTML = '<div class="empty">No packages match your search.</div>';
    } else {
      resultsEl.innerHTML = visible.map(cardHtml).join("");
    }
    countEl.textContent = state.packages.length
      ? visible.length + " / " + state.packages.length + " packages"
      : "";
  }

  function installCommand(pkg) {
    return "binaric pkg get " + pkg.author_fp + "/" + pkg.name + "@" + pkg.latest_seq +
      ' --mirror "' + (pkg.mirror_url || "") + '"' +
      ' --trust <author.bpub.json>';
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

  function openDetails(authorFp, name) {
    var pkg = state.packages.find(function (p) {
      return p.author_fp === authorFp && p.name === name;
    });
    if (!pkg) return;
    var body = $("#modal-body");
    body.innerHTML =
      "<h2>" + esc(name) + "</h2>" +
      '<p class="sub">' + esc(pkg.summary || pkg.description || "") + "</p>" +
      '<div class="detail-grid">' +
        '<div><span class="k">Author</span><span class="v">' + esc(pkg.author_fp) + "</span></div>" +
        '<div><span class="k">Latest seq</span><span class="v">' + esc(pkg.latest_seq) + "</span></div>" +
        '<div><span class="k">License</span><span class="v">' + esc(pkg.license || "?") + "</span></div>" +
        '<div><span class="k">Bundle id</span><span class="v">' + esc(pkg.bundle_id) + "</span></div>" +
        (pkg.homepage ? '<div><span class="k">Homepage</span><span class="v"><a href="' + esc(pkg.homepage) + '" target="_blank" rel="noopener">' + esc(pkg.homepage) + "</a></span></div>" : "") +
      "</div>" +
      "<h3>Install</h3>" +
      '<div class="install">' + esc(installCommand(pkg)) + "</div>" +
      '<button class="copy-btn" id="copy-btn">Copy command</button>' +
      (viewerUrl(pkg)
        ? '<a class="view-btn" href="' + esc(viewerUrl(pkg)) + '" target="_blank" rel="noopener">View graph in Topos</a>'
        : "") +
      "<h3>Root signatures</h3>" + rootSigHtml(pkg.roots) +
      '<h3 id="versions-heading">Version history</h3>' +
      '<div class="version-list" id="version-list">Loading…</div>';

    var copyBtn = $("#copy-btn");
    copyBtn.addEventListener("click", function () {
      navigator.clipboard && navigator.clipboard.writeText(installCommand(pkg)).then(function () {
        copyBtn.textContent = "Copied!";
        setTimeout(function () { copyBtn.textContent = "Copy command"; }, 1200);
      });
    });

    // Fetch full version history from the sharded package file.
    var shardUrl = "v1/packages/" + pkg.author_fp.slice(0, 2) + "/" +
      pkg.author_fp + "/" + pkg.name + ".json";
    fetch(shardUrl)
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (shard) {
        var list = $("#version-list");
        var versions = (shard.versions || []).slice().sort(function (a, b) { return b.seq - a.seq; });
        list.innerHTML = versionListHtml(versions);
      })
      .catch(function () {
        $("#version-list").textContent = "Could not load version history.";
      });

    $("#modal").hidden = false;
    document.body.style.overflow = "hidden";
  }

  function closeModal() {
    $("#modal").hidden = true;
    document.body.style.overflow = "";
  }

  function bind() {
    searchEl.addEventListener("input", function () {
      state.query = searchEl.value;
      render();
    });
    filterEl.addEventListener("change", function () {
      state.filterEffectful = filterEl.checked;
      render();
    });
    resultsEl.addEventListener("click", function (ev) {
      if (ev.target.closest(".view-link")) return; // let the viewer link navigate
      var card = ev.target.closest(".card");
      if (!card) return;
      openDetails(card.getAttribute("data-author"), card.getAttribute("data-name"));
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
    fetch(INDEX_URL)
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (index) {
        state.packages = index.packages || [];
        var report = crawlStatusHtml(index.crawl);
        if (report) { statusEl.hidden = false; statusEl.innerHTML = report; }
        else { statusEl.hidden = true; statusEl.innerHTML = ""; }
        render();
      })
      .catch(function (err) {
        status("Could not load directory index (v1/index.json): " + err.message +
          ". Run `python3 scripts/crawl.py` to generate it.");
        render();
      });
  }

  document.addEventListener("DOMContentLoaded", load);
})();
