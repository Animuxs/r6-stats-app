/* The assistant's replies, which are Markdown, as the page shows them: what the Windows app's st.markdown draws
   of them, and only that. Names and the Ask engine's words come escaped by the app's md() ("\_Sniper\_"), so
   they read as written; everything else is escaped as HTML, so nothing in a reply is ever markup of its own. */
(() => {
  "use strict";
  const esc = window.R6UI.esc;
  // a backslash-escaped character, kept aside as \u0000<n>\u0000 so no rule below reads it, then put back as text
  function inline(text, kept) {
    const back = s => s.replace(/\u0000(\d+)\u0000/g, (_, n) => esc(kept[Number(n)]));
    // `code` is shown as it is; bold and italics only outside it
    return String(text).split(/(`[^`]+`)/).map((part, i) => i % 2 ? `<code>${back(esc(part.slice(1, -1)))}</code>` : back(esc(part)
      .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
      .replace(/(^|[^\w*])\*(?!\s)([^*]+?)\*(?!\w)/g, "$1<i>$2</i>")
      .replace(/(^|[^\w])_(?!\s)([^_]+?)_(?!\w)/g, "$1<i>$2</i>"))).join("");
  }
  function html(markdown) {
    const kept = [];
    const text = String(markdown ?? "").replace(/\u0000/g, "").replace(/\\([\\`*_{}[\]()#+\-.!|>~<])/g, (_, c) => `\u0000${kept.push(c) - 1}\u0000`);
    const out = [];
    let list = null, paragraph = [];
    const flush = () => {
      if (paragraph.length) out.push(`<p>${paragraph.map(line => inline(line, kept)).join("<br>")}</p>`);
      paragraph = [];
      if (list) out.push(`<${list.tag}>${list.items.map(item => `<li>${inline(item, kept)}</li>`).join("")}</${list.tag}>`);
      list = null;
    };
    for (const raw of text.split("\n")) {
      const line = raw.trimEnd(), heading = line.match(/^#{1,6}\s+(.*)$/), item = line.match(/^\s*(?:([-*])|\d+[.)])\s+(.*)$/);
      if (!line.trim()) flush();
      else if (heading) { flush(); out.push(`<h4>${inline(heading[1], kept)}</h4>`); }
      else if (item) {
        const tag = item[1] ? "ul" : "ol";
        if (paragraph.length || list?.tag !== tag) flush();
        list ||= {tag, items: []}; list.items.push(item[2]);
      } else if (list && /^\s+\S/.test(raw)) list.items[list.items.length - 1] += ` ${line.trim()}`;
      else { if (list) flush(); paragraph.push(line); }
    }
    flush();
    return out.join("");
  }
  window.R6Markdown = {html};
})();
