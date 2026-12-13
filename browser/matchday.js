/* Match-day planning stays in the portable workspace, separate from demo data. */
(() => {
  "use strict";
  const ctx=window.R6Workspace, ui=window.R6UI, $=id=>document.getElementById(id), esc=ui.esc;
  if(!ctx)return;
  let recent=[], revision=0, scouted=null, scouting=0;
  const PERCENT=new Set(["Rounds won %","Attack %","Defense %","Win %"]);
  // the scouting report's tables, by name, with what each shows (scouting.Scout.sheets)
  const SCOUT_TABLES=[["Meetings","Every meeting, newest first"],["Maps","Maps you've played them on"],["Your players","Your side against them, best EPS first"],["Their players","Their players in your stats"]];
  function plan(){return ctx.state().matchday ||= ctx.isDemo()?structuredClone(R6.matchdayDemo):{fixtures:[],availability:{},notes:""};}
  function roster(){return [...new Set(Object.values(ctx.state().teams||{}).flat())];}
  // the years matchday_data.YEARS keeps (it leaves out the others): a calendar can't hold year 9999
  function inYears(when){const year=/^(\d{4})-/.exec(when);return Boolean(year)&&Number(year[1])>=2000&&Number(year[1])<=2100;}
  function validate(value){
    if(!value || !Array.isArray(value.fixtures) || value.fixtures.length>200 || !value.availability || typeof value.availability!=="object" || typeof value.notes!=="string" || value.notes.length>10000)throw Error("Invalid match-day backup.");
    const ids=new Set();
    for(const f of value.fixtures){
      if(!f || ["id","opponent","when","timezone","kind","team"].some(k=>typeof f[k]!=="string"||f[k].length>180) || !f.id || ids.has(f.id)||!f.opponent.trim()||!Number.isFinite(Date.parse(f.when))||!inYears(f.when))throw Error("A fixture is incomplete or has an invalid date.");
      ids.add(f.id);
    }
    if(Object.keys(value.availability).length>200 || Object.entries(value.availability).some(([n,s])=>n.length>180||!["Unconfirmed","Confirmed","Unavailable"].includes(s)))throw Error("Invalid availability values.");
    return {version:1,fixtures:value.fixtures,availability:value.availability,notes:value.notes};
  }
  function localDay(){const d=new Date();return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;}
  function panel(){
    const p=plan(),demo=ctx.isDemo();
    const fixtures=p.fixtures.filter(f=>f.when.slice(0,10)>=localDay()).sort((a,b)=>a.when.localeCompare(b.when)).slice(0,3);
    const upcoming=fixtures.map(f=>`<article class="md-fixture"><small>${esc(f.when.slice(0,16).replace("T"," · "))} · ${esc(f.timezone)}</small><b>vs ${esc(f.opponent)}</b><small>${esc(f.team)} · ${esc(f.kind)}</small></article>`).join("")||'<p class="md-empty">No upcoming matches entered.</p>';
    const form=recent.slice(0,5).map(m=>`<div class="md-recent"><b class="md-result">${m.won===1?"W":m.won===0?"L":"—"}</b><span>${esc(m.map||"Unknown map")}<small>${esc((m.played_at||"").slice(0,10))}</small></span><span>${m.score0}–${m.score1}</span></div>`).join("")||'<p class="md-empty">Confirm matches to see recent form.</p>';
    const people=roster().slice(0,10).map(n=>`<div class="md-person"><span>${esc(n)}</span><small>${esc(p.availability[n]||"Unconfirmed")}</small></div>`).join("")||'<p class="md-empty">Save a team to see its roster.</p>';
    $("matchday-panel").innerHTML=`<div class="matchday-panel"><section><h3>Upcoming matches</h3><p class="md-label">${demo?"Example schedule · demo only":"Manually entered schedule"}</p>${upcoming}</section><section><h3>Recent form</h3><p class="md-label">${demo?"Made-up demo results":"Confirmed matches"}</p>${form}</section><section><h3>Roster availability</h3><p class="md-label">${demo?"Sample availability":"Manual confirmations · never inferred"}</p>${people}</section><section><h3>Match prep</h3><p class="md-notes">${p.notes?esc(p.notes).replaceAll("\n","<br>"):"No preparation notes saved."}</p></section></div><button class="btn small" id="md-manage">Manage match-day workspace</button>`;
    $("md-manage").onclick=()=>ui.showTab("matchday");
    document.body.classList.toggle("matchday-off",!ui.store.get("r6web.matchdayPanel",true));
  }
  async function refresh(){
    const token=++revision;recent=[];panel();
    if(ctx.state().matches.length){try{const info=await ctx.engine("overview");if(token===revision){recent=info.matches;panel();}}catch(e){ctx.notify(e.message,true);}}
  }
  async function safely(fn){try{await fn();}catch(e){ctx.notify(e.message||String(e),true);}}
  // the desktop's calendar file and team message, from the same Python (matchday_data); only a calendar needs time zones
  async function shared(zones){if(zones)await ui.zones();return JSON.parse((await ui.bridge()).matchday_files(JSON.stringify(plan()),JSON.stringify(roster()),localDay(),scouted?.vetoAdvice||""));}
  async function calendar(){
    const files=await shared(true);
    if(!files.calendar)throw Error("Add an upcoming match first.");
    ctx.download("R6MatchStats-Matches.ics",files.calendar,"text/calendar");
    ctx.notify(!files.zones?"This copy of the page couldn't load time zones, so the matches show at their clock time wherever they're opened.":files.unknownZones.length?`Not a time zone this app knows: ${files.unknownZones.join(", ")}, so those matches show at that clock time wherever they're opened.`:"Open the file to add every upcoming match to your calendar, or send it to your team.");
  }
  // text for a team chat: shown in its box, and copied when the browser allows it
  async function offer(text,box,what){
    const area=$(`${box}-text`);
    area.value=text;$(box).hidden=false;
    try{await navigator.clipboard.writeText(text);ctx.notify(`${what} copied: paste it into your team's chat.`);}
    catch{area.focus();area.select();ctx.notify(`Select and copy the ${what.toLowerCase()} below.`);}
  }
  async function post(){await offer((await shared(false)).post,"md-post","Plan");}
  // the map veto plan as a picture to post in a team chat, drawn as the Windows app draws it (scoreboard_image.table_png)
  const PICTURE={background:"#0c1624",panel:"#111e30",stripe:"#16263c",text:"#e6edf3",dim:"#8b9bb0",pad:32,row:38,cell:14,name:260,min:760,most:24,bar:4,
    footer:"Made with R6 Match Stats · an unofficial fan project, not endorsed by Ubisoft"};
  function picture(title,lines,rows,accent,percents){
    const P=PICTURE,c=document.createElement("canvas"),g=c.getContext("2d");
    const font=(size,bold)=>`${bold?"700 ":""}${size}px system-ui,"Segoe UI",Roboto,sans-serif`;
    const columns=[...new Set(rows.flatMap(r=>Object.keys(r)))],shown=rows.slice(0,P.most),hidden=Math.max(0,rows.length-P.most);
    const share=v=>typeof v==="number"&&Number.isFinite(v)?Math.min(100,Math.max(0,v)):null;
    const text=(r,col)=>percents.includes(col)&&share(r[col])!==null?`${Math.round(r[col])}%`:r[col]==null||r[col]===""||percents.includes(col)?"—":String(r[col]);
    const measure=(s,f)=>{g.font=f;return g.measureText(s).width;};
    const fit=(s,f,w)=>{if(measure(s,f)<=w)return s;while(s&&measure(s+"…",f)>w)s=s.slice(0,-1);return s+"…";};
    const write=(s,f,x,y,color,align="left",base="top")=>{g.font=f;g.fillStyle=color;g.textAlign=align;g.textBaseline=base;g.fillText(s,x,y);};
    const widths=columns.map((col,i)=>Math.max(measure(col.toUpperCase(),font(13,true)),...shown.map(r=>measure(text(r,col),font(17,i===0))))+2*P.cell);
    if(columns.length)widths[0]=Math.min(widths[0],P.name+2*P.cell);
    const tableWidth=widths.reduce((a,b)=>a+b,0),width=Math.ceil(Math.max(tableWidth+2*P.pad,P.min));
    lines=lines.filter(Boolean);
    const top=P.pad+48+26*lines.length+16,height=top+(columns.length?30+P.row*shown.length:0)+(hidden?30:0)+48+P.pad;
    c.width=width;c.height=height;
    g.fillStyle=P.background;g.fillRect(0,0,width,height);g.fillStyle=accent;g.fillRect(0,0,width,6);
    write(fit(title,font(28,true),width-2*P.pad),font(28,true),P.pad,P.pad,P.text);
    lines.forEach((line,n)=>write(fit(line,font(17),width-2*P.pad),font(17),P.pad,P.pad+48+26*n,P.dim));
    const left=(width-tableWidth)/2;let x=left,y=top;
    columns.forEach((col,i)=>{const label=fit(col.toUpperCase(),font(13,true),widths[i]-2*P.cell);write(label,font(13,true),i?x+widths[i]/2:x+P.cell,y+8,P.dim,i?"center":"left");x+=widths[i];});
    if(columns.length)y+=30;
    shown.forEach((row,n)=>{
      if(n%2===0){g.fillStyle=P.stripe;g.fillRect(left,y,tableWidth,P.row);}
      x=left;
      columns.forEach((col,i)=>{
        const value=text(row,col),middle=y+P.row/2,part=percents.includes(col)?share(row[col]):null;
        if(!i)write(fit(value,font(17,true),widths[i]-2*P.cell),font(17,true),x+P.cell,middle,P.text,"left","middle");
        else{
          write(value,font(17),x+widths[i]/2,middle-(part!==null?3:0),P.text,"center","middle");
          if(part!==null){const start=x+P.cell,end=x+widths[i]-P.cell;g.fillStyle=P.panel;g.fillRect(start,y+P.row-9,end-start,P.bar);if(part){g.fillStyle=accent;g.fillRect(start,y+P.row-9,(end-start)*part/100,P.bar);}}
        }
        x+=widths[i];
      });
      y+=P.row;
    });
    if(hidden)write(`+ ${hidden} more`,font(14),left+P.cell,y+8,P.dim);
    write(P.footer,font(14),width/2,height-P.pad,P.dim,"center","bottom");
    return new Promise((done,fail)=>c.toBlob(blob=>blob?done(blob):fail(Error("This browser couldn't draw the picture.")),"image/png"));
  }
  function table(rows){
    const columns=Object.keys(rows[0]),shown=(c,v)=>v==null?"—":PERCENT.has(c)?`${v}%`:typeof v==="number"&&!Number.isInteger(v)?v.toFixed(2):v;
    return `<div class="table-wrap"><table><thead><tr>${columns.map(c=>`<th scope="col">${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map(r=>`<tr>${columns.map(c=>`<td>${esc(shown(c,r[c]))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  // Scout an opponent, as the Windows app's Match day: the next fixture's opponent first, then every team you've played
  async function scout(extra={}){
    const box=$("md-scout"),token=++scouting;
    if(!box)return;
    if(!ctx.state().matches.length){scouted=null;box.innerHTML='<p class="dim">Confirm matches to scout the teams you\'ve played and plan the map veto.</p>';return;}
    const teams=Object.keys(ctx.state().teams||{});
    const team=$("md-scout-team")?$("md-scout-team").value:scouted?.team??teams[0]??"";
    const report=await ctx.engine("scout",{opponent:$("md-scout-opponent")?.value||scouted?.opponent||"",team,today:localDay(),...extra});
    if(token!==scouting||!document.body.contains(box))return report;
    if(!report.choices.length){scouted=null;box.innerHTML='<p class="dim">No opponents yet: their names come from your replays.</p>';return report;}
    scouted={...report,team};
    const sheets=report.sheets,veto=sheets["Map veto"];
    box.innerHTML=`<div class="md-form"><label>Opponent<select id="md-scout-opponent">${report.choices.map(n=>`<option ${n===report.opponent?"selected":""}>${esc(n)}</option>`).join("")}</select></label><label>Your team<select id="md-scout-team"><option value="">Just you</option>${teams.map(n=>`<option ${n===team?"selected":""}>${esc(n)}</option>`).join("")}</select></label></div><p>${esc(report.headline)}</p>${veto?`<h4>Map veto</h4>${report.vetoAdvice?`<p>${esc(report.vetoAdvice)}</p>`:""}${table(veto)}<p class="dim">Vs them: your record against ${esc(report.opponent)} on that map.</p>`:""}${SCOUT_TABLES.filter(([name])=>sheets[name]).map(([name,about])=>`<h4>${esc(about)}</h4>${table(sheets[name])}`).join("")}${sheets.Meetings&&!sheets["Their players"]?'<p class="dim">Their players: none yet. Track their players too when you add a match against them.</p>':""}${Object.keys(sheets).length?`<div class="exports"><button class="btn" id="md-scout-xlsx">Excel workbook (.xlsx)</button>${veto?'<button class="btn" id="md-scout-png">Map veto picture (.png)</button>':""}<button class="btn" id="md-scout-copy">Copy for Discord</button></div><div id="md-scout-chat" hidden><label>The report, ready to paste<textarea id="md-scout-chat-text" readonly rows="8"></textarea></label></div>`:""}`;
    $("md-scout-opponent").onchange=$("md-scout-team").onchange=()=>safely(()=>scout());
    if($("md-scout-xlsx")){
      $("md-scout-xlsx").onclick=()=>safely(async()=>{const made=await ctx.engine("scout",{opponent:report.opponent,team,today:localDay(),xlsx:true});ctx.download(`${report.file}.xlsx`,Uint8Array.from(atob(made.xlsx),c=>c.charCodeAt(0)),"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");});
      $("md-scout-copy").onclick=()=>safely(()=>offer(report.discord,"md-scout-chat","Report"));
      if(veto)$("md-scout-png").onclick=()=>safely(async()=>{
        const accent=getComputedStyle(document.documentElement).getPropertyValue("--school").trim()||"#52d5f2";
        ctx.download(`${report.vetoFile}.png`,await picture(`Map veto vs ${report.opponent}`,[report.vetoAdvice,`Vs them: your record against ${report.opponent} on that map.`],veto,accent,["Rounds won %","Attack %","Defense %"]),"image/png");
      });
    }
    return report;
  }
  function page(){
    const p=plan();
    $("matchday-content").innerHTML=`<p class="dim">Plan fixtures and record availability explicitly. ${ctx.isDemo()?"Example data stays in the demo workspace.":ctx.isShared()?"Saved to the shared team workspace; refresh to see teammates’ changes.":"Saved on this device; export a backup to move your planning data."}</p><label><input type="checkbox" id="md-visible" ${ui.store.get("r6web.matchdayPanel",true)?"checked":""}> Show match-day panels</label><form id="md-fixture" class="md-form"><label>Opponent<input id="md-opponent" maxlength="180" required></label><label>Your team<input id="md-team" maxlength="180"></label><label>Match date<input id="md-date" type="date" value="${localDay()}" min="2000-01-01" max="2100-12-31" required></label><label>Start time<input id="md-time" type="time" value="19:00" required></label><label>Time zone label<input id="md-zone" value="Central Time" maxlength="180"></label><label>Match type<select id="md-kind"><option>League · BO3</option><option>League · BO5</option><option>League · BO1</option><option>Practice · BO3</option><option>Tournament</option><option>Other</option></select></label><div><button class="btn primary">Save fixture</button></div></form><div id="md-fixtures">${p.fixtures.map((f,i)=>`<div class="saved-match"><span>${esc(f.when.slice(0,16).replace("T"," · "))} · ${esc(f.opponent)}</span><button class="btn small" data-remove-fixture="${i}">Remove fixture</button></div>`).join("")}</div><h3>Roster availability & preparation</h3><form id="md-notes" class="md-form">${roster().map((n,i)=>`<label>${esc(n)}<select data-availability="${i}">${["Unconfirmed","Confirmed","Unavailable"].map(s=>`<option ${(p.availability[n]||"Unconfirmed")===s?"selected":""}>${s}</option>`).join("")}</select></label>`).join("")}<label class="md-span">Preparation notes<textarea id="md-prep" maxlength="10000">${esc(p.notes)}</textarea></label><div><button class="btn primary">Save availability and notes</button></div></form><h3>Scout an opponent</h3><div id="md-scout"><p class="dim">Loading the scouting report…</p></div><h3>Share with your team</h3><div class="exports"><button class="btn" id="md-calendar" title="Every upcoming match, for Google Calendar, Outlook or Apple Calendar">Add to calendar (.ics)</button><button class="btn" id="md-post-plan" title="The next match, who's in and your notes, as one message for Discord or a team chat">Post the plan</button></div><div id="md-post" hidden><label>The plan, ready to paste<textarea id="md-post-text" readonly rows="8"></textarea></label></div><div class="exports"><button class="btn" id="md-export">Export match-day JSON</button><label>Restore match-day JSON<input id="md-import" type="file" accept=".json,application/json"></label></div>`;
    $("md-visible").onchange=()=>{ui.store.set("r6web.matchdayPanel",$("md-visible").checked);panel();};
    $("md-fixture").onsubmit=e=>{e.preventDefault();safely(async()=>{
      const next=structuredClone(plan());next.fixtures.push({id:crypto.randomUUID(),opponent:$("md-opponent").value.trim(),team:$("md-team").value.trim(),when:`${$("md-date").value}T${$("md-time").value}:00`,timezone:$("md-zone").value,kind:$("md-kind").value});
      ctx.state().matchday=validate(next);await ctx.save();page();
    });};
    $("md-fixtures").querySelectorAll("[data-remove-fixture]").forEach(b=>b.onclick=()=>safely(async()=>{plan().fixtures.splice(Number(b.dataset.removeFixture),1);await ctx.save();page();}));
    $("md-notes").onsubmit=e=>{e.preventDefault();safely(async()=>{const names=roster();$("md-notes").querySelectorAll("[data-availability]").forEach(input=>{plan().availability[names[Number(input.dataset.availability)]]=input.value;});plan().notes=$("md-prep").value;await ctx.save();ctx.notify("Availability and preparation notes saved.");});};
    safely(()=>scout());
    $("md-calendar").onclick=()=>safely(calendar);
    $("md-post-plan").onclick=()=>safely(post);
    $("md-export").onclick=()=>ctx.download("R6MatchStats-Matchday.json",JSON.stringify(plan(),null,2));
    $("md-import").onchange=()=>safely(async()=>{const file=$("md-import").files[0];if(!file)return;if(file.size>1000000)throw Error("Choose a match-day backup under 1 MB.");const next=validate(JSON.parse(await file.text()));ctx.state().matchday=next;await ctx.save();page();ctx.notify("Match-day planning restored.");});
  }
  document.addEventListener("r6workspace",refresh);
  document.addEventListener("r6tab",e=>{if(e.detail==="matchday")page();});
  refresh();if(ui.store.get("r6web.tab","report")==="matchday")page();
})();
