/* Charts: a chart asked for in plain English, as the Windows app's Charts page. The bridge reads the request and works
   out the rows (chart_engine, the same Python); this draws them as an SVG, with its colors written in, so the
   picture download looks the same as the page. */
(() => {
  "use strict";
  const ctx=window.R6Workspace, ui=window.R6UI, $=id=>document.getElementById(id), esc=ui.esc, table=window.R6Tables.table;
  if(!ctx)return;
  // The series' colors, in this order and never reused (a ninth line isn't drawn: the table has it): the steps of a
  // color-blind-safe palette made for a dark surface, checked on this page's panel. Side by side, each pair stays
  // apart for color-blind eyes, and each is at least 3:1 against the panel.
  const SERIES=["#338ced","#e76624","#00a888","#d28e05","#e24d8b","#0aac23","#9887ef","#eb6263"];
  const INK={text:"#f2f6fb",dim:"#a8b8ca",grid:"#293b51",panel:"#101d2c",font:"'IBM Plex Sans','Segoe UI',system-ui,sans-serif"};
  const TIME=new Set(["match","day","week","month"]), XLSX="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  const STORED="r6web.chart", SIZE=11, LINE=2;
  let asked=ui.store.get(STORED,""), shown=null, drawing=0;
  async function safely(fn){try{await fn();}catch(e){ctx.notify(ui.problem(e),true);}}

  // ---------------------------------------------------------------- pieces --
  const unique=list=>[...new Set(list)];
  const wide=(s,size=SIZE)=>String(s).length*size*.56;  // about how wide a label is
  const cut=(s,px,size=SIZE)=>{s=String(s);const most=Math.max(3,Math.floor(px/(size*.56)));return s.length>most?s.slice(0,most-1)+"…":s;};
  const text=(x,y,s,{anchor="start",color=INK.dim,size=SIZE,weight=400,base="middle"}={})=>
    `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" fill="${color}" font-size="${size}" font-weight="${weight}" text-anchor="${anchor}" dominant-baseline="${base}">${esc(s)}</text>`;
  const rule=(x1,y1,x2,y2,color=INK.grid,width=1,dash="")=>
    `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${color}" stroke-width="${width}"${dash?` stroke-dasharray="${dash}"`:""}/>`;
  // a bar from `from` to `to` along its length, its data end rounded and its baseline end square
  function bar(vertical,from,to,start,thickness,color){
    const r=Math.min(4,Math.abs(to-from)/2,thickness/2),d=to>=from?1:-1;
    if(Math.abs(to-from)<.5)return "";
    if(!vertical){const [a,b]=[start,start+thickness];
      return `<path d="M${from},${a}H${to-d*r}Q${to},${a} ${to},${a+r}V${b-r}Q${to},${b} ${to-d*r},${b}H${from}Z" fill="${color}"/>`;}
    const [a,b]=[start,start+thickness];  // vertical: `from` and `to` are y, up the page is bigger
    return `<path d="M${a},${from}V${to-d*r}Q${a},${to} ${a+r},${to}H${b-r}Q${b},${to} ${b},${to-d*r}V${from}Z" fill="${color}"/>`;
  }
  // round numbers for an axis from lo to hi: about `count` of them, whole numbers for counts
  function ticks(lo,hi,count,whole){
    if(lo===hi){hi=lo+1;lo=lo>0&&!whole?lo-1:lo;}
    const rough=(hi-lo)/count,size=10**Math.floor(Math.log10(rough)),f=rough/size;
    let step=size*(f>=7.5?10:f>=3.5?5:f>=1.5?2:1);
    if(whole)step=Math.max(1,Math.round(step));
    const out=[];
    for(let v=Math.floor(lo/step)*step;v<=Math.ceil(hi/step)*step+step/2;v+=step)out.push(+v.toFixed(10));
    return out;
  }
  function formatter(c){
    const pct=/%$/.test(c.yLabel)&&!/^Running total/.test(c.title);
    return v=>{
      if(!Number.isFinite(v))return "—";
      const s=c.format===".2f"?v.toFixed(2):c.format==="+d"?`${v>0?"+":""}${Math.round(v)}`:
        c.format===".0f"||c.format==="d"?String(Math.round(v)):String(+v.toFixed(2));
      return pct?`${s}%`:s;
    };
  }
  const short=(name,x)=>x==="match"?String(name).split(",")[0]:String(name);  // "Aug 24, 7:30 PM · Bank": "Aug 24"
  // the legend across the top, for two series or more: a color mark beside each name, the names in text ink
  function legend(names,width){
    if(names.length<2)return {svg:"",height:0};
    let x=0,y=8,svg="";
    names.forEach((name,i)=>{
      const w=14+wide(cut(name,160))+18;
      if(x&&x+w>width){x=0;y+=20;}
      svg+=`<rect x="${x}" y="${y-5}" width="10" height="10" rx="2" fill="${SERIES[i]}"/>`+text(x+14,y,cut(name,160),{color:INK.text});
      x+=w;
    });
    return {svg,height:y+18};
  }
  const frame=(width,height,title,body)=>
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" font-family="${esc(INK.font)}" role="img" aria-label="${esc(title)}"><rect width="${width}" height="${height}" fill="${INK.panel}"/>${body}</svg>`;
  const trendOf=points=>{  // the least-squares line through [x, y] points
    const n=points.length;if(n<3)return null;
    const mx=points.reduce((a,p)=>a+p[0],0)/n,my=points.reduce((a,p)=>a+p[1],0)/n;
    const sxx=points.reduce((a,p)=>a+(p[0]-mx)**2,0);if(!sxx)return null;
    const slope=points.reduce((a,p)=>a+(p[0]-mx)*(p[1]-my),0)/sxx;
    return x=>my+slope*(x-mx);
  };
  // which series the chart draws (eight at most) and a line to say when some are left out
  function seriesOf(c){
    const names=unique(c.rows.map(r=>r.series??"")),drawn=names.slice(0,SERIES.length);
    return {names:drawn,left:names.length>drawn.length?`The first ${drawn.length} of ${names.length} are drawn; the numbers below have them all.`:""};
  }

  // ---------------------------------------------------------------- forms --
  // lines (and an area) along the x: a crosshair and every series' value at the nearest point
  function lines(c,W){
    const {names,left}=seriesOf(c),f=formatter(c),rows=c.rows.filter(r=>names.includes(r.series??""));
    const xs=unique(rows.map(r=>r.x));if(c.x==="match")xs.sort();  // matches by when they were played; days and weeks come in order
    const at=new Map(xs.map((x,i)=>[x,i])),called=new Map(rows.map(r=>[r.x,r.name]));
    const by=names.map(n=>{const m=new Map();rows.filter(r=>(r.series??"")===n).forEach(r=>m.set(at.get(r.x),r.y));return m;});
    const values=rows.map(r=>r.y).concat(c.references.map(r=>r.y),c.zero?[0]:[]);
    const whole=["d","+d"].includes(c.format),grid=ticks(Math.min(...values),Math.max(...values),5,whole);
    const lo=grid[0],hi=grid.at(-1),key=legend(names,W);
    const named=names.length>1&&names.length<=4,m={l:Math.max(...grid.map(v=>wide(f(v))))+14,r:named?Math.min(110,22+Math.max(...names.map(n=>wide(cut(n,88))))):16,t:key.height+10,b:34};
    const H=m.t+260+m.b,pw=W-m.l-m.r,ph=260;
    const X=i=>m.l+(xs.length===1?pw/2:i*pw/(xs.length-1)),Y=v=>m.t+ph-(v-lo)/(hi-lo||1)*ph;
    let svg=key.svg;
    grid.forEach(v=>{svg+=rule(m.l,Y(v),W-m.r,Y(v))+text(m.l-8,Y(v),f(v),{anchor:"end"});});
    const every=Math.max(1,Math.ceil(xs.length/Math.max(2,Math.floor(pw/90))));
    xs.forEach((x,i)=>{if(i%every===0||i===xs.length-1&&xs.length>1&&(xs.length-1)%every>every/2)svg+=text(X(i),H-m.b+16,cut(short(called.get(x),c.x),84),{anchor:i===0&&xs.length>1?"start":i===xs.length-1&&xs.length>1?"end":"middle"});});
    const base=Y(Math.max(lo,Math.min(0,hi)));
    by.forEach((points,s)=>{
      const color=SERIES[s],list=[...points].sort((a,b)=>a[0]-b[0]);
      if(c.kind==="area"&&names.length===1&&list.length>1)
        svg+=`<path d="M${X(list[0][0])},${base}${list.map(([i,v])=>`L${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join("")}L${X(list.at(-1)[0])},${base}Z" fill="${color}" fill-opacity=".2"/>`;
      if(list.length>1)svg+=`<polyline points="${list.map(([i,v])=>`${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(" ")}" fill="none" stroke="${color}" stroke-width="${LINE}" stroke-linejoin="round" stroke-linecap="round"/>`;
      if(c.trend){const t=trendOf(list);if(t&&list.length>1)svg+=rule(X(list[0][0]),Y(t(list[0][0])),X(list.at(-1)[0]),Y(t(list.at(-1)[0])),color,1.5,"6 4");}
      if(xs.length<=30||list.length===1)list.forEach(([i,v])=>{svg+=`<circle cx="${X(i).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="4" fill="${color}" stroke="${INK.panel}" stroke-width="2"/>`;});
    });
    c.references.forEach(r=>{svg+=rule(m.l,Y(r.y),W-m.r,Y(r.y),INK.dim,1,"4 4")+text(m.l+4,Y(r.y)-8,`${r.label} · ${f(r.y)}`);});
    if(named){  // each line named at its end, pushed apart so the names don't overlap
      const ends=by.map((p,s)=>{const last=[...p].sort((a,b)=>a[0]-b[0]).at(-1);return last?{s,y:Y(last[1])}:null;}).filter(Boolean).sort((a,b)=>a.y-b.y);
      ends.forEach((e,i)=>{if(i&&e.y-ends[i-1].y<14)e.y=ends[i-1].y+14;});
      ends.forEach(e=>{svg+=rule(W-m.r+4,e.y,W-m.r+12,e.y,SERIES[e.s],LINE)+text(W-m.r+16,e.y,cut(names[e.s],m.r-14),{color:INK.text});});
    }
    svg+=`<line class="ch-cross" x1="0" y1="${m.t}" x2="0" y2="${m.t+ph}" stroke="${INK.dim}" stroke-width="1" visibility="hidden"/>`;
    const hover=(px,py)=>{
      if(px<m.l-12||px>W-m.r+12||py<m.t-12||py>m.t+ph+12)return null;
      const i=Math.max(0,Math.min(xs.length-1,Math.round(xs.length===1?0:(px-m.l)/pw*(xs.length-1))));
      const lines=names.map((n,s)=>by[s].has(i)?[SERIES[s],n,f(by[s].get(i))]:null).filter(Boolean);
      return {x:X(i),y:Math.max(m.t,py-20),cross:X(i),title:called.get(xs[i]),lines};
    };
    return {svg:frame(W,H,c.title,svg),width:W,height:H,hover,left};
  }

  // bars: across the page for names (maps, operators), up the page for time and for a histogram's bins
  function bars(c,W){
    let {names,left}=seriesOf(c),f=formatter(c),rows=c.rows.filter(r=>names.includes(r.series??""));
    let cats=unique(rows.map(r=>r.x)),called=new Map(rows.map(r=>[r.x,r.name]));
    let value=(x,s)=>rows.find(r=>r.x===x&&(r.series??"")===names[s])?.y;
    const vertical=TIME.has(c.x)||c.kind==="histogram";
    if(c.kind==="histogram"){  // counts of the values in bins: each whole number when there are few, else even steps
      const all=names.map(n=>rows.filter(r=>(r.series??"")===n).map(r=>r.y)),flat=all.flat(),lo=Math.min(...flat),hi=Math.max(...flat);
      const edges=flat.every(Number.isInteger)&&hi-lo<=24?Array.from({length:hi-lo+2},(_,i)=>lo+i):ticks(lo,hi,8,false);
      if(edges.length<2)edges.push(edges[0]+1);
      const bins=edges.slice(0,-1).map((e,i)=>({lo:e,hi:edges[i+1],name:edges[i+1]-e===1&&flat.every(Number.isInteger)?String(e):`${+e.toFixed(2)}–${+edges[i+1].toFixed(2)}`}));
      const counts=all.map(vals=>bins.map((b,i)=>vals.filter(v=>v>=b.lo&&(v<b.hi||i===bins.length-1&&v<=b.hi)).length));
      cats=bins.map(b=>b.name);called=new Map(cats.map(n=>[n,n]));value=(x,s)=>counts[s][cats.indexOf(x)];f=v=>String(Math.round(v));
    }
    if(c.x==="match"&&c.kind!=="histogram")cats.sort();
    const stacked=c.kind==="stacked"&&names.length>1,share=c.kind==="pie";
    const totals=cats.map(x=>names.reduce((a,_,s)=>a+(value(x,s)||0),0));
    const shown=(x,s)=>{const v=value(x,s);if(v==null)return null;return stacked&&c.normalize?100*v/(totals[cats.indexOf(x)]||1):v;};
    const fmt=stacked&&c.normalize?v=>`${Math.round(v)}%`:f;
    const ends=stacked?cats.map((x,i)=>c.normalize?100:totals[i]):cats.flatMap(x=>names.map((_,s)=>shown(x,s))).filter(v=>v!=null);
    const values=ends.concat(stacked?[]:c.references.map(r=>r.y),[0]);
    const whole=["d","+d"].includes(c.format)||c.kind==="histogram",grid=ticks(Math.min(...values),Math.max(...values),vertical?5:4,whole);
    const lo=grid[0],hi=grid.at(-1),key=legend(names,W),groups=stacked?1:names.length;
    const thick=groups>1?12:vertical?Math.max(6,Math.min(28,(W-80)/cats.length-8)):18,band=groups*thick+(groups-1)*2;
    const labelled=c.labels||(!vertical&&names.length===1&&cats.length<=25)||stacked&&!vertical;
    const sum=share?totals.reduce((a,b)=>a+b,0)||1:1;
    const said=(x,s)=>{const v=shown(x,s);return share?`${fmt(v)} · ${Math.round(100*v/sum)}%`:fmt(v);};
    let svg=key.svg,H,hover;
    if(!vertical){
      const labelW=Math.min(W*.38,Math.max(...cats.map(x=>wide(called.get(x))))+18),endRoom=labelled?Math.max(...cats.map((x,i)=>wide(stacked?fmt(c.normalize?100:totals[i]):said(x,0))))+10:12;
      const m={l:labelW,r:endRoom,t:key.height+22,b:12},step=band+10,pw=W-m.l-m.r;
      H=m.t+cats.length*step+m.b;
      const X=v=>m.l+(v-lo)/(hi-lo||1)*pw,zero=X(Math.max(lo,Math.min(0,hi)));
      grid.forEach(v=>{svg+=rule(X(v),m.t-6,X(v),H-m.b,INK.grid)+text(X(v),m.t-14,fmt(v),{anchor:"middle"});});
      cats.forEach((x,i)=>{
        const top=m.t+i*step+5;
        svg+=text(m.l-8,top+band/2,cut(called.get(x),labelW-12),{anchor:"end",color:INK.text});
        if(stacked){let from=zero;names.forEach((_,s)=>{const v=shown(x,s);if(!v)return;const to=from+v/(hi-lo||1)*pw;svg+=`<rect x="${from.toFixed(1)}" y="${top}" width="${Math.max(0,to-from-2).toFixed(1)}" height="${band}" fill="${SERIES[s]}"/>`;from=to;});
          if(labelled)svg+=text(from+4,top+band/2,fmt(c.normalize?100:totals[i]));}
        else names.forEach((_,s)=>{const v=shown(x,s);if(v==null)return;const y=top+s*(thick+2);svg+=bar(false,zero,X(v),y,thick,SERIES[s]);
          if(labelled)svg+=text((v<0?zero:X(v))+4,y+thick/2,said(x,s),{color:INK.text});});  // below zero: beside the zero line, clear of the names
      });
      c.references.forEach(r=>{const late=X(r.y)>m.l+pw/2;  // its name on the side with room
        if(!stacked)svg+=rule(X(r.y),m.t-6,X(r.y),H-m.b,INK.dim,1,"4 4")+text(X(r.y)+(late?-4:4),H-m.b-6,`${r.label} · ${f(r.y)}`,{base:"auto",anchor:late?"end":"start"});});
      hover=(px,py)=>{const i=Math.floor((py-m.t)/step);if(i<0||i>=cats.length||px<0)return null;
        return {x:Math.min(W-20,Math.max(m.l,px)),y:m.t+i*step,title:called.get(cats[i]),lines:names.map((n,s)=>shown(cats[i],s)==null?null:[SERIES[s],n,said(cats[i],s)]).filter(Boolean)};};
    }else{
      const m={l:Math.max(...grid.map(v=>wide(fmt(v))))+14,r:12,t:key.height+12,b:34},ph=240,pw=W-m.l-m.r,step=pw/cats.length;
      H=m.t+ph+m.b;
      const Y=v=>m.t+ph-(v-lo)/(hi-lo||1)*ph,zero=Y(Math.max(lo,Math.min(0,hi)));
      grid.forEach(v=>{svg+=rule(m.l,Y(v),W-m.r,Y(v))+text(m.l-8,Y(v),fmt(v),{anchor:"end"});});
      const every=Math.max(1,Math.ceil(cats.length/Math.max(2,Math.floor(pw/70))));
      cats.forEach((x,i)=>{
        const mid=m.l+step*(i+.5),start=mid-band/2;
        if(i%every===0)svg+=text(mid,H-m.b+16,cut(short(called.get(x),c.x),Math.max(40,step*every-6)),{anchor:"middle"});
        if(stacked){let from=zero;names.forEach((_,s)=>{const v=shown(x,s);if(!v)return;const to=from-v/(hi-lo||1)*ph;svg+=`<rect x="${start.toFixed(1)}" y="${(to+2).toFixed(1)}" width="${band}" height="${Math.max(0,from-to-2).toFixed(1)}" fill="${SERIES[s]}"/>`;from=to;});}
        else names.forEach((_,s)=>{const v=shown(x,s);if(v==null)return;svg+=bar(true,zero,Y(v),start+s*(thick+2),thick,SERIES[s]);
          if(c.labels)svg+=text(start+s*(thick+2)+thick/2,Y(v)-8,said(x,s),{anchor:"middle",color:INK.text});});
      });
      c.references.forEach(r=>{if(!stacked)svg+=rule(m.l,Y(r.y),W-m.r,Y(r.y),INK.dim,1,"4 4")+text(m.l+4,Y(r.y)-8,`${r.label} · ${f(r.y)}`);});
      hover=(px,py)=>{const i=Math.floor((px-m.l)/step);if(i<0||i>=cats.length||py>H-m.b+8)return null;
        return {x:m.l+step*(i+.5),y:Math.max(m.t,py-30),title:c.kind==="histogram"?`${c.xLabel}: ${cats[i]}`:called.get(cats[i]),
          lines:names.map((n,s)=>shown(cats[i],s)==null?null:[SERIES[s],c.kind==="histogram"?`${n||"Matches"}`:n,c.kind==="histogram"?`${shown(cats[i],s)} ${shown(cats[i],s)===1?"match":"matches"}`:said(cats[i],s)]).filter(Boolean)};};
    }
    return {svg:frame(W,H,c.title,svg),width:W,height:H,hover,left};
  }

  // a dot for each player (or match): one color, each dot named beside it, as names carry who's who. Like the Windows
  // app's, neither axis starts at zero: the dots spread over the range they're in.
  function scatter(c,W){
    const rows=c.rows,f=formatter(c),xv=rows.map(r=>r.x),yv=rows.map(r=>r.y);
    const fx=xv.every(Number.isInteger)?v=>String(Math.round(v)):v=>v.toFixed(2);
    const gx=ticks(Math.min(...xv),Math.max(...xv),5,false),gy=ticks(Math.min(...yv),Math.max(...yv),5,false);
    const m={l:Math.max(...gy.map(v=>wide(f(v))))+14,r:16,t:22,b:42},ph=280,pw=W-m.l-m.r,H=m.t+ph+m.b;
    const X=v=>m.l+(v-gx[0])/(gx.at(-1)-gx[0]||1)*pw,Y=v=>m.t+ph-(v-gy[0])/(gy.at(-1)-gy[0]||1)*ph;
    let svg=text(m.l-8,10,c.yLabel,{color:INK.text,anchor:"start"})+text(W-m.r,H-6,c.xLabel,{color:INK.text,anchor:"end",base:"auto"});
    gy.forEach(v=>{svg+=rule(m.l,Y(v),W-m.r,Y(v))+text(m.l-8,Y(v),f(v),{anchor:"end"});});
    gx.forEach(v=>{svg+=rule(X(v),m.t,X(v),m.t+ph)+text(X(v),m.t+ph+14,fx(v),{anchor:"middle"});});
    if(c.trend){const t=trendOf(rows.map(r=>[r.x,r.y]));if(t)svg+=rule(X(gx[0]),Y(t(gx[0])),X(gx.at(-1)),Y(t(gx.at(-1))),INK.dim,1.5,"6 4");}
    const taken=[];
    rows.forEach(r=>{
      const x=X(r.x),y=Y(r.y);
      svg+=`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="${SERIES[0]}" stroke="${INK.panel}" stroke-width="2"/>`;
      const name=cut(r.series??"",110),w=wide(name),right=x+w+10<W,box=[right?x+8:x-8-w,y-7,w,14];
      if(rows.length<=30&&name&&!taken.some(b=>b[0]<box[0]+box[2]&&box[0]<b[0]+b[2]&&b[1]<box[1]+box[3]&&box[1]<b[1]+b[3])){
        taken.push(box);svg+=text(right?x+8:x-8,y,name,{anchor:right?"start":"end",color:INK.text});}
    });
    const hover=(px,py)=>{
      let best=null,d=24;rows.forEach(r=>{const e=Math.hypot(X(r.x)-px,Y(r.y)-py);if(e<d){d=e;best=r;}});
      return best&&{x:X(best.x),y:Y(best.y),title:best.series||"",lines:[[SERIES[0],c.xLabel,fx(best.x)],[SERIES[0],c.yLabel,f(best.y)]]};
    };
    return {svg:frame(W,H,c.title,svg),width:W,height:H,hover,left:""};
  }

  // each group's spread: a box from the lower to the upper quarter, the middle value marked, every value a dot
  function box(c,W){
    const f=formatter(c),cats=unique(c.rows.map(r=>r.x)),vals=cats.map(x=>c.rows.filter(r=>r.x===x).map(r=>r.y).sort((a,b)=>a-b));
    const q=(v,p)=>{const i=(v.length-1)*p,a=Math.floor(i);return v[a]+(v[Math.min(v.length-1,a+1)]-v[a])*(i-a);};
    const stats=vals.map(v=>({n:v.length,min:v[0],q1:q(v,.25),mid:q(v,.5),q3:q(v,.75),max:v.at(-1)}));
    const all=vals.flat(),grid=ticks(Math.min(...all,...(c.zero?[0]:[])),Math.max(...all),5,["d","+d"].includes(c.format));
    const labelW=Math.min(W*.3,Math.max(...cats.map(x=>wide(x)))+18),m={l:labelW,r:16,t:24,b:12},step=44,pw=W-m.l-m.r,H=m.t+cats.length*step+m.b;
    const X=v=>m.l+(v-grid[0])/(grid.at(-1)-grid[0]||1)*pw;
    let svg="";
    grid.forEach(v=>{svg+=rule(X(v),m.t-6,X(v),H-m.b)+text(X(v),m.t-14,f(v),{anchor:"middle"});});
    cats.forEach((x,i)=>{
      const s=stats[i],mid=m.t+i*step+step/2;
      svg+=text(m.l-8,mid,cut(x,labelW-12),{anchor:"end",color:INK.text})+rule(X(s.min),mid,X(s.max),mid,INK.dim,1.5);
      svg+=`<rect x="${X(s.q1).toFixed(1)}" y="${mid-11}" width="${Math.max(2,X(s.q3)-X(s.q1)).toFixed(1)}" height="22" rx="3" fill="${SERIES[0]}" fill-opacity=".25" stroke="${SERIES[0]}" stroke-width="2"/>`;
      vals[i].forEach((v,k)=>{svg+=`<circle cx="${X(v).toFixed(1)}" cy="${(mid+((k%5)-2)*3).toFixed(1)}" r="3" fill="${SERIES[0]}" fill-opacity=".6"/>`;});
      svg+=rule(X(s.mid),mid-13,X(s.mid),mid+13,INK.text,LINE);
    });
    const hover=(px,py)=>{const i=Math.floor((py-m.t)/step);if(i<0||i>=cats.length)return null;const s=stats[i];
      return {x:Math.max(m.l,Math.min(W-20,px)),y:m.t+i*step,title:`${cats[i]} · ${s.n} ${s.n===1?"value":"values"}`,
        lines:[["","Middle",f(s.mid)],["","Middle half",`${f(s.q1)} to ${f(s.q3)}`],["","All",`${f(s.min)} to ${f(s.max)}`]]};};
    return {svg:frame(W,H,c.title,svg),width:W,height:H,hover,left:""};
  }

  // a grid of two groupings, brighter for higher, every value written in its cell
  function heatmap(c,W){
    const f=formatter(c),a=unique(c.rows.map(r=>r.x)),b=unique(c.rows.map(r=>r.x2));
    const [rowsAre,colsAre]=a.length>=b.length?["x","x2"]:["x2","x"],rows=rowsAre==="x"?a:b,cols=rowsAre==="x"?b:a;
    const cell=(r,k)=>c.rows.find(x=>x[rowsAre]===r&&x[colsAre]===k)?.y;
    const ys=c.rows.map(r=>r.y),lo=Math.min(...ys),hi=Math.max(...ys);
    const labelW=Math.min(W*.34,Math.max(...rows.map(r=>wide(r)))+18),m={l:labelW,r:8,t:26,b:30},cw=(W-m.l-m.r)/cols.length,ch=34,H=m.t+rows.length*ch+m.b;
    let svg="";
    cols.forEach((k,j)=>{svg+=text(m.l+cw*(j+.5),m.t-12,cut(k,cw-6),{anchor:"middle",color:INK.text});});
    rows.forEach((r,i)=>{
      svg+=text(m.l-8,m.t+i*ch+ch/2,cut(r,labelW-12),{anchor:"end",color:INK.text});
      cols.forEach((k,j)=>{
        const v=cell(r,k),x=m.l+cw*j,y=m.t+i*ch;
        if(v==null){svg+=text(x+cw/2,y+ch/2,"—",{anchor:"middle"});return;}
        svg+=`<rect x="${(x+1).toFixed(1)}" y="${y+1}" width="${(cw-2).toFixed(1)}" height="${ch-2}" rx="3" fill="${SERIES[0]}" fill-opacity="${(.12+.88*(hi>lo?(v-lo)/(hi-lo):1)).toFixed(2)}"/>`;
        svg+=text(x+cw/2,y+ch/2,f(v),{anchor:"middle",color:INK.text,weight:600});
      });
    });
    svg+=text(m.l,H-10,`Faintest ${f(lo)} · brightest ${f(hi)}`,{base:"auto"});
    const hover=(px,py)=>{const i=Math.floor((py-m.t)/ch),j=Math.floor((px-m.l)/cw);if(i<0||j<0||i>=rows.length||j>=cols.length)return null;
      const v=cell(rows[i],cols[j]);return v==null?null:{x:m.l+cw*(j+.5),y:m.t+i*ch,title:`${rows[i]} · ${cols[j]}`,lines:[[SERIES[0],c.yLabel,f(v)]]};};
    return {svg:frame(W,H,c.title,svg),width:W,height:H,hover,left:""};
  }

  function draw(c,W){
    if(!c.rows.length)return null;
    if(c.kind==="scatter")return scatter(c,W);
    if(c.kind==="box")return box(c,W);
    if(c.kind==="heatmap")return heatmap(c,W);
    if(c.kind==="line"||c.kind==="area")return lines(c,W);
    return bars(c,W);
  }

  // ---------------------------------------------------------------- page --
  // the chart, drawn as wide as its box, with a tooltip that follows the pointer (and a tap); Ask draws its charts too
  function place(c,holder=$("ch-chart")){
    if(!holder)return null;
    const made=draw(c,Math.max(300,Math.floor(holder.clientWidth||720)));
    if(!made){holder.innerHTML="";return null;}
    holder.innerHTML=made.svg+'<div class="ch-tip" role="status" hidden></div>';
    const svg=holder.querySelector("svg"),tip=holder.querySelector(".ch-tip"),cross=svg.querySelector(".ch-cross");
    const move=e=>{
      const box=svg.getBoundingClientRect(),scale=made.width/box.width,at=made.hover((e.clientX-box.left)*scale,(e.clientY-box.top)*scale);
      if(!at){tip.hidden=true;cross?.setAttribute("visibility","hidden");return;}
      if(cross&&at.cross!=null){cross.setAttribute("x1",at.cross);cross.setAttribute("x2",at.cross);cross.setAttribute("visibility","visible");}
      tip.innerHTML=`<b>${esc(at.title)}</b>${at.lines.map(([color,name,value])=>`<div>${color?`<i style="background:${color}"></i>`:""}${esc(name)} <b>${esc(value)}</b></div>`).join("")}`;
      tip.hidden=false;
      const x=at.x/scale,room=holder.clientWidth-tip.offsetWidth-4;
      tip.style.left=`${Math.max(4,Math.min(room,x+12>room?x-tip.offsetWidth-12:x+12))}px`;tip.style.top=`${Math.max(0,at.y/scale-tip.offsetHeight-8)}px`;
    };
    svg.addEventListener("pointermove",move);svg.addEventListener("pointerdown",move);
    svg.addEventListener("pointerleave",()=>{tip.hidden=true;cross?.setAttribute("visibility","hidden");});
    return made;
  }
  function result(c){
    const out=$("ch-out");
    if(!c.request){out.innerHTML="";return;}
    out.innerHTML=`<h3>${esc(c.title)}</h3><p class="dim">${esc(c.about)}</p>${c.notes.map(n=>`<p class="dim">${esc(n)}</p>`).join("")}
      <div class="ch-chart" id="ch-chart"></div><p class="dim" id="ch-left" hidden></p>
      ${c.rows.length?`<div class="exports"><button class="btn" id="ch-png" title="The chart as a picture to post">Picture (.png)</button><button class="btn" id="ch-xlsx">Excel workbook (.xlsx)</button><button class="btn" id="ch-csv">CSV</button><button class="btn" id="ch-copy" title="What the chart shows and its numbers, ready to paste into Discord">Copy for Discord</button></div>
      <div id="ch-chat" hidden><label>The chart's numbers, ready to paste<textarea id="ch-chat-text" readonly rows="8"></textarea></label></div>
      <details class="ch-numbers"><summary>The numbers</summary>${table(c.table)}</details>`:""}`;
    const made=place(c);
    if(made?.left){$("ch-left").textContent=made.left;$("ch-left").hidden=false;}
    if(!c.rows.length)return;
    $("ch-png").onclick=()=>safely(async()=>{
      const picture=draw(c,Math.max(720,Math.min(1100,made?.width||720))),accent=getComputedStyle(document.documentElement).getPropertyValue("--school").trim()||"#52d5f2";
      ctx.download(`${c.file}.png`,await window.R6Pictures.chart(c.title,[c.about],picture.svg,picture.width,picture.height,accent),"image/png");
    });
    $("ch-xlsx").onclick=()=>safely(async()=>{const made=await ctx.engine("chart",{request:c.request,now:ctx.now(),xlsx:true});ctx.download(`${c.file}.xlsx`,Uint8Array.from(atob(made.xlsx),ch=>ch.charCodeAt(0)),XLSX);});
    $("ch-csv").onclick=()=>ctx.download(`${c.file}.csv`,ctx.csv(c.table),"text/csv");
    $("ch-copy").onclick=()=>safely(async()=>{
      const area=$("ch-chat-text");area.value=c.discord;$("ch-chat").hidden=false;
      try{await navigator.clipboard.writeText(c.discord);ctx.notify("Chart copied: paste it into your team's chat.");}
      catch{area.focus();area.select();ctx.notify("Select and copy the chart's numbers below.");}
    });
  }
  async function run(request){
    const mine=++drawing,c=await ctx.engine("chart",{request,now:ctx.now()});
    if(mine!==drawing||!$("ch-out"))return;
    shown=c;asked=c.request||"";ui.store.set(STORED,asked);
    result(c);
  }
  async function page(){
    const box=$("charts-content"),mine=++drawing;
    if(!box)return;
    if(!ctx.state().matches.length){shown=null;box.innerHTML='<p class="dim">Confirm a match on Dashboard to chart your stats: your K/D over time, win rate by map, and more.</p>';return;}
    const c=await ctx.engine("chart",{request:asked,now:ctx.now()});
    if(mine!==drawing||!document.body.contains(box))return;
    shown=c;
    box.innerHTML=`<p class="dim">Ask for a chart in plain English. The same engine as the Windows app's Charts reads it, on this device.</p>
      <form id="ch-form"><label>Your chart<input id="ch-request" maxlength="300" required placeholder="My K/D over time" value="${esc(asked)}"></label><button class="btn primary">Draw it</button></form>
      <div class="exports">${c.examples.map(e=>`<button class="btn small" data-chart="${esc(e)}">${esc(e)}</button>`).join("")}</div><div id="ch-out" aria-live="polite"></div>`;
    $("ch-form").onsubmit=e=>{e.preventDefault();safely(()=>run($("ch-request").value));};
    box.querySelectorAll("[data-chart]").forEach(b=>b.onclick=()=>{$("ch-request").value=b.dataset.chart;safely(()=>run(b.dataset.chart));});
    result(c);
  }
  window.R6Charts={place};
  let resized=0;
  window.addEventListener("resize",()=>{clearTimeout(resized);resized=setTimeout(()=>{if(shown?.rows?.length&&!$("charts").hidden)place(shown);},150);});
  document.addEventListener("r6workspace",()=>{if(!$("charts").hidden)safely(page);});
  document.addEventListener("r6tab",e=>{if(e.detail==="charts")safely(page);});
  // a chart Ask drew ("Change it on Charts"): this page's request, before the tab shows it
  document.addEventListener("r6chart",e=>{asked=String(e.detail||"").trim().slice(0,300);ui.store.set(STORED,asked);});
  if(ui.store.get("r6web.tab","report")==="charts")safely(page);
})();
