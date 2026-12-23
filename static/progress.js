'use strict';



class RunningScan {
  constructor(state) {
    this.key = state.key;
    this.samples = [];
    this.ready = this.load();
  }

  async load(){
    if(!/^FrameScout-[\w-]+$/.test(this.key)) return;
    try {
      const response=await fetch('/static/session-'+this.key+'.json');
      if(!response.ok) return;
      const data=await response.json();
      if(data.key!==this.key) return;
      this.data=data;
      const raw=atob(data.codes);
      this.checksums=new Uint32Array(Uint8Array.from(raw,c=>c.charCodeAt(0)).buffer);
      delete this.data.codes;
    } catch { this.data=null; }
  }

  position(url){
    let h=-1;
    for(const c of new TextEncoder().encode(url)){
      h^=c;
      for(let i=0;i<8;i++) h=(h>>>1)^(h&1?0xedb88320:0);
    }
    const index=this.checksums.indexOf((~h)>>>0);
    if(index<0) return null;
    const j=this.data.collisions[url]??this.data.ends.findIndex(n=>n>index);
    const start=this.data.ends[j-1]||0, end=this.data.ends[j];
    return {page:this.data.nodes[j]?.[0],start,end};
  }

  augment(s) {
    if(!this.data || s.pages!==this.data.nodes.length) return s;
    const now=Date.now(), total=this.data.total;
    if(s.phase==='review' || s.review>0) return {...s, image_total:s.photos,image_done:s.review,
      image_remaining:s.photos-s.review,mapping_done:true,eta_seconds:null};
    const pos=s.current?this.position(s.current):null;



    const submitted=Math.max(0,s.requests-(s.running?s.workers:0));
    let done=submitted;
    if(pos) {
      this.lastPage=pos.page;
      const minimum=pos.start-s.workers;
      if(Math.abs(minimum-submitted)<2000){
        this.offset=Math.min(Math.max(this.offset||0,minimum-submitted),pos.end-submitted);
      }
    }
    done=Math.min(total,Math.max(this.lastDone||0,done+(this.offset||0)));
    if(s.phase==='complete') done=total;
    this.lastDone=done;
    if(s.paused || this.samples.length && now-this.samples.at(-1).time>15000) this.samples=[];
    if(!s.paused && s.running && (!this.samples.length || now-this.samples.at(-1).time>800)){
      this.samples.push({time:now,count:s.requests});
    }
    while(this.samples.length>1 && this.samples[0].time<now-120000) this.samples.shift();
    const first=this.samples[0], last=this.samples.at(-1);
    const span=first?(last.time-first.time)/1000:0;
    const initial=s.rate*Math.max(1,s.requests/Math.max(1,s.photos));
    let rate=initial;
    if(span>=8) {
      const measured=(last.count-first.count)*60/span;
      const weight=Math.min(1,span/40);
      rate=measured*weight+initial*(1-weight);
    }
    const remaining=total-done;
    return {...s,image_total:total,image_done:done,image_remaining:remaining,
      estimated_queue:s.phase!=='complete',mapping_done:true,
      eta_seconds:s.running&&!s.paused&&rate>0?remaining*60/rate:null,
      rate:Math.round(rate),current_page:this.lastPage||''};
  }
}

class ScanMonitor {
  constructor(){
    this.history=[];
    this.key=null;
    this.legacy=null;
    this.kind='failed';
    this.offset=0;
    this.sequence=0;
    const coverage=$('page-coverage');
    if(coverage){
      coverage.ontoggle=()=>{if(coverage.open)this.outcomes();};
      for(const b of coverage.querySelectorAll('[data-outcome]')){
        b.onclick=()=>{this.kind=b.dataset.outcome;this.offset=0;this.outcomes();};
      }
    }
  }

  async outcomes(){
    const seq=++this.sequence,kind=this.kind,start=this.offset;
    for(const b of $('coverage-tabs').children)b.setAttribute('aria-pressed',String(b.dataset.outcome===kind));
    const data=await request('list/outcomes?'+new URLSearchParams({kind,offset:start,key:this.key}));
    if(seq!==this.sequence)return;
    const rows=data.items.map(row=>{
      const line=make('div'), label=row.detail||(row.state===3?'Merged alias':row.state===0?'Queued':'Earlier outcome unavailable');
      line.append(make('strong',label),make('span',row.url));
      if(row.destination)line.append(make('span','→ '+row.destination));
      return line;
    });
    $('coverage-rows').replaceChildren(...(rows.length?rows:[make('p','No URLs in this group.')]));
    $('coverage-rows').scrollTop=0;
    const back=make('button','Previous'),next=make('button','Next');
    back.disabled=start===0;next.disabled=start+30>=data.total;
    back.onclick=()=>{this.offset=Math.max(0,start-30);this.outcomes();};
    next.onclick=()=>{this.offset=start+30;this.outcomes();};
    $('coverage-pager').replaceChildren(...(data.total>30?[back,make('span',fmt(start+1)+'–'+fmt(start+rows.length)+' of '+fmt(data.total)),next]:[]));
  }

  async prepare(state) {
    if(state.key!==this.key){
      this.key=state.key;
      this.history=[];
      this.legacy=state.key && state.image_total===undefined ? new RunningScan(state) : null;
      this.lastGraph=null;
      this.lastLoad=0;
      this.phase=null;
    }
    if(this.legacy) await this.legacy.ready;
  }

  async network(s,force=false){
    const stamp=s.key+'-'+s.pages;
    if(this.lastGraph===stamp || this.loadingGraph) return;
    if(!force && s.running && this.lastLoad && Date.now()-this.lastLoad<6000) return;
    this.loadingGraph=true;
    try{
      const data=this.legacy?.data || await request('list/network?full=1&key='+encodeURIComponent(s.key));
      if(this.key!==s.key) return;
      const nodes=Array.isArray(data)?data:data.nodes.map(([url,images,ids])=>({
        url,images,links:ids.map(i=>data.nodes[i][0])
      }));
      this.lastGraph=stamp;
      this.lastLoad=Date.now();
      return nodes;
    } finally { this.loadingGraph=false; }
  }

  duration(seconds){
    if(seconds<60) return '< 1 min';
    const m=Math.max(1,Math.round(seconds/60));
    if(m<60) return m+' min';
    if(m>=2880) return Math.floor(m/1440)+'d '+Math.floor(m%1440/60)+'h';
    return Math.floor(m/60)+'h '+(m%60)+'m';
  }

  clock(seconds){
    const now=new Date(),date=new Date(now.getTime()+seconds*1000);
    const day=date.toDateString()===now.toDateString()?'Today':
      date.toDateString()===new Date(now.getFullYear(),now.getMonth(),now.getDate()+1).toDateString()?
      'Tomorrow':date.toLocaleDateString(undefined,{month:'short',day:'numeric'});
    return day+' · '+date.toLocaleTimeString(undefined,{hour:'2-digit',minute:'2-digit'});
  }

  sparkline(rate){
    const now=Date.now(),history=this.history;
    if(!history.length || now-history.at(-1).time>=1000) history.push({time:now,rate});
    while(history.length>1 && history[0].time<now-120000) history.shift();
    const canvas=$('trend'),ctx=canvas.getContext('2d'), w=canvas.width,h=canvas.height;
    ctx.clearRect(0,0,w,h);
    if(history.length<2) return;
    const low=Math.min(...history.map(p=>p.rate)),high=Math.max(1,...history.map(p=>p.rate));
    const base=low*.90, span=Math.max(high-base,1);
    const duration=Math.max(1,history.at(-1).time-history[0].time);
    ctx.beginPath();
    for(let i=0;i<history.length;i++){
      const point=history[i],x=w-5-(history.at(-1).time-point.time)/duration*(w-10);
      const y=h-5-(point.rate-base)/span*(h-12);
      if(!i) ctx.moveTo(x,y); else ctx.lineTo(x,y);
    }
    ctx.lineJoin='round';ctx.lineCap='round';ctx.lineWidth=3.5;ctx.strokeStyle='#77d9bd';ctx.stroke();
    ctx.lineTo(w-5,h);ctx.lineTo(w-5-(history.at(-1).time-history[0].time)/duration*(w-10),h);
    const shade=ctx.createLinearGradient(0,0,0,h);
    shade.addColorStop(0,'#2fb1904d');shade.addColorStop(1,'#2fb19004');
    ctx.fillStyle=shade;ctx.fill();
    canvas.title='Recent rate · '+fmt(low)+'–'+fmt(high)+' per minute';
  }

  update(state){
    const s=this.legacy?.augment(state) || state;
    const active=s.running && !s.paused && !s.cooling_down, review=s.phase==='review'||(!s.running && s.review>0);
    const total=s.image_total||0, remaining=s.image_remaining;
    const empty=s.phase==='complete' && !s.photos && !total && !s.requests;
    show('queue-status',!empty);
    show('run-metrics',!empty);
    const hasCount=Number.isFinite(remaining);
    const done=s.image_done||0, eta=s.eta_seconds;
    const hasETA=active && remaining>0 && Number.isFinite(eta) && eta>0;
    const provisional=!s.mapping_done && s.phase==='scanning';
    if(this.phase!==s.phase || s.paused) this.history=[];
    this.phase=s.phase;
    this.current=s.current_page||'';
    const article=this.current && s.running && !review;
    show('active-page',article);
    if(article){
      text('active-page-name',this.current);
      $('active-page').title='Show images from '+this.current;
    }
    const phase={starting:'Starting scan',scanning:s.mapping_done?'Downloading images':'Mapping site',
      review:'Comparing images',complete:s.reason?'Limit reached':'Complete',stopped:'Stopped',failed:'Scan ended'};
    text('phase',s.phase==='found'?'Found':empty?'No images discovered':s.paused||s.resumable&&!s.running?'Paused':s.cooling_down?'Waiting to retry':s.checking_hosts?'Checking off-site images':phase[s.phase]||'Starting scan');
    const redirects=(s.page_redirects||0)+(s.page_merged||0),failed=s.page_failed||0;
    const checked=Math.max(s.attempts||0,(s.pages||0)+failed+(s.page_merged||0));
    const found=s.mapping_done&&!s.limit_pages&&!s.limit_images&&!review&&checked?checked:Math.max(checked,s.discovered||0);
    const left=Math.max(0,found-checked);
    const detailed=Number.isFinite(s.page_merged)&&Boolean(workspace);
    const mapped=fmt(s.pages)+(s.pages===1?' page mapped':' pages mapped');
    if($('top-match')){
      show('top-match',Number.isFinite(s.best_score));
      if(Number.isFinite(s.best_score)){
        text('top-match','Best '+s.best_score.toFixed(2)+' / 100');
        $('top-match').classList.toggle('high-score',s.best_score>=80);
        $('top-match').title='Highest visual similarity score across all saved photos. Review the source to confirm.';
      }
    }
    text('stats',s.checking_hosts?'Checking page '+fmt(s.checking_hosts)+' of '+fmt(s.pages):
      mapped+(detailed&&s.discovered?' · '+fmt(checked)+' of '+fmt(found)+' page URLs processed':
        provisional&&s.discovered?' · '+fmt(s.discovered)+' URLs found':''));
    if($('page-coverage')){
      show('page-coverage',detailed&&(redirects||failed||left)&&!empty);
      text('coverage-summary',fmt(redirects)+' redirects or aliases  ·  '+fmt(failed)+' skipped  ·  '+fmt(left)+(left===1?' page URL left':' page URLs left'));
      if(!$('page-coverage').open){
        this.kind=failed?'failed':redirects?'redirects':'pending';this.offset=0;
      }else if(this.lastCount!==checked&&Date.now()-(this.detailsTime||0)>5000){
        this.detailsTime=Date.now();this.lastCount=checked;this.outcomes();
      }
    }
    text('left-label',review?'Comparisons left':'Images left');
    text('left-number',hasCount?(s.estimated_queue?'≈ ':'')+fmt(remaining):'-');
    text('left-note',review?'Saved photos':provisional&&remaining===0?'Still finding pages':provisional?'Queue still growing':s.estimated_queue?'Estimated URLs':'Image URLs');
    text('eta-number',hasETA?this.duration(eta):s.paused?'Paused':s.phase==='complete'?'Done':
      s.running?(remaining===0&&s.mapping_done?'Finishing':'Measuring'):'-');
    text('eta-note',hasETA?this.clock(eta):s.paused?'Resumes with scan':
      s.running?'Waiting for activity':s.phase==='complete'?'Scan finished':'Scan ended');
    if(s.phase==='found'){
      text('eta-number','Found');text('eta-note','Review the match');
    }
    if(s.cooling_down){
      text('eta-number','Waiting');
      text('eta-note','Retry '+this.clock(s.retry_seconds||0).toLowerCase());
    }
    text('pace-number',active?fmt(s.rate||0):'-');
    text('pace-note',review?'Comparisons/min':'URLs/min');
    text('saved-number',fmt(s.photos));
    text('saved-note',bytes(s.bytes)+' saved');
    show('trend',active);
    if(active) this.sparkline(s.rate||0);
    const fraction=total?Math.min(1,done/total):s.phase==='complete'?1:0;
    const percent=provisional&&done===total?'Discovering':fraction===1?'100%':(Math.floor(fraction*1000)/10).toFixed(1)+'%';
    $('progress-meter').style.width=fraction*100+'%';
    $('queue-bar').setAttribute('aria-valuenow',(fraction*100).toFixed(1));
    text('job-percent',hasCount?percent:'-');
    text('queue-text',hasCount?fmt(done)+' of '+fmt(total)+(review?' compared':' URLs checked')+
      (provisional?' so far':''):fmt(s.requests||0)+' URLs requested');
    $('queue-text').title=s.estimated_queue?'Estimated from the mapped links and live request count. Redirects and retries can change the total.':
      'Includes duplicate and failed image requests. Saved images are counted separately.';
    $('progress').classList.toggle('is-paused',Boolean(s.phase!=='found'&&(s.paused||empty||s.cooling_down)));
    if(!s.running) this.current='';
    return this.current;
  }
}
