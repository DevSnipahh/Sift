'use strict';
(() => {
  const palette=['#00e7ff','#fa5ac7','#b18aff','#ffae38','#5dfba6','#598dff','#ffe765','#ff605a'];
  const clamp=(n,lo,hi)=>Math.max(lo,Math.min(hi,n));
  const fmt=new Intl.NumberFormat('en-US');
  const count=(n,label)=>fmt.format(n)+' '+label+(n===1?'':'s');
  const golden=Math.PI*(3-Math.sqrt(5));
  const paths={
    plus:'M5 12h14M12 5v14', minus:'M5 12h14',
    fit:'M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5M9 12h6M12 9v6',
    expand:'M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7',
    shrink:'M20 10h-6V4M14 10l7-7M4 14h6v6M10 14l-7 7',
    back:'M20 12H4M11 5l-7 7 7 7',
    open:'M4 12h16M13 5l7 7-7 7',
    find:'M18 10.5A7.5 7.5 0 1 1 3 10.5a7.5 7.5 0 0 1 15 0ZM16 16l5 5'
  };
  function add(parent,tag,cls='',text=''){
    const el=document.createElement(tag);
    if(cls)el.className=cls;
    if(text)el.textContent=text;
    parent.append(el);
    return el;
  }
  function button(parent,title,icon,fn,caption='',cls=''){
    const el=add(parent,'button',cls);
    el.type='button';
    el.onclick=fn;
    el.title=title;
    el.setAttribute('aria-label',title);
    if(icon){
      const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');
      const path=document.createElementNS(ns,'path');
      svg.setAttribute('viewBox','0 0 24 24');
      svg.setAttribute('aria-hidden','true');
      path.setAttribute('d',paths[icon]);
      svg.append(path);el.append(svg);
    }
    if(caption)el.append(caption);
    return el;
  }
  function nameOf(url){
    try{
      const u=new URL(url), slug=decodeURI(u.pathname).replace(/^\/|\/$/g,'');
      return slug?slug.replace(/^(category|tag|archive)\//,'').replace(/[-_]/g,' ').replaceAll('/',' / '):u.hostname.replace(/^www\./,'')+u.search;
    }catch{return url;}
  }

  window.SiteMap=class SiteMap{
    constructor(canvas,onSelect){
      this.canvas=canvas;
      this.ctx=canvas.getContext('2d');
      this.root=canvas.parentElement;
      this.openPage=onSelect;
      this.root.classList.add('fs-map');
      this.nodes=[]; this.index=new Map(); this.current=''; this.query='';
      this.shown=[]; this.hover=this.selected=-1; this.zoom=1; this.dx=this.dy=0;
      this.pointers=new Map();
      this.toolbar();
      this.events();
      this.resize=new ResizeObserver(()=>this.redraw());
      this.resize.observe(canvas);
      this.update([]);
    }

    toolbar(){
      const head=add(this.root,'div','map-head'), meta=add(head,'div','map-meta');
      this.back=button(meta,'Back to all pages','back',()=>this.local(-1),'All pages');
      this.total=add(meta,'strong'); this.links=add(meta,'span');
      const controls=add(head,'div','map-buttons');
      this.depth=0;this.space=false;
      this.view=button(controls,'Switch to 3D',null,()=>{
        this.space=!this.space;
        this.view.textContent=this.space?'2D':'3D';
        this.view.title=this.space?'Switch to 2D':'Switch to 3D';
        this.view.setAttribute('aria-label',this.view.title);
        this.canvas.title=this.space?'Drag to orbit, Shift-drag to pan':'Drag to pan';
        this.yaw=.44;this.pitch=-.26;
        this.redraw();
      },'3D','depth-switch');
      button(controls,'Zoom out (−)','minus',()=>this.scale(.74));
      button(controls,'Zoom in (+)','plus',()=>this.scale(1.35));
      button(controls,'Fit graph (0)','fit',()=>this.fit());
      this.expand=button(controls,'Expand graph','expand',()=>this.full(!this.expanded));

      const foot=add(this.root,'div','map-foot');
      this.legend=add(foot,'div','map-legend');
      this.legend.title='Colors distinguish groups of linked pages. Larger dots have more connections.';
      for(const color of palette)add(this.legend,'i').style.background=color;
      add(this.legend,'span','','Link groups');
      this.hint=add(foot,'span','map-hint','Drag to pan · Scroll to zoom');
      this.selection=add(foot,'div','map-selection');
      this.selection.setAttribute('aria-live','polite');
      this.title=add(this.selection,'strong');this.detail=add(this.selection,'span');
      const actions=add(foot,'div','map-actions');
      this.find=button(actions,'Jump to next matching page','find',()=>this.nextMatch());
      this.result=add(this.find,'span');
      this.live=button(actions,'Show current page',null,()=>this.jump(this.active),'Scanning','map-live');
      this.open=button(actions,'View images','open',()=>this.openSelected(),'View images','map-view');
      this.open.append(this.open.firstChild);
      this.tip=add(this.root,'div','map-tip'); this.tip.hidden=true;
      this.tipTitle=add(this.tip,'strong'); this.tipInfo=add(this.tip,'span');
      this.message=add(this.root,'div','map-loading');
      this.message.setAttribute('role','status');
    }

    update(rows){
      this.worker?.terminate();
      this.worker=null;
      this.hideTip();
      if(!rows.length){
        this.nodes=[];this.index.clear();this.shown=[];this.selected=this.active=-1;
        this.totalEdges=0;this.message.textContent='Pages appear here as the scan runs.';
        this.sync();this.fit();return;
      }


      const index=new Map(),nodes=[];
      for(const {url,images} of rows){
        if(!url||index.has(url))continue;
        index.set(url,nodes.length);
        nodes.push({i:nodes.length,url,name:nameOf(url),images:images||0,near:new Set(),in:0,degree:0});
      }
      const pairs=[];
      for(const {url,links} of rows){
        const i=index.get(url);
        if(i==null)continue;
        for(const link of links||[]){
          const j=index.get(link);
          if(j==null||j===i)continue;
          nodes[i].near.add(j);nodes[j].near.add(i);
          nodes[j].in++;pairs.push(i,j);
        }
      }
      const n=nodes.length,seen=new Set(),edges=[];
      for(const p of nodes)p.shared=n>24&&p.in>n*.65;
      for(let k=0;k<pairs.length;k+=2){
        const i=pairs[k],j=pairs[k+1],id=Math.max(i,j)*n+Math.min(i,j);
        if(nodes[j].shared||seen.has(id))continue;
        seen.add(id);edges.push(i,j);nodes[i].degree++;nodes[j].degree++;
      }

      if(!edges.length&&pairs.length)for(const p of nodes){
        let size=0;
        for(const j of p.near){edges.push(p.i,j);if(++size>=3)break;}
      }
      const reset=!this.nodes.length||this.nodes[0].url!==nodes[0].url;
      if(reset)this.message.textContent='Mapping '+count(n,'page')+'…';
      const finish=({x,y,group,edges:lines})=>{
        const focus=reset?'':this.nodes[this.selected]?.url;
        this.worker=null;this.message.textContent='';
        this.nodes=nodes;this.index=index;this.totalEdges=pairs.length/2;this.lines=lines;
        let l=Infinity,r=-Infinity,t=Infinity,b=-Infinity;
        for(const p of nodes){
          l=Math.min(l,x[p.i]);r=Math.max(r,x[p.i]);
          t=Math.min(t,y[p.i]);b=Math.max(b,y[p.i]);
        }
        for(const p of nodes){
          p.x=(x[p.i]-(l+r)/2)/(r-l||1);
          p.y=(y[p.i]-(b+t)/2)/(b-t||1);
          if(n===2){p.x=(p.i-.5)*.8;p.y=0;}
          p.group=group[p.i];
          p.color=group[p.i]%palette.length;
          if(n<40)p.color=p.i===0?3:(p.i*5+p.images)%palette.length;
        }
        this.selected=index.get(focus)??-1;
        this.active=index.get(this.current)??-1;
        this.markMatches();this.project();
        if(reset)this.fit();else this.redraw();
      };
      const fallback=()=>{

        const x=[],y=[],group=[];
        for(let i=0;i<n;i++){
          x.push(Math.sqrt(i)*Math.cos(golden*i));
          y.push(Math.sqrt(i)*Math.sin(golden*i));group.push(0);
        }
        finish({x,y,group,edges:edges.slice(0,n*4)});
      };
      if(n===1){fallback();return;}
      try{
        const worker=this.worker=new Worker('/static/graph-worker.js');
        worker.onmessage=e=>{
          if(this.worker!==worker)return;
          worker.terminate();finish(e.data);
        };
        worker.onerror=()=>{
          if(this.worker!==worker)return;
          worker.terminate();fallback();
        };
        const data=Uint32Array.from(edges);
        worker.postMessage({n,edges:data},[data.buffer]);
      }catch{fallback();}
    }

    project(){
      const p=this.nodes[this.selected];
      if(!p){
        this.shown=this.nodes;
        for(const q of this.shown){q.u=q.x;q.v=q.y;}
      }else{
        this.shown=[p,...Array.from(p.near,i=>this.nodes[i])];
        p.u=p.v=0;
        const n=this.shown.length-1;
        for(let k=1;k<=n;k++){
          const q=this.shown[k];
          const angle=n<=10?(k-1)*Math.PI*2/n:golden*k;
          const radius=n<=10 ? .44 : .49*Math.sqrt((k+1)/(n+1));
          q.u=Math.cos(angle)*radius;q.v=Math.sin(angle)*radius;
        }
      }
      this.popular=[...this.shown].sort((a,b)=>b.degree-a.degree);
      this.sync();
    }
    sync(){
      const page=this.nodes[this.selected],local=!!page;
      this.back.hidden=local===false;
      this.total.hidden=local;
      this.total.textContent=count(this.nodes.length,'page');
      this.links.textContent=local?count(page.near.size,'neighbor'):count(this.totalEdges,'link');
      this.legend.hidden=this.hint.hidden=local;
      this.find.hidden=local||!this.query;
      this.result.textContent=count(this.matches?.length||0,'result');
      this.find.disabled=!this.matches?.length;
      this.live.hidden=local||this.active<0||!!this.query;
      this.open.hidden=this.selection.hidden=!local;
      if(local){
        this.title.textContent=this.title.title=page.url;
        this.detail.textContent=this.info(page);
      }
      this.canvas.setAttribute('aria-label',local?'Nearby pages for '+page.url:'Site map, '+this.total.textContent);
    }
    info(p){
      return count(p.images,'image')+' · '+count(p.near.size,'linked page');
    }
    setCurrent(url){
      if(this.current===url)return;
      this.current=url;
      this.active=this.index.get(url)??-1;
      this.live.title=this.active<0?'Show current page':'Scanning '+url;
      this.sync();this.redraw();
    }
    markMatches(){
      this.matches=[];
      for(const p of this.nodes){
        p.match=!!this.query&&p.url.toLowerCase().includes(this.query);
        if(p.match)this.matches.push(p.i);
      }
      this.matchIndex=-1;
    }
    search(text){
      const query=(text||'').trim().toLowerCase();
      if(query===this.query)return;
      this.query=query;this.markMatches();this.local(-1);
    }
    nextMatch(){
      if(this.matches.length)this.jump(this.matches[++this.matchIndex%this.matches.length]);
    }
    local(i){
      if(this.selected<0&&i>=0)this.previous=[this.zoom,this.dx,this.dy];
      this.selected=i;this.hideTip();this.project();
      if(i<0&&this.previous){
        [this.zoom,this.dx,this.dy]=this.previous;this.previous=null;this.redraw();
      }else this.fit();
    }
    openSelected(){
      const p=this.nodes[this.selected];
      if(!p)return;
      if(this.expanded)this.full(false);
      this.openPage(p.url);
    }
    full(flag){
      this.expanded=flag;
      this.root.classList.toggle('map-expanded',flag);
      this.expand.title=flag?'Exit expanded graph (Esc)':'Expand graph';
      this.expand.setAttribute('aria-label',this.expand.title);
      this.expand.querySelector('path').setAttribute('d',paths[flag?'shrink':'expand']);
      this.canvas.focus({preventScroll:true});this.fit();
    }
    fit(){
      this.yaw=.44;this.pitch=-.26;
      this.zoom=1;this.dx=this.dy=0;this.hideTip();this.redraw();
    }
    scale(factor,x=0,y=0){
      const z=clamp(this.zoom*factor,.48,30);
      this.dx=x+(this.dx-x)*z/this.zoom;
      this.dy=y+(this.dy-y)*z/this.zoom;
      this.zoom=z;this.hideTip();this.redraw();
    }
    jump(i){
      const p=this.nodes[i];
      if(!p)return;
      this.zoom=clamp(Math.sqrt(this.shown.length)/9,1,7);
      this.dx=-(p.px??p.u)*this.sx*this.zoom;this.dy=-(p.py??p.v)*this.sy*this.zoom;
      this.hover=i;this.redraw();
    }

    events(){
      const c=this.canvas;
      c.tabIndex=0;
      c.setAttribute('role','application');
      c.setAttribute('aria-description','Arrows browse pages, Enter shows neighbors, V opens the selected images. Plus and minus zoom. Zero fits the graph. Escape returns.');
      c.addEventListener('keydown',e=>{
        if(e.ctrlKey||e.altKey||e.metaKey||!this.shown.length)return;
        const i=this.shown.findIndex(p=>p.i===this.hover),n=this.shown.length;
        switch(e.key){
          case 'ArrowRight':case 'ArrowDown':this.jump(this.shown[(i+1)%n].i);break;
          case 'ArrowLeft':case 'ArrowUp':this.jump(this.shown[i<=0?n-1:i-1].i);break;
          case '+':case '=':this.scale(1.35);break;
          case '-':this.scale(.74);break;
          case '0':this.fit();break;
          case 'v':case 'V':this.openSelected();break;
          case 'Enter':case ' ':
            if(this.hover===this.selected&&this.selected>=0)this.openSelected();
            else this.local(this.hover>=0?this.hover:this.shown[0].i);
            break;
          default:return;
        }
        if(this.hover>=0)c.setAttribute('aria-label',this.nodes[this.hover].url+', '+this.info(this.nodes[this.hover]));
        e.preventDefault();
      });
      this.root.addEventListener('keydown',e=>{
        if(e.key==='Escape'){
          if(this.selected>=0)this.local(-1);
          else if(this.expanded)this.full(false);
          else this.fit();
          e.preventDefault();
        }
      });
      const point=e=>{
        const r=c.getBoundingClientRect();
        return [e.clientX-r.left,e.clientY-r.top];
      };
      c.addEventListener('wheel',e=>{
        if(!this.nodes.length||e.ctrlKey)return;
        e.preventDefault();
        const [x,y]=point(e);
        this.scale(Math.exp(-clamp(e.deltaY*(e.deltaMode?18:1),-200,200)*.002),x-this.w/2,y-this.cy);
      },{passive:false});
      c.addEventListener('pointerdown',e=>{
        if(e.button!==0)return;
        const [x,y]=point(e);
        this.pointers.set(e.pointerId,[x,y]);
        if(this.pointers.size===1){
          this.drag={x,y,orbit:this.space&&!e.shiftKey,yaw:this.yaw,pitch:this.pitch,dx:this.dx,dy:this.dy,hit:this.nearest(x,y)};
        }else this.drag=null;
        c.setPointerCapture(e.pointerId);
      });
      c.addEventListener('pointermove',e=>{
        const [x,y]=point(e);
        if(this.pointers.has(e.pointerId))this.pointers.set(e.pointerId,[x,y]);
        if(this.pointers.size===2){
          const [a,b]=this.pointers.values(),d=Math.hypot(a[0]-b[0],a[1]-b[1]);
          if(this.pinch)this.scale(d/this.pinch,(a[0]+b[0]-this.w)/2,(a[1]+b[1])/2-this.cy);
          this.pinch=d;return;
        }
        const drag=this.drag;
        if(drag){
          if(Math.hypot(x-drag.x,y-drag.y)<4&&!drag.moved)return;
          drag.moved=true;c.style.cursor='grabbing';this.hideTip();
          if(drag.orbit){
            this.yaw=drag.yaw+(x-drag.x)*.008;
            this.pitch=clamp(drag.pitch+(y-drag.y)*.008,-1.55,1.55);
            this.redraw();return;
          }
          this.dx=drag.dx+x-drag.x;this.dy=drag.dy+y-drag.y;this.redraw();
        }else{
          const near=this.nearest(x,y);
          c.style.cursor=near<0?'grab':'pointer';
          if(near!==this.hover){this.hover=near;this.redraw();}
        }
      });
      const release=e=>{
        this.pointers.delete(e.pointerId);
        const drag=this.drag;this.drag=null;this.pinch=0;c.style.cursor='grab';
        if(e.type==='pointerup'&&drag&&!drag.moved){
          if(drag.hit>=0)this.local(drag.hit);
          else if(this.selected>=0)this.local(-1);
        }
      };
      c.addEventListener('pointerup',release);
      c.addEventListener('pointercancel',release);
      c.addEventListener('pointerleave',()=>{this.hideTip();this.redraw();});
    }
    nearest(x,y){
      let id=-1,distance=Infinity;
      const hit=this.shown.length>500?6:11;
      for(const p of this.shown){
        const d=(p.X-x)**2+(p.Y-y)**2;
        if(d<distance&&d<(Math.max(hit,p.r+3))**2){id=p.i;distance=d;}
      }
      return id;
    }
    hideTip(){this.hover=-1;this.tip.hidden=true;}
    tooltip(p){
      if(!p||p.X<0||p.X>this.w||p.Y<0||p.Y>this.h){this.tip.hidden=true;return;}
      this.tipTitle.textContent=p.url;
      this.tipInfo.textContent=this.info(p);
      this.tip.hidden=false;
      const w=this.tip.offsetWidth,h=this.tip.offsetHeight;
      const x=p.X+w+23>this.w?p.X-w-14:p.X+14;
      this.tip.style.left=clamp(x,10,this.w-w-10)+'px';
      this.tip.style.top=clamp(p.Y-h/2,8,this.h-h-8)+'px';
    }
    redraw(){
      if(!this.frame)this.frame=requestAnimationFrame(()=>{this.frame=null;this.draw();});
    }
    draw(){
      const canvas=this.canvas,c=this.ctx;
      const w=this.w=canvas.clientWidth,h=this.h=canvas.clientHeight;
      if(!w||!h)return;
      const dpr=Math.min(devicePixelRatio||1,2);
      if(canvas.width!==Math.round(w*dpr))canvas.width=Math.round(w*dpr);
      if(canvas.height!==Math.round(h*dpr))canvas.height=Math.round(h*dpr);
      c.setTransform(dpr,0,0,dpr,0,0);c.clearRect(0,0,w,h);
      const n=this.shown.length;
      if(!n)return;
      const local=this.selected>=0,focus=this.nodes[this.hover];
      const z=this.zoom,visible=p=>p.X>-15&&p.X<w+15&&p.Y>-15&&p.Y<h+15;
      const top=66,bottom=local?88:63,height=h-top-bottom,width=w-86;
      this.cy=top+height/2;
      this.sx=Math.min(width,height*(n<12?1.13:2.1));
      this.sy=Math.min(height,width*1.65);
      this.dx=clamp(this.dx,-this.sx*z*.5,this.sx*z*.5);
      this.dy=clamp(this.dy,-this.sy*z*.5,this.sy*z*.5);
      const base=clamp(Math.sqrt(this.sx*this.sy/n)*.102,.52,7);
      const colors=palette.map(()=>[]),faded=[];
      const query=this.query&&!local;
      const target=Number(this.space);
      this.depth+=(target-this.depth)*(matchMedia('(prefers-reduced-motion: reduce)').matches?1:.18);
      if(Math.abs(this.depth-target)>.002)this.redraw();else this.depth=target;
      const co=Math.cos(this.yaw||0),si=Math.sin(this.yaw||0),cp=Math.cos(this.pitch||0),sp=Math.sin(this.pitch||0);
      for(const p of this.shown){
        const height=p.i===this.selected?0:.19*Math.sin(p.group*golden)+.10*Math.cos(p.i*golden);
        const depth=height*co-p.u*si;
        const perspective=1/(1-.62*(depth*cp+p.v*sp)*this.depth);
        p.px=(p.u+this.depth*(p.u*co+height*si-p.u))*perspective;
        p.py=(p.v+this.depth*(p.v*cp-depth*sp-p.v))*perspective;
        p.X=w/2+this.dx+p.px*this.sx*z;p.Y=this.cy+this.dy+p.py*this.sy*z;
        const degree=p.shared?Math.min(45,p.degree):p.degree;
        const radius=base*(.63+Math.log2(1+degree)*.104)+Math.min(3,Math.sqrt(degree)*.108);
        p.r=p.i===this.selected?10:clamp(radius*perspective*Math.pow(z,.48),.65,10);
        if(!visible(p))continue;
        if((focus&&focus!==p&&!focus.near.has(p.i))||(!focus&&query&&!p.match))faded.push(p);
        else colors[p.color].push(p);
      }
      const line=(a,b)=>{c.moveTo(a.X,a.Y);c.lineTo(b.X,b.Y);};
      c.lineWidth=n>600 ? .71 : 1;
      if(local){
        const center=this.nodes[this.selected];
        c.beginPath();
        const stride=Math.ceil(n/210);
        for(let k=1;k<n;k+=stride)line(center,this.shown[k]);
        c.strokeStyle=n>100?'#90bce13d':'#9ec6e860';c.stroke();
      }else{
        const lines=this.lines;
        for(let pass=0;pass<2;pass++){
          c.beginPath();
          for(let k=0;k<lines.length;k+=2){
            const a=this.nodes[lines[k]],b=this.nodes[lines[k+1]];
            if((a.group===b.group)!==(pass===1))continue;
            if((a.X<0&&b.X<0)||(a.Y<0&&b.Y<0)||(a.X>w&&b.X>w)||(a.Y>h&&b.Y>h))continue;
            line(a,b);
          }
          c.strokeStyle=focus||query?'#8aa5c214':pass===0?'#9ac7e427':n>400?'#a1bdd96f':'#adcbea72';
          c.stroke();
        }
      }
      if(focus){
        c.beginPath();
        let k=0;
        const stride=Math.ceil(focus.near.size/240);
        for(const j of focus.near){
          if(local&&j!==this.selected&&!this.nodes[this.selected].near.has(j))continue;
          if(k++%stride===0)line(focus,this.nodes[j]);
        }
        c.strokeStyle=focus.near.size>80?'#94d4ed32':'#94d4ed9a';c.lineWidth=1;c.stroke();
      }
      function dots(points,color){
        c.beginPath();
        for(const p of points){
          c.moveTo(p.X+p.r,p.Y);c.arc(p.X,p.Y,p.r,0,Math.PI*2);
        }
        c.fillStyle=color;c.fill();
      }
      dots(faded,'#405069');
      colors.forEach((list,k)=>{
        c.shadowBlur=n<1500?9:0;c.shadowColor=palette[k];
        dots(list,palette[k]);
      });
      c.shadowBlur=0;
      const outline=(p,color,r)=>{
        c.beginPath();c.arc(p.X,p.Y,r,0,Math.PI*2);
        c.strokeStyle=color;c.lineWidth=1.6;c.stroke();
      };
      if(query&&this.matches.length<150)for(const i of this.matches){
        const p=this.nodes[i];if(visible(p))outline(p,'#ffdea2',p.r+2);
      }
      const active=this.nodes[this.active];
      const showLive=active&&(!local||this.selected===this.active||this.nodes[this.selected].near.has(this.active));
      if(showLive){
        const r=Math.max(active.r,4);
        c.beginPath();c.arc(active.X,active.Y,r+10,0,Math.PI*2);c.fillStyle='#57ffcb37';c.fill();
        outline(active,'#70ffd6',r+5);
        c.beginPath();c.arc(active.X,active.Y,r,0,Math.PI*2);c.fillStyle='white';c.fill();
      }
      if(local)outline(this.nodes[this.selected],'#e1f4ff',14);
      if(focus)outline(focus,'white',focus.r+3);
      if(!this.drag?.moved)this.labels(showLive?active:null,focus);
      this.tooltip(focus);
    }
    labels(active,focus){
      const c=this.ctx,local=this.selected>=0;
      const labels=[],limit=clamp(Math.floor(this.sx*this.sy/57000)*Math.sqrt(this.zoom),2,18);
      const seen=new Set(),highlight=this.nodes[this.selected];
      c.font='500 11.5px "Segoe UI",system-ui,sans-serif';
      c.textBaseline='middle';c.textAlign='center';c.lineJoin='round';c.lineWidth=4;
      for(const p of [active,highlight,...this.popular]){
        if(!p||seen.has(p.i)||p===focus)continue;
        seen.add(p.i);
        if(focus&&!focus.near.has(p.i)&&p!==active||this.query&&!local&&!p.match&&p!==active)continue;
        if(p.X<5||p.X>this.w-5||p.Y<40||p.Y>this.h-45)continue;
        const x=p.X,y=p.Y+p.r+(p===active?20:13);
        const s=p.name.length>23?p.name.slice(0,21).trim()+'…':p.name;
        const text=s.charAt(0).toUpperCase()+s.slice(1);
        const width=c.measureText(text).width/2+4;
        if(x-width<4||x+width>this.w-4||y>this.h-(local?65:46))continue;
        if(labels.some(q=>Math.abs(q.x-x)<q.width+width+20&&Math.abs(q.y-y)<43))continue;
        labels.push({x,y,width});
        c.fillStyle='#111927da';c.beginPath();c.roundRect(x-width,y-9,width*2,18,4);c.fill();
        c.fillStyle=p===active?'#a3ffe0':'#dae5f4';c.fillText(text,x,y);
        if(labels.length>=limit)break;
      }
    }
  };
})();
