/* Players: one player's profile, or two side by side, as the Windows app's Players page (player_profile, via the bridge). */
(() => {
  "use strict";
  const ctx=window.R6Workspace, ui=window.R6UI, $=id=>document.getElementById(id), esc=ui.esc;
  if(!ctx)return;
  let picked={player:"",vs:""}, drawing=0;
  const XLSX="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  async function safely(fn){try{await fn();}catch(e){ctx.notify(e.message||String(e),true);}}
  // A column ending in "%" holds percentages (Win %, Round win %). A column with any fraction (K/D) shows two decimals
  // in every row, so 1 reads "1.00" as the Windows app shows it.
  function table(rows){
    if(!rows?.length)return "";
    const columns=Object.keys(rows[0]),number=v=>typeof v==="number"&&Number.isFinite(v);
    const fraction=new Set(columns.filter(c=>rows.some(r=>number(r[c])&&!Number.isInteger(r[c]))));
    const shown=(c,v)=>v==null||v===""?"—":number(v)&&c.endsWith("%")?`${Math.round(v)}%`:number(v)&&fraction.has(c)?v.toFixed(2):String(v);
    return `<div class="table-wrap"><table><thead><tr>${columns.map(c=>`<th scope="col">${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map(r=>`<tr>${columns.map(c=>`<td>${esc(shown(c,r[c]))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  const options=(choices,chosen)=>choices.map(([key,label])=>`<option value="${esc(key)}" ${key===chosen?"selected":""}>${esc(label)}</option>`).join("");
  function one(p){
    const s=p.sheets;
    return `<p class="dim">${esc(p.about)}.</p><div class="metrics">${p.headline.map(h=>`<div class="metric"><span>${esc(h.label)}</span><b>${esc(h.value)}</b></div>`).join("")}</div>
      <div class="exports"><button class="btn" id="pl-xlsx" title="Profile, recent form, maps, operators and opponents, a sheet each">Excel workbook (.xlsx)</button><button class="btn" id="pl-card" title="This profile as a picture, in your Team Theme's color, to post in a team chat">Player card (.png)</button><button class="btn" id="pl-copy">Copy for Discord</button></div>
      <div id="pl-chat" hidden><label>The profile, ready to paste<textarea id="pl-chat-text" readonly rows="8"></textarea></label></div>
      <h3>Form</h3>${p.trend?`<p>${esc(p.trend)}</p>`:""}${table(s["Recent form"])}
      ${Object.keys(p.sides).length?`<p>${["attack","defense"].map(side=>`<b>${side==="attack"?"⚔ Attack":"♜ Defense"}</b>: ${esc(p.sides[side]||"No rounds on this side yet.")}`).join("<br>")}</p>`:""}
      <h3>Personal bests</h3>${p.streak?`<p class="dim">${esc(p.streak)}</p>`:""}${p.bests.length?`<ul>${p.bests.map(b=>`<li><b>${esc(b.label)}</b>: ${esc(b.value)}${b.where?` <span class="dim">· ${esc(b.where)}</span>`:""}</li>`).join("")}</ul>`:'<p class="dim">No full-length matches yet (5 rounds or more).</p>'}
      <h3>Best maps</h3>${table(s.Maps)||'<p class="dim">Play a map twice to see it here.</p>'}
      <h3>Top operators</h3>${table(s.Operators)||'<p class="dim">These replays don\'t include operator picks.</p>'}
      <h3>Opponents</h3>${table(s.Opponents)||'<p class="dim">No teams with names of their own yet: custom and league matches name them.</p>'}`;
  }
  function two(p){
    return `<p>${esc(p.verdict)}</p>${table(p.table)}<p class="dim">✅ marks who's ahead on each stat. Fewer deaths per round is better.</p>
      <h3>Together and against</h3><ul>${p.record.map(line=>`<li>${esc(line)}</li>`).join("")}</ul>
      <h3>Best maps</h3>${Object.entries(p.maps).map(([name,rows])=>`<h4>${esc(name)}</h4>${table(rows)||'<p class="dim">No map played twice yet.</p>'}`).join("")}`;
  }
  async function page(){
    const box=$("players-content"),mine=++drawing;
    if(!box)return;
    if(!ctx.state().matches.length){box.innerHTML='<p class="dim">Confirm a match on Dashboard to see each player\'s profile, or two players side by side.</p>';return;}
    const p=await ctx.engine("player",picked);
    if(mine!==drawing||!document.body.contains(box))return;
    if(!p.choices.length){box.innerHTML='<p class="dim">No players yet: confirm whose stats to keep when you add a match.</p>';return;}
    picked={player:p.player,vs:p.vs||""};
    box.innerHTML=`<div class="md-form"><label>Player<select id="pl-first">${options(p.choices,p.player)}</select></label><label>Compare with<select id="pl-second"><option value="">Nobody: just this player</option>${options(p.choices.filter(([key])=>key!==p.player),p.vs)}</select></label></div>${p.vs?two(p):one(p)}`;
    $("pl-first").onchange=()=>{picked={player:$("pl-first").value,vs:picked.vs===$("pl-first").value?"":picked.vs};safely(page);};
    $("pl-second").onchange=()=>{picked.vs=$("pl-second").value;safely(page);};
    if(p.vs)return;
    $("pl-xlsx").onclick=()=>safely(async()=>{const made=await ctx.engine("player",{player:p.player,xlsx:true});ctx.download(`${p.file}.xlsx`,Uint8Array.from(atob(made.xlsx),c=>c.charCodeAt(0)),XLSX);});
    $("pl-card").onclick=()=>safely(async()=>{
      const accent=getComputedStyle(document.documentElement).getPropertyValue("--school").trim()||"#52d5f2";
      ctx.download(`${p.cardFile}.png`,await window.R6Pictures.card(p.name,p.card,p.headline.map(h=>[h.label,h.value]),p.bests.map(b=>[b.label,b.value]),accent),"image/png");
    });
    $("pl-copy").onclick=()=>safely(async()=>{
      const area=$("pl-chat-text");area.value=p.discord;$("pl-chat").hidden=false;
      try{await navigator.clipboard.writeText(p.discord);ctx.notify("Profile copied: paste it into your team's chat.");}
      catch{area.focus();area.select();ctx.notify("Select and copy the profile below.");}
    });
  }
  document.addEventListener("r6workspace",()=>{if(!$("players").hidden)safely(page);});
  document.addEventListener("r6tab",e=>{if(e.detail==="players")safely(page);});
  if(ui.store.get("r6web.tab","report")==="players")safely(page);
})();
