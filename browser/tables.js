/* Tables across the page, shown as the Windows app shows them. */
(() => {
  "use strict";
  const esc=window.R6UI.esc,number=v=>typeof v==="number"&&Number.isFinite(v);
  // the Ask engine's kinds of number (ask_engine.fmt): K/D "1.05", "67%", EPS "112", entry "+3"
  const SHOWN={ratio:v=>v.toFixed(2),pct:v=>`${Math.round(v)}%`,eps:v=>String(Math.round(v)),count:v=>String(Math.round(v)),
    signed:v=>Math.round(v)>0?`+${Math.round(v)}`:String(Math.round(v)||0)};
  // "played_at" reads "Played At"; a heading that is already words stays as it is
  const heading=c=>c.includes("_")?c.replaceAll("_"," ").replace(/\b[a-z]/g,l=>l.toUpperCase()):c;
  // Each column's kind is the one given (formats, from the Ask engine), else a column ending in "%" holds percentages
  // (Win %, Round win %), and a column with any fraction (K/D) shows two decimals in every row, so 1 reads "1.00".
  function table(rows,{columns=null,formats={},empty=""}={}){
    if(!rows?.length)return empty;
    columns||=Object.keys(rows[0]);
    const kinds=Object.fromEntries(columns.map(c=>[c,SHOWN[formats[c]]?formats[c]:c.endsWith("%")?"pct"
      :rows.some(r=>number(r[c])&&!Number.isInteger(r[c]))?"ratio":null]));
    const shown=(c,v)=>v==null||v===""?"—":number(v)&&kinds[c]?SHOWN[kinds[c]](v):String(v);
    return `<div class="table-wrap"><table><thead><tr>${columns.map(c=>`<th scope="col">${esc(heading(c))}</th>`).join("")}</tr></thead><tbody>${rows.map(r=>`<tr>${columns.map(c=>`<td>${esc(shown(c,r[c]))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  window.R6Tables={table};
})();
