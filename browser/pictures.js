/* Pictures to post in a team chat, drawn on a canvas as the Windows app draws them (scoreboard_image.py). */
(() => {
  "use strict";
  const PICTURE={background:"#0c1624",panel:"#111e30",stripe:"#16263c",text:"#e6edf3",dim:"#8b9bb0",pad:32,row:38,cell:14,name:260,min:760,most:24,bar:4,
    footer:"Made with R6 Match Stats · an unofficial fan project, not endorsed by Ubisoft",card:900,tile:92};
  const font=(size,bold)=>`${bold?"700 ":""}${size}px system-ui,"Segoe UI",Roboto,sans-serif`;
  // measuring, cutting short with "…" and writing text on a canvas
  function pen(g){
    const measure=(s,f)=>{g.font=f;return g.measureText(s).width;};
    const fit=(s,f,w)=>{if(measure(s,f)<=w)return s;while(s&&measure(s+"…",f)>w)s=s.slice(0,-1);return s+"…";};
    const write=(s,f,x,y,color,align="left",base="top")=>{g.font=f;g.fillStyle=color;g.textAlign=align;g.textBaseline=base;g.fillText(s,x,y);};
    return {measure,fit,write};
  }
  const png=c=>new Promise((done,fail)=>c.toBlob(blob=>blob?done(blob):fail(Error("This browser couldn't draw the picture.")),"image/png"));
  // a table: a title, a few lines under it, then the rows striped, each percentage over a bar (scoreboard_image.table_png)
  function table(title,lines,rows,accent,percents){
    const P=PICTURE,c=document.createElement("canvas"),g=c.getContext("2d");
    const columns=[...new Set(rows.flatMap(r=>Object.keys(r)))],shown=rows.slice(0,P.most),hidden=Math.max(0,rows.length-P.most);
    const share=v=>typeof v==="number"&&Number.isFinite(v)?Math.min(100,Math.max(0,v)):null;
    const text=(r,col)=>percents.includes(col)&&share(r[col])!==null?`${Math.round(r[col])}%`:r[col]==null||r[col]===""||percents.includes(col)?"—":String(r[col]);
    const {measure,fit,write}=pen(g);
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
    return png(c);
  }
  // a player's card: their name, a line under it, their stats as tiles four to a row, then their personal bests
  // (scoreboard_image.player_card_png)
  function card(name,subtitle,stats,bests,accent){
    const P=PICTURE,c=document.createElement("canvas"),g=c.getContext("2d"),{fit,write}=pen(g);
    const rows=Math.ceil(stats.length/4),bestRows=Math.ceil(bests.length/2),width=P.card;
    const height=P.pad+96+rows*(P.tile+12)+(bests.length?40+bestRows*34:0)+52;
    c.width=width;c.height=height;
    g.fillStyle=P.background;g.fillRect(0,0,width,height);g.fillStyle=accent;g.fillRect(0,0,7,height);
    write(fit(name,font(34,true),width-2*P.pad),font(34,true),P.pad,P.pad,P.text);
    write(fit(subtitle,font(16),width-2*P.pad),font(16),P.pad,P.pad+50,P.dim);
    let y=P.pad+96;
    const tile=(width-2*P.pad-3*12)/4;
    stats.forEach(([label,value],i)=>{
      const x=P.pad+(i%4)*(tile+12),top=y+Math.floor(i/4)*(P.tile+12);
      g.fillStyle=P.panel;g.fillRect(x,top,tile,P.tile);g.fillStyle=accent;g.fillRect(x,top,tile,4);
      write(fit(label.toUpperCase(),font(13),tile-28),font(13),x+14,top+16,P.dim);
      write(value,font(28,true),x+14,top+44,accent);
    });
    y+=rows*(P.tile+12);
    if(bests.length){
      write("PERSONAL BESTS",font(13),P.pad,y+12,P.dim);
      y+=40;
      const half=(width-2*P.pad)/2;
      bests.forEach(([label,value],i)=>{
        const x=P.pad+(i%2)*half,line=y+Math.floor(i/2)*34;
        write(fit(label,font(16),200),font(16),x,line,P.dim);
        write(fit(value,font(16),half-220),font(16),x+210,line,P.text);
      });
    }
    write(P.footer,font(13),width/2,height-P.pad+8,P.dim,"center","bottom");
    return png(c);
  }
  // a chart (an SVG drawn by the Charts page, its colors written in) under its title and a line about it
  function chart(title,lines,svg,svgWidth,svgHeight,accent){
    const P=PICTURE,scale=2,c=document.createElement("canvas"),g=c.getContext("2d"),{fit,write}=pen(g);
    const width=Math.max(P.min,svgWidth+2*P.pad);lines=lines.filter(Boolean);
    const top=P.pad+48+26*lines.length+12,height=top+svgHeight+48+P.pad;
    c.width=width*scale;c.height=height*scale;g.scale(scale,scale);
    g.fillStyle=P.background;g.fillRect(0,0,width,height);g.fillStyle=accent;g.fillRect(0,0,width,6);
    write(fit(title,font(28,true),width-2*P.pad),font(28,true),P.pad,P.pad,P.text);
    lines.forEach((line,n)=>write(fit(line,font(17),width-2*P.pad),font(17),P.pad,P.pad+48+26*n,P.dim));
    write(P.footer,font(13),width/2,height-P.pad+8,P.dim,"center","bottom");
    return new Promise((done,fail)=>{
      const image=new Image();
      image.onload=()=>{g.drawImage(image,(width-svgWidth)/2,top,svgWidth,svgHeight);png(c).then(done,fail);};
      image.onerror=()=>fail(Error("This browser couldn't draw the chart as a picture."));
      image.src="data:image/svg+xml;charset=utf-8,"+encodeURIComponent(svg);
    });
  }
  window.R6Pictures={table,card,chart};
})();
