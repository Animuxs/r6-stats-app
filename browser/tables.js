/* Tables on the Players and Charts pages, shown as the Windows app shows them. */
(() => {
  "use strict";
  const esc=window.R6UI.esc,number=v=>typeof v==="number"&&Number.isFinite(v);
  // A column ending in "%" holds percentages (Win %, Round win %). A column with any fraction (K/D) shows two decimals
  // in every row, so 1 reads "1.00" as the Windows app shows it.
  function table(rows){
    if(!rows?.length)return "";
    const columns=Object.keys(rows[0]);
    const fraction=new Set(columns.filter(c=>rows.some(r=>number(r[c])&&!Number.isInteger(r[c]))));
    const shown=(c,v)=>v==null||v===""?"—":number(v)&&c.endsWith("%")?`${Math.round(v)}%`:number(v)&&fraction.has(c)?v.toFixed(2):String(v);
    return `<div class="table-wrap"><table><thead><tr>${columns.map(c=>`<th scope="col">${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map(r=>`<tr>${columns.map(c=>`<td>${esc(shown(c,r[c]))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  window.R6Tables={table};
})();
