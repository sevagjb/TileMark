/* Search for the website. search.json is made by scripts/build_site.py and loaded when the
   search opens for the first time. Everything happens in the visitor's browser. */
(() => {
  const MAX = 20;
  const fold = s => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text) e.textContent = text;
    return e;
  };

  const box = el("dialog", "search");
  box.setAttribute("aria-label", "Search the guide");
  const bar = el("div", "bar");
  const input = el("input");
  Object.assign(input, { type: "search", placeholder: "Search the guide", autocomplete: "off", spellcheck: false });
  for (const [k, v] of Object.entries({ role: "combobox", "aria-label": "Search the guide", "aria-expanded": "false",
    "aria-controls": "found", "aria-autocomplete": "list", enterkeyhint: "go" })) input.setAttribute(k, v);
  const close = el("button", "", "✕");
  close.type = "button";
  close.setAttribute("aria-label", "Close");
  bar.append(input, close);
  const say = el("p", "say");
  say.setAttribute("role", "status");
  const list = el("div", "found");
  list.id = "found";
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", "Results");
  box.append(bar, say, list);
  document.body.append(box);

  let index = null, loading = null, at = -1;

  function load() {
    loading ||= fetch("search.json").then(r => {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(rows => {
      index = rows.map(r => ({ ...r, fp: fold(r.p), fh: fold(r.h), fx: fold(r.x) }));
    }).catch(() => { loading = null; });
    return loading;
  }

  // The words to look for. Small words don't count, unless there is nothing else; "backups" also finds "backup".
  const SMALL = new Set("a an and are can do does for from how i in is it my of on or the to what when where which why with you your".split(" "));
  function words(q) {
    const all = fold(q).split(/[^\p{L}\p{N}.\-]+/u).map(w => w.replace(/^[.\-]+|[.\-]+$/g, "")).filter(Boolean);
    const big = all.filter(w => !SMALL.has(w));
    return [...new Set((big.length ? big : all).map(w => w.length > 4 && w.endsWith("s") && !w.endsWith("ss") ? w.slice(0, -1) : w))];
  }

  // How well a word fits a text: a whole word or the start of one counts more than a part of one.
  function fit(text, w) {
    let i = text.indexOf(w), part = 0;
    for (; i >= 0; i = text.indexOf(w, i + 1)) {
      if (!i || !/[\p{L}\p{N}]/u.test(text[i - 1])) return 1;
      part = .4;
    }
    return part;
  }

  function search(q) {
    const ws = words(q), phrase = fold(q).trim();
    if (!ws.length) return [];
    const hits = [];
    for (const r of index) {
      let score = 0, n = 0;
      for (const w of ws) {
        const s = 12 * fit(r.fh, w) + 6 * fit(r.fp, w) + 3 * fit(r.fx, w);
        if (s) { n++; score += s; }
      }
      if (!n) continue;
      if (ws.length > 1 && r.fh.includes(phrase)) score += 20;
      else if (ws.length > 1 && r.fx.includes(phrase)) score += 8;
      if (r.fh === phrase) score += 15;
      if (r.old) score *= .3;  // changelog and roadmap come after the guide
      hits.push({ r, n, score });
    }
    // places with every word; when there are none, the ones with the most words
    const most = Math.max(0, ...hits.map(h => h.n));
    return hits.filter(h => h.n === most).sort((a, b) => b.score - a.score).slice(0, MAX).map(h => h.r);
  }

  // Text with the found words marked. Folding can change the length of a text, so then nothing is marked.
  function marked(node, text, ws) {
    const f = fold(text);
    if (f.length !== text.length) { node.textContent = text; return node; }
    let i = 0;
    while (i < text.length) {
      let next = -1, len = 0;
      for (const w of ws) {
        const j = f.indexOf(w, i);
        if (j >= 0 && (next < 0 || j < next || (j === next && w.length > len))) { next = j; len = w.length; }
      }
      if (next < 0) break;
      node.append(text.slice(i, next), el("mark", "", text.slice(next, next + len)));
      i = next + len;
    }
    node.append(text.slice(i));
    return node;
  }

  function snippet(r, ws) {
    const spots = ws.map(w => r.fx.indexOf(w)).filter(i => i >= 0);
    let from = spots.length ? Math.max(0, Math.min(...spots) - 50) : 0;
    if (from) from = r.x.indexOf(" ", from) + 1;
    const part = r.x.slice(from, from + 170);
    return (from ? "… " : "") + part + (from + 170 < r.x.length ? " …" : "");
  }

  function pick(i) {
    const all = list.children;
    if (all[at]) all[at].setAttribute("aria-selected", "false");
    at = all.length ? (i + all.length) % all.length : -1;
    if (at < 0) return input.removeAttribute("aria-activedescendant");
    all[at].setAttribute("aria-selected", "true");
    all[at].scrollIntoView({ block: "nearest" });
    input.setAttribute("aria-activedescendant", all[at].id);
  }

  function show() {
    const q = input.value.trim();
    list.replaceChildren();
    at = -1;
    if (!q) say.textContent = "Type a word, such as backup, passkey or import.";
    else if (!index) say.textContent = loading ? "Loading…" : "The search couldn't be loaded. Check your connection and try again.";
    else {
      const ws = words(q), found = search(q);
      say.textContent = !found.length ? `Nothing found for “${q}”. Try another word, or fewer words.`
        : found.length === MAX ? `The best ${MAX} results` : found.length === 1 ? "1 result" : `${found.length} results`;
      found.forEach((r, i) => {
        const a = el("a");
        a.href = r.u;
        a.id = "found-" + i;
        a.tabIndex = -1;
        a.setAttribute("role", "option");
        a.setAttribute("aria-selected", "false");
        if (r.h !== r.p) a.append(el("small", "", r.p));
        a.append(marked(el("b"), r.h, ws), marked(el("span"), snippet(r, ws), ws));
        list.append(a);
      });
    }
    input.setAttribute("aria-expanded", String(!!list.children.length));
    pick(0);
    list.scrollTop = 0;
  }

  function open() {
    if (box.open) return;
    box.showModal();
    input.select();
    load().then(show);
    show();
  }

  for (const b of document.querySelectorAll(".find")) b.addEventListener("click", open);
  close.addEventListener("click", () => box.close());
  box.addEventListener("click", e => { if (e.target === box || e.target.closest(".found a")) box.close(); });
  input.addEventListener("input", () => { if (!index && !loading) load().then(show); show(); });
  input.addEventListener("keydown", e => {
    if (e.isComposing) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); pick(at + (e.key === "ArrowDown" ? 1 : -1)); }
    else if (e.key === "Enter" && list.children[at]) { e.preventDefault(); list.children[at].click(); }
    else if (e.key === "Escape") { e.preventDefault(); box.close(); }  // not only empty the field
  });
  document.addEventListener("keydown", e => {
    const typing = e.target.closest?.("input, textarea, select, [contenteditable]");
    if ((e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) ||
        (e.key.toLowerCase() === "k" && (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey)) { e.preventDefault(); open(); }
  });
})();
