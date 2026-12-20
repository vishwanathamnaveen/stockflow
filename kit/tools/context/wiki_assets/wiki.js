/* Repository wiki (tools/context/wiki.py): citation panel, search, freshness banner, diagrams. Offline, no
   framework. Every value shown comes from data the page carries; it is inserted as text, never as HTML. */
(function () {
  "use strict";
  var evidence = JSON.parse(document.getElementById("evidence").textContent || "{}");
  var layout = document.querySelector(".layout");
  var panel = document.getElementById("source");
  var head = document.getElementById("source-head");
  var body = document.getElementById("source-body");
  var REPO = "../../../../../";   // site/ -> generations/<gen>/ -> generations/ -> wiki/ -> artifacts/ -> repo root

  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text !== undefined && text !== null) e.textContent = String(text);
    if (cls) e.className = cls;
    return e;
  }

  function show(id, link) {
    var ev = evidence[id];
    if (!ev) return;
    document.querySelectorAll("a.cite.active").forEach(function (a) { a.classList.remove("active"); });
    if (link) link.classList.add("active");
    head.textContent = "";
    head.appendChild(el("div", ev.kind + " · " + (ev.resolution || ""), "kind"));
    if (ev.path) {
      var where = ev.path + (ev.start ? ":" + ev.start + (ev.end && ev.end !== ev.start ? "-" + ev.end : "") : "");
      var a = el("a", where);
      a.href = REPO + ev.path;
      a.target = "_blank";
      a.rel = "noopener";
      head.appendChild(a);
    }
    if (ev.symbol) head.appendChild(el("div", ev.symbol));
    head.appendChild(el("div", ev.id, "kind"));
    body.textContent = "";
    var lines = String(ev.excerpt || "").split("\n");
    var first = ev.start || 1;
    lines.forEach(function (line, i) {
      if (ev.start) body.appendChild(el("span", first + i, "ln"));
      body.appendChild(document.createTextNode(line + "\n"));
    });
    if (ev.truncated) body.appendChild(el("em", "... excerpt truncated; open the file for the rest"));
    panel.hidden = false;
    layout.classList.add("with-source");
  }

  document.addEventListener("click", function (event) {
    var link = event.target.closest("a.cite");
    if (!link) return;
    event.preventDefault();
    show(link.getAttribute("data-cite"), link);
    history.replaceState(null, "", "#" + link.getAttribute("data-cite"));
  });
  document.getElementById("close").addEventListener("click", function () {
    panel.hidden = true;
    layout.classList.remove("with-source");
  });
  if (location.hash && evidence[location.hash.slice(1)]) {
    show(location.hash.slice(1), document.querySelector('a.cite[data-cite="' + location.hash.slice(1) + '"]'));
  }

  /* freshness banner: artifacts/wiki/status.js is rewritten by `wiki.py status` and after every refresh */
  var status = window.WIKI_STATUS;
  var banner = document.getElementById("banner");
  var generation = (document.querySelector(".meta code") || {}).textContent;
  if (status && status.state === "stale") {
    var parts = [];
    if (status.generation && status.generation !== generation) parts.push("a newer generation exists (open the wiki from artifacts/wiki/index.html)");
    if (status.core && status.core.state !== "fresh") parts.push("the context engine itself is stale");
    if ((status.stale_pages || []).length) parts.push(status.stale_pages.length + " page(s) no longer match the code");
    if ((status.moved_pages || []).length) parts.push(status.moved_pages.length + " page(s) cite lines that have moved");
    if ((status.new_pages || []).length) parts.push(status.new_pages.length + " new page(s) are not published yet");
    if ((status.removed_pages || []).length) parts.push(status.removed_pages.length + " page(s) no longer have evidence");
    banner.textContent = "This wiki is stale (checked " + status.checked_at + "): " + parts.join("; ") +
      ". Run /build-wiki. Treat its content as orientation only and check the cited source.";
    banner.hidden = false;
  } else if (status && status.generation && generation && status.generation !== generation) {
    banner.textContent = "This is an older generation. Open the current one from artifacts/wiki/index.html.";
    banner.hidden = false;
  }

  /* search over titles, headings and page text (search-index.js) */
  var input = document.getElementById("q");
  var results = document.getElementById("results");
  var index = window.WIKI_SEARCH || [];
  function tokens(text) { return String(text).toLowerCase().split(/[^a-z0-9_]+/).filter(function (t) { return t.length > 1; }); }
  input.addEventListener("input", function () {
    var q = tokens(input.value);
    results.textContent = "";
    if (!q.length) { results.hidden = true; return; }
    var scored = index.map(function (entry) {
      var title = entry.title.toLowerCase(), heads = entry.headings.join(" ").toLowerCase(), text = entry.text.toLowerCase();
      var score = 0;
      q.forEach(function (t) {
        if (title.indexOf(t) >= 0) score += 5;
        if (heads.indexOf(t) >= 0) score += 3;
        var n = text.split(t).length - 1;
        score += Math.min(n, 5);
      });
      return { entry: entry, score: score };
    }).filter(function (r) { return r.score > 0; }).sort(function (a, b) { return b.score - a.score; }).slice(0, 10);
    scored.forEach(function (r) {
      var li = el("li"), a = el("a", r.entry.title);
      a.href = r.entry.page;
      var match = r.entry.headings.filter(function (h) { return q.some(function (t) { return h.toLowerCase().indexOf(t) >= 0; }); })[0];
      if (match) a.appendChild(el("small", match));
      li.appendChild(a);
      results.appendChild(li);
    });
    if (!scored.length) results.appendChild(el("li", "No match", "none"));
    results.hidden = false;
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") { results.hidden = true; } });

  if (window.mermaid) {
    var dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    window.mermaid.initialize({ startOnLoad: true, securityLevel: "strict", theme: dark ? "dark" : "neutral",
                                flowchart: { htmlLabels: false, useMaxWidth: false } });
  }
})();
