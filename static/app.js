'use strict';
const $ = id => document.getElementById(id);
const show = (id, on) => { $(id).hidden = !on; };
const text = (id, value) => { $(id).textContent = value; };
function make(tag, label, cls) {
  const element = document.createElement(tag);
  if (label != null) element.textContent = label;
  if (cls) element.className = cls;
  return element;
}
function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns,'svg'), use = document.createElementNS(ns,'use');
  svg.setAttribute('aria-hidden','true');
  use.setAttribute('href','/static/icons.svg#'+name);
  svg.append(use);
  return svg;
}
document.querySelectorAll('[data-icon]').forEach(x=>x.replaceWith(icon(x.dataset.icon)));
const fmt = n => Number(n).toLocaleString('en-US');
const bytes = n => n < 1048576 ? Math.ceil(n/1024)+' KB' : n < 1073741824 ?
    (n/1048576).toFixed(1)+' MB' : (n/1073741824).toFixed(2)+' GB';
let noticeTimer;
function notify(msg) {
  text('toast', msg); show('toast',true);
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(()=>show('toast',false),5000);
}
async function request(path, data, base='api/') {
  const options = {};
  if (data !== undefined) {
    const file = data instanceof Blob;
    options.method = 'POST';
    options.headers = {'X-FrameScout':'1', 'Content-Type':file?'application/octet-stream':'application/json'};
    options.body = file?data:JSON.stringify(data);
  }

  const response = await fetch(['workspaces','pair'].includes(path)?'/api/'+path:base+path,options);
  const json = await response.json().catch(()=>({error:'The local app did not respond.'}));
  if (!response.ok) throw Object.assign(new Error(json.error || 'Could not complete the request.'),{status:response.status});
  return json;
}
window.addEventListener('unhandledrejection', event=>{
  notify(event.reason?.message || 'Something went wrong.'); event.preventDefault();
});
const tabFromURL=()=>({'#map':'pages','#activity':'activity'}[location.hash]||'photos');
let ref={}, job={phase:'idle'}, tab=tabFromURL(), pageFilter='', whole=true;
let pendingCrop=null, anchor=null, latest=0, polling=false, shuttingDown=false, workspace='';
const offsets = {pages:0,photos:0};
const action = (name,data={})=>request('action/'+name,data);
const canResume=()=>Boolean(workspace && job.resumable && !job.running);
const busy = ()=>Boolean(job.running || canResume() || job.locked);
const hasJob = ()=>Boolean(job.key);
const workspacePath=id=>'/w/'+encodeURIComponent(id)+'/';
function searchStatus(s){
  if(s.phase==='found')return 'Found';
  if(s.paused || s.phase==='suspended')return 'Paused';
  if(s.cooling_down)return 'Waiting to retry';
  if(s.running)return s.phase==='review'?'Comparing':'Scanning';
  if(s.resumable)return 'Ready to resume';
  if(s.phase==='complete' && !s.photos)return 'No images';
  return ({complete:'Complete',stopped:'Stopped',failed:'Interrupted'})[s.phase]||'Draft';
}
function searchCaption(title,subtitle,item){
  const state=searchStatus(item);
  const url=item.url||(item.id?'Search '+item.id.slice(-5):'New search');
  title.textContent=title.title=url;
  const top=Number.isFinite(item.best_score)?' · Best '+item.best_score.toFixed(2):'';
  subtitle.textContent=state+(item.has_job||item.key?' · '+fmt(item.photos||0)+' images':'')+top;
  subtitle.title=subtitle.textContent;
  subtitle.dataset.state=state;
}
function updateSearchSummary(){
  if(!workspace)return;
  const title=job.url||$('url').value.trim()||'Untitled search';
  searchCaption($('search-title'),$('search-status'),{...job,url:title});
  $('switch-search').setAttribute('aria-label','Switch searches. Current search '+title+', '+$('search-status').textContent);
  document.title=title+' · Sift';
}
function setThumb(container,src){
  const el=src?make('img'):icon('search');
  if(src){el.alt='';el.loading='lazy';el.onerror=()=>el.replaceWith(icon('search'));el.src=src;}
  container.replaceChildren(el);
}
function drawSearches({items,path}){
  const list=$('search-items');
  const old=new Map(Array.from(list.children,node=>[node.dataset.id,node]));
  items.forEach((item,i)=>{
    const here=item.id===workspace;
    let node=old.get(item.id);
    if(!node){
      node=make('div',null,'search-item');node.dataset.id=item.id;
      const link=make('a',null,'search-link'), other=make('a',null,'other-tab');
      link.href=other.href=workspacePath(item.id);
      if(here){
        link.setAttribute('aria-current','page');
        link.onclick=e=>{if(!e.ctrlKey&&!e.metaKey&&!e.shiftKey){e.preventDefault();searchMenu(false,true);}};
      }
      const thumb=make('span',null,'search-thumb'),caption=make('span',null,'search-caption');
      setThumb(thumb,item.size?link.href+'api/preview':'');
      caption.append(make('strong'),make('span',null,'search-stats'));
      link.append(thumb,caption);
      other.target='_blank';other.rel='noopener';other.append(icon('external'));
      other.title='Open in a new tab';
      other.setAttribute('aria-label','Open '+(item.url||'search')+' in a new tab');
      const remove=make('button',null,'delete-search');
      remove.type='button';
      remove.append($('trash-icon').content.cloneNode(true));
      node.append(link,other,remove);
    }
    const remove=node.querySelector('.delete-search');
    remove.disabled=!!item.running;
    remove.title=item.running?'Stop this search before deleting it.':'Delete search';
    remove.setAttribute('aria-label','Delete '+(item.url||'search '+item.id.slice(-5)));
    remove.onclick=()=>confirmDelete(item);
    searchCaption(node.querySelector('strong'),node.querySelector('.search-stats'),item);
    if(list.children[i]!==node)list.insertBefore(node,list.children[i]||null);
  });
  while(list.children.length>items.length)list.lastChild.remove();
  text('search-count',fmt(items.length));
  const active=items.filter(s=>s.running&&!s.paused).length;
  text('active-count',active?fmt(active)+' running':'');
  text('save-path',path||'Saved on this computer');
  $('save-path').title=path||'';
}
let deletion=null, deleting=false;
function confirmDelete(item){
  if(item.running||deleting)return;
  deletion=item;
  text('delete-target',item.url||'Search '+item.id.slice(-5));
  const detail=item.has_job?searchStatus(item)+' · '+fmt(item.photos)+' images':'Draft';
  text('delete-stats',detail+(item.id===workspace?' · Current search':''));
  setThumb($('delete-thumb'),item.size?workspacePath(item.id)+'api/preview':'');
  show('delete-error',false);
  searchMenu(false);
  $('delete-dialog').showModal();
}
function leaveDeletedSearch(fallback){
  shuttingDown=true;
  try{sessionStorage.removeItem('draft:'+workspace);}catch{}
  workspace='';
  location.replace(fallback?workspacePath(fallback):'/');
}
$('delete-cancel').onclick=()=>$('delete-dialog').close();
$('delete-dialog').oncancel=e=>{if(deleting)e.preventDefault();};
$('delete-dialog').onclose=()=>{
  deletion=null;
  if(!shuttingDown)$('switch-search').focus({preventScroll:true});
};
$('delete-confirm').onclick=async()=>{
  if(deleting||!deletion)return;
  const {id,url,photos,has_job}=deletion;
  deleting=$('delete-confirm').disabled=$('delete-cancel').disabled=true;
  text('delete-confirm','Deleting…');
  try{
    const result=await request('delete',{confirm:id,url,photos,has_job},workspacePath(id)+'api/');
    if(result.deleted!==id)throw new Error('Deletion could not be confirmed. Refresh the search list.');
    try{sessionStorage.removeItem('draft:'+id);}catch{}
    if(result.warning)window.alert(result.warning);
    if(id===workspace){leaveDeletedSearch(result.fallback);return;}
    $('search-items').replaceChildren();
    $('delete-dialog').close();
    notify('Search deleted.');
  }catch(e){
    text('delete-error',e.message);
    show('delete-error',true);
  }finally{
    deleting=$('delete-confirm').disabled=$('delete-cancel').disabled=false;
    text('delete-confirm','Delete search');
  }
};
let loadingSearches=false;
async function loadSearches(){
  if(!workspace||loadingSearches||$('search-list').hidden)return;
  loadingSearches=true;
  try{drawSearches(await request('workspaces'));}
  finally{loadingSearches=false;}
}
function searchMenu(open,focus=false){
  show('search-list',open);
  $('switch-search').setAttribute('aria-expanded',String(open));
  if(open)loadSearches();
  else if(focus)$('switch-search').focus({preventScroll:true});
}
$('switch-search').onclick=()=>searchMenu($('search-list').hidden);
$('searches').onkeydown=e=>{
  if(e.key==='Escape'){searchMenu(false,true);return;}
  if(!['ArrowDown','ArrowUp'].includes(e.key))return;
  e.preventDefault();
  if($('search-list').hidden){searchMenu(true);return;}
  const links=Array.from(document.querySelectorAll('.search-link'));
  const i=links.indexOf(document.activeElement);
  if(links.length)links[e.key==='ArrowDown'?(i+1)%links.length:i<=0?links.length-1:i-1].focus();
};
document.addEventListener('click',e=>{
  if(!e.target.closest('#search-list,#switch-search'))searchMenu(false);
});
document.addEventListener('focusin',e=>{if(!e.target.closest('#searches'))searchMenu(false);});
$('new-search').onclick=async()=>{
  $('new-search').disabled=true;
  try{
    const {id}=await request('workspaces',{});
    if(!id)throw new Error('Could not create a new search.');
    location.assign(workspacePath(id));
  }catch(e){$('new-search').disabled=false;throw e;}
};
$('url').oninput=updateSearchSummary;

const partialSetup=['url','max-pages','max-images','workers','delay','sitemap','external','extra-parser','originals'];
window.addEventListener('pagehide',()=>{
  if(!workspace)return;
  try{
    const key='draft:'+workspace;
    if(hasJob())sessionStorage.removeItem(key);
    else{
      const values=partialSetup.map(id=>$(id).type==='checkbox'?$(id).checked:$(id).value);
      sessionStorage.setItem(key,JSON.stringify({whole,values}));
    }
  }catch{}
});
function restoreDraft(){
  try{
    const draft=JSON.parse(sessionStorage.getItem('draft:'+workspace));
    if(!draft || draft.values.length!==partialSetup.length)return;
    partialSetup.forEach((id,i)=>{
      if($(id).type==='checkbox')$(id).checked=draft.values[i];
      else $(id).value=draft.values[i];
    });
    scope(draft.whole);updateSearchSummary();
  }catch{}
}
window.addEventListener('pageshow',event=>{
  if(event.persisted){$('new-search').disabled=false;poll(true);}
});
function box(id, coords, size) {
  show(id, !!coords);
  if (!coords) return;
  const [x,y,r,b] = coords, [w,h] = size;
  Object.assign($(id).style, {left:100*x/w+'%',top:100*y/h+'%',
      width:100*(r-x)/w+'%',height:100*(b-y)/h+'%'});
}
function setReference(info, reload=true) {
  ref = info;
  show('empty-photo',!ref.size); show('loaded-photo',ref.size); show('tools',ref.size);
  $('choose').classList.toggle('ready',Boolean(ref.size));
  $('choose').title = ref.size ? 'Choose a different image' : 'Choose a reference image';
  if (ref.size && reload) $('reference').src='api/preview?t='+Date.now();
  if (!ref.size) $('reference').removeAttribute('src');
  if(workspace && reload){
    setThumb($('search-thumb'),ref.size?$('reference').src:'');
    $('search-items').replaceChildren();
  }
  box('highlight',ref.crop,ref.size);
  text('ref-note',ref.size ? (ref.crop?'Selected area':'Full image')+'  ·  '+(ref.crop?
    [ref.crop[2]-ref.crop[0],ref.crop[3]-ref.crop[1]]:ref.size).join(' × ')+' px' : 'Optional for mapping the site.');
  show('review', ref.size && job.photos && !busy());
}
async function upload(file) {
  if (!file || busy()) return;
  if (file.size>24*1024*1024) return notify('Choose an image under 24 MiB.');
  $('inputs').disabled=true; $('start').disabled=true;
  try { setReference(await request('reference',file)); }
  finally { $('inputs').disabled=busy(); $('start').disabled=false; $('file').value=''; }
}
$('choose').onclick=()=>$('file').click();
$('file').onchange=e=>upload(e.target.files[0]);
for(const type of ['dragenter','dragover','dragleave','drop']) {
  $('choose').addEventListener(type,event=>{
    event.preventDefault();
    $('choose').classList.toggle('drag',type==='dragenter'||type==='dragover');
    if(type==='drop') upload(event.dataTransfer.files[0]);
  });
}
document.addEventListener('paste',e=>{
  if(e.clipboardData.files.length){e.preventDefault(); upload(e.clipboardData.files[0]);}
});
$('paste').onclick=async()=>{
  try {
    for(const entry of await navigator.clipboard.read()){
      const type=entry.types.find(t=>t.startsWith('image/'));
      if(type) return upload(await entry.getType(type));
    }
  } catch {}
  notify('Copy a picture, then press Ctrl+V to paste it here.');
};
$('remove').onclick=async()=>setReference(await action('remove'));
function cropDialog(face) {
  $('crop-image').style.width='min(560px, '+(54*ref.size[0]/ref.size[1])+'vh)';
  $('crop-image').src=$('reference').src;
  pendingCrop=face && ref.face ? ref.face : ref.crop;
  text('crop-tip',face ? (ref.face?'Check the suggested face. Drag to replace the selection.':
    'No clear face detected. Drag to select it manually.'):'Drag over the part you want to compare. Include some surrounding detail.');
  box('selection',pendingCrop,ref.size);
  $('crop-dialog').showModal();
}
$('face').onclick=()=>cropDialog(true);
$('crop').onclick=()=>cropDialog(false);
$('reset-crop').onclick=()=>{pendingCrop=null;box('selection',null);};
$('apply-crop').onclick=async()=>{
  try { setReference(await request('crop',{box:pendingCrop}),false); $('crop-dialog').close(); }
  catch(e) { text('crop-tip',e.message); }
};
function position(e){
  const r=$('crop-image').getBoundingClientRect();
  const relative=[(e.clientX-r.left)/r.width,(e.clientY-r.top)/r.height];
  return relative.map((v,i)=>Math.round(Math.max(0,Math.min(1,v))*ref.size[i]));
}
$('crop-image').onpointerdown=e=>{
  e.preventDefault(); anchor=position(e); e.currentTarget.setPointerCapture(e.pointerId);
};
$('crop-image').onpointermove=e=>{
  if (!anchor) return;
  const [x,y]=position(e),[a,b]=anchor;
  pendingCrop=[Math.min(x,a),Math.min(y,b),Math.max(x,a),Math.max(y,b)];
  box('selection',pendingCrop,ref.size);
};
$('crop-image').onlostpointercapture=()=>{anchor=null;};
document.querySelectorAll('.close').forEach(b=>b.onclick=()=>b.closest('dialog').close());
$('help').onclick=()=>$('guide').showModal();
async function pairing(reset=false){
  const {code}=await request('pair',{reset});
  $('pair-code').value=code;
  $('pair-copy').textContent='Copy code';
  text('pair-port',location.origin);
  if(!$('browser-panel').open)$('browser-panel').showModal();
}
$('browser-mode').onclick=()=>pairing();
$('pair-reset').onclick=()=>pairing(true);
$('browser-panel').onclose=()=>{$('pair-code').value='';};
$('pair-copy').onclick=async()=>{
  try{
    await navigator.clipboard.writeText($('pair-code').value);
    text('pair-copy','Copied');
  }catch{
    $('pair-code').focus();$('pair-code').select();text('pair-copy','Press Ctrl+C');
  }
};
$('new-address').onclick=()=>{
  const found=(job.error||'').match(/Destination (https?:\/\/[^\s]+)/);
  $('destination').value=found?found[1]:job.url;
  $('address-panel').showModal();
};
$('address-form').onsubmit=async e=>{
  e.preventDefault();
  const {id}=await action('retarget',{url:$('destination').value});
  if(id)location.assign(workspacePath(id));
};
function scope(full){
  whole=full;
  $('full').setAttribute('aria-pressed',String(full));
  $('limited').setAttribute('aria-pressed',String(!full));
  show('limits',!full); show('scope-note',full);
  $('max-pages').disabled=$('max-images').disabled=full;
}
$('full').onclick=()=>scope(true);
$('limited').onclick=()=>scope(false);
scope(true);

const liveFields=$('speed-fields').cloneNode(true);
liveFields.id='live-speed-fields';
for(const input of liveFields.querySelectorAll('input')) input.id='live-'+input.id;
$('speed-title').after(liveFields);
function speedValues(prefix=''){
  return {workers:+$(prefix+'workers').value,delay:+$(prefix+'delay').value};
}
function restoreSettings(state){
  if(state.url) $('url').value=state.url;
  scope(!state.limit_pages && !state.limit_images);
  if(!whole){
    $('max-pages').value=state.limit_pages||'';
    $('max-images').value=state.limit_images||'';
  }
  $('sitemap').checked=state.use_sitemap??true;
  $('external').checked=state.external_images??false;
  $('extra-parser').checked=state.use_extra_parser??true;
  $('originals').checked=state.originals??false;
}
function speedPanel(open,returnFocus=false){
  show('speed-options',open);
  $('speed').setAttribute('aria-expanded',String(open));
  if(open){
    $('live-workers').value=$('workers').value;
    $('live-delay').value=$('delay').value;
    $('live-workers').focus({preventScroll:true});
    $('live-workers').select();
    $('speed-options').scrollIntoView({block:'nearest'});
  }else if(returnFocus) $('speed').focus({preventScroll:true});
}
$('speed').onclick=()=>speedPanel($('speed-options').hidden);
$('cancel-speed').onclick=()=>speedPanel(false,true);
document.addEventListener('click',e=>{
  if(!$('speed-options').hidden && !e.target.closest('#speed-control')) speedPanel(false);
});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape' && !$('speed-options').hidden){e.preventDefault();speedPanel(false,true);}
});
$('speed-options').onsubmit=async e=>{
  e.preventDefault();
  $('apply-speed').disabled=true;
  try{
    const state=await action('speed',speedValues('live-'));
    if(state.key!==job.key) return;
    speedPanel(false,true);
    render(state);
    notify('Download speed updated.');
  }finally{$('apply-speed').disabled=false;}
};
$('setup').addEventListener('invalid',e=>{
  if(e.target.closest('#settings')) $('settings').open=true;
},true);
$('setup').onsubmit=async e=>{
  e.preventDefault();
  if(busy()||workspace&&hasJob()) return;
  if(hasJob() && job.pages && !confirm('Start a new scan? This clears the current photos and map. Export first if you need them.')) return;
  $('start').disabled=true;
  try {
    const result=await action('start',{url:$('url').value, max_pages:whole?0:+$('max-pages').value,
      max_images:whole?0:+$('max-images').value, external:$('external').checked,
      sitemap:$('sitemap').checked,use_extra_parser:$('extra-parser').checked,
      originals:$('originals').checked,...speedValues()});
    $('url').value=result.url;
    pageFilter=''; offsets.photos=offsets.pages=0;
    $('photo-search').value=$('page-search').value=$('format').value='';
    await monitor.prepare(result);
    switchTab('photos',result);
    if(window.innerWidth<=850) document.querySelector('.workspace').scrollIntoView();
  } finally { $('start').disabled=false; }
};
$('review').onclick=async()=>{offsets.photos=0;switchTab('photos',await action('review'));};
$('pause').onclick=async()=>{
  $('pause').disabled=true;
  try{await action(job.paused||canResume()?'resume':'pause');await poll(true);}
  finally{$('pause').disabled=false;}
};
$('stop').onclick=async()=>{await action('stop');text('phase','Stopping…');$('stop').disabled=true;};
$('quit').onclick=async()=>{
  if (!confirm(workspace?'Save and close Sift? You can resume your searches next time.':
      'Shut down the local app? Any unexported images and results will be cleared.')) return;
  shuttingDown=true;
  await action('shutdown').catch(()=>{});
  const end=make('div',null,'empty');
  end.append(make('h1','Sift has shut down'), make('p','You can close this tab.'));
  document.body.replaceChildren(end);
};
$('export').onclick=()=>show('export-options',$('export-options').hidden);
document.addEventListener('click',event=>{if(!event.target.closest('#export')) show('export-options',false);});
$('clear').onclick=async()=>{
  if(confirm(workspace?'Permanently delete this search’s images, site map and saved progress? Other searches will be kept.':
      'Clear the current site map and all temporary photos?')){
    await action('clear');
    if(workspace){location.replace(workspacePath(workspace));return;}
    pageFilter='';tab='photos';await poll(true);
  }
};
function switchTab(name,state=job){
  tab=name;
  const hash={pages:'#map',activity:'#activity',photos:'#images'}[name];
  if(location.hash!==hash) history.replaceState(null,'',hash);
  render(state,true);
}
window.addEventListener('hashchange',()=>switchTab(tabFromURL()));
document.querySelectorAll('[data-tab]').forEach(t=>t.onclick=()=>switchTab(t.dataset.tab));
function openPage(url) {
  pageFilter=url;
  offsets.photos=0;
  $('photo-search').value=$('format').value='';
  switchTab('photos');
}
const graph=new SiteMap($('graph'),openPage);
const monitor=new ScanMonitor();
$('active-page').onclick=()=>{if(monitor.current) openPage(monitor.current);};
function updateGraph(state,force) {
  monitor.network(state,force).then(nodes=>{
    if(!nodes || job.key!==state.key) return;
    graph.update(nodes);
    graph.search?.($('page-search').value);
    graph.setCurrent?.(monitor.current);
    const connections=nodes.reduce((total,page)=>total+page.links.length,0);
    text('graph-note',fmt(nodes.length)+' pages · '+fmt(connections)+' links. Select a page to explore its neighbors and images.');
  }).catch(()=>text('graph-note','Could not load connections. The searchable page list is still available.'));
}
function render(state,force=false){
  const newJob=state.key && state.key!==job.key;
  if(newJob){
    restoreSettings(state);
    if(state.running) $('settings').open=false;
  }
  const pageChange=force||state.key!==job.key||state.pages!==job.pages||state.phase!==job.phase||state.running!==job.running;
  const change=force||state.key!==job.key||state.phase!==job.phase||state.running!==job.running||
      state.photos!==job.photos||state.review!==job.review;
  job=state;
  const fresh=!hasJob(), running=!!state.running, resume=canResume(),locked=busy();
  updateSearchSummary();
  show('open-searches',false);
  document.body.classList.toggle('has-scan',!fresh);
  document.body.classList.toggle('scanning',running||resume);
  document.querySelectorAll('[data-tab]').forEach(t=>t.classList.toggle('active',t.dataset.tab===tab));
  show('welcome',fresh);
  for (const name of ['photos','pages','activity']) show(name,!fresh && tab===name);
  if(fresh){
    text('welcome-title',{photos:'Find a photo on a website',pages:'Explore the site map',activity:'Follow the scan'}[tab]);
    text('welcome-text',{photos:'Add a reference and scan a site. Images appear here in order of visual similarity, with links to their source pages.',
      pages:'Start a scan to see how public pages link to one another. Select any mapped page to see the images it contains.',
      activity:'Start a scan to follow its progress, see how much data it uses and check which files were skipped.'}[tab]);
    document.querySelector('.tip').hidden=tab!=='photos';
  }
  $('inputs').disabled=locked;
  show('controls',running||resume);show('stop',running);
  show('start',!running&&(!workspace||fresh));
  const scanning=(running||resume) && state.phase!=='review' && !state.review;
  show('speed-control',scanning);
  if(!scanning && !$('speed-options').hidden) speedPanel(false);
  if(newJob || scanning){
    $('workers').value=state.workers??5;
    $('delay').value=state.delay??0.12;
    $('speed').title=$('workers').value+' parallel downloads, '+$('delay').value+' s between requests';
  }
  show('review',ref.size && state.photos && !locked);
  $('start').querySelector('span').textContent=fresh?'Start scan':'New scan';
  show('menu',!fresh && !running);
  for(const id of ['photo-count','page-count','progress']) show(id,!fresh);
  window.siftUpdate?.(state,tab);
  if(fresh) {latest++; return;}
  if(state.url)$('url').value=state.url;
  text('photo-count',fmt(state.photos));text('page-count',fmt(state.pages));
  $('pause').replaceChildren(icon(state.paused||resume?'play':'pause'),state.phase==='found'?'Extend search':state.paused||resume?'Resume':'Pause');
  const noTargets=state.phase==='complete' && state.pages===1 && !state.photos && !state.requests;
  show('new-address',workspace && !running && !state.photos && (resume||noTargets) && $('browser-mode').hidden===false);
  show('saved-progress',resume||noTargets||state.cooling_down);
  if(state.cooling_down){
    const seconds=Math.max(0,Number(state.retry_seconds)||0);
    const wait=Math.floor(seconds/60)+'m '+String(seconds%60).padStart(2,'0')+'s';
    text('saved-progress',state.retry_host+' returned HTTP '+state.retry_status+'. Retrying in '+wait+'. Your queue is saved.');
  }else if(resume)text('saved-progress',state.error||'Progress saved. Resume to continue this search.');
  else if(noTargets)text('saved-progress','The starting page supplied no usable image URLs. No image comparisons ran. The site may require browser verification, JavaScript or a login.');
  if(!running) $('stop').disabled=false;
  $('progress').classList.toggle('running',running && !state.paused);
  const previous=monitor.current;
  const source=monitor.update(state);
  if(previous!==source || force){
    graph.setCurrent?.(source);
    for (const row of $('page-rows').children) row.classList.toggle('current-source',row.dataset.page===source);
  }
  const finished=noTargets?state.url:tab==='pages'?'Pages appear in discovery order.':tab==='activity'?state.url:
    state.matched?'Highest similarity first. Scores are out of 100.':'Images in discovery order. Add a reference to rank them.';
  const current=(resume?'':state.error) || (running?state.current||'Checking the starting URL…':(state.reason?state.reason+' ':'')+finished);
  text('current',current);$('current').title=current;$('current').classList.toggle('error',Boolean(state.error&&!resume));
  if(tab==='activity'){
    text('summary',fmt(state.attempts)+' page requests, '+fmt(state.pages)+' mapped pages, '+fmt(state.requests)+' image requests and '+fmt(state.skipped)+' skipped items. Showing up to 150 recent events.');
    $('events').replaceChildren(...(state.log.length?state.log.map(s=>make('div',s)):[make('p','No events to report.')]));
  }
  if(tab==='pages') updateGraph(state,force);
  if(tab==='photos' && change || tab==='pages' && pageChange) list();
}
function pager(kind,total,step){
  const offset=offsets[kind], prev=make('button','Previous'),next=make('button','Next');
  prev.disabled=offset===0;next.disabled=offset+step>=total;
  function move(delta){offsets[kind]+=delta;list();document.querySelector('.bar').scrollIntoView({block:'start'});}
  prev.onclick=()=>move(-step); next.onclick=()=>move(step);
  const caption=make('span',fmt(offset+1)+'–'+fmt(Math.min(total,offset+step))+' of '+fmt(total));
  $(kind+'-pager').replaceChildren(...(total>step?[prev,caption,next]:total?[caption]:[]));
}
function photoUrl(id,mode){return 'api/photo/'+id+'/'+mode+'?key='+encodeURIComponent(job.key);}
function card(item) {
  const c=make('button',null,'card'),img=make('img'),line=make('div',null,'row');
  c.dataset.source=job.key+'-'+item.id+'-'+item.score;
  img.loading='lazy';img.src=photoUrl(item.id,'thumb');img.alt='';
  line.append(make('strong',item.score!=null?item.score.toFixed(1)+' / 100':item.ext.toUpperCase()),
    make('span',item.width+' × '+item.height+(item.score!=null?'  '+item.ext.toUpperCase():'')));
  c.append(img,line,make('span',item.page,'truncate'));
  c.title=item.page;c.onclick=()=>inspect(item.id);
  return c;
}
async function list(){
  if(!hasJob()||tab==='activity') return;
  const seq=++latest, photos=tab==='photos';
  const query=new URLSearchParams({offset:offsets[tab],search:$(photos?'photo-search':'page-search').value,
    group:$('group').checked?'1':'0',page:pageFilter,ext:$('format').value,key:job.key});
  const data=await request('list/'+tab+'?'+query);
  if(seq!==latest || tab==='activity') return;
  if(photos){
    window.siftItems?.(data);
    const select=$('format'), previous=select.value;
    if(data.formats.join()!==select.dataset.formats){
      select.replaceChildren(new Option('All formats',''),...data.formats.map(f=>new Option(f.toUpperCase(),f)));
      select.dataset.formats=data.formats.join();
      select.value=data.formats.includes(previous)?previous:'';
    }
    show('page-filter',pageFilter);text('page-filter','×   '+pageFilter);

    const grid=$('grid'), old=new Map(Array.from(grid.children,c=>[c.dataset.source,c]));
    const cards=data.items.map(item=>old.get(job.key+'-'+item.id+'-'+item.score)||card(item));
    cards.forEach((element,i)=>{
      if(grid.children[i]!==element) grid.insertBefore(element,grid.children[i]||null);
    });
    while(grid.children.length>cards.length) grid.lastChild.remove();
    text('no-photos',data.total?'':pageFilter||previous||$('photo-search').value?'No downloaded images match these filters.':
        busy()?'Waiting for images…':'No images were collected. Check Activity for details.');
    pager('photos',data.total,36);
  }else{
    const rows=data.items.map(item=>{
      const row=make('tr'), cell=make('td'), btn=make('button',item.url,'flat truncate');
      row.dataset.page=item.url;
      row.classList.toggle('current-source',item.url===monitor.current);
      btn.title=item.url;btn.onclick=()=>openPage(item.url);cell.append(btn);
      row.append(cell,make('td',fmt(item.link_count)),make('td',fmt(item.image_count)));return row;
    });
    $('page-rows').replaceChildren(...rows);pager('pages',data.total,30);
  }
}
$('page-filter').onclick=()=>openPage('');
for(const id of ['group','format','photo-search','page-search']) $(id).oninput=()=>{
  offsets[tab]=0;
  if(id==='page-search') graph.search?.($(id).value);
  list();
};
async function inspect(id){
  const item=await request('photo/'+id+'/info?key='+job.key);
  const scored=item.score!=null;
  text('photo-info',item.ext.toUpperCase()+'   ·   '+item.width+' × '+item.height+' px   ·   '+bytes(item.bytes));
  text('score',scored?item.score.toFixed(1)+' / 100':'');
  if(scored){
    let detail='';
    if(item.box){
      const [x,y,r,b]=item.box,w=r-x,h=b-y;
      const percent=100*w*h/(item.width*item.height);
      detail='This score comes from a '+fmt(w)+' × '+fmt(h)+' px detail ('+
        (percent<.01?'< 0.01':percent.toFixed(percent<1?2:1))+'% of the photo). ';
      if(percent<1) detail+='Small regions often match by chance. ';
    }
    text('score-help',detail+'Scores measure visual similarity. A close match can still be a different photo.');
  }
  show('ref-side',scored);show('detail-side',scored && item.box);show('score-help',scored);
  if(scored) $('used-ref').src='api/preview?job=1&key='+job.key+'&t='+job.review;
  const img=$('large');
  img.onload=()=>{
    box('found',item.box,[item.width,item.height]);
    if(!item.box) return;
    const [x,y,r,b]=item.box, canvas=$('patch'),sx=img.naturalWidth/item.width,sy=img.naturalHeight/item.height;
    canvas.width=Math.max(1,r-x);canvas.height=Math.max(1,b-y);
    canvas.getContext('2d').drawImage(img,x*sx,y*sy,(r-x)*sx,(b-y)*sy,0,0,r-x,b-y);
  };
  show('found',false);
  img.src=photoUrl(id,'preview');
  $('sources').replaceChildren(...(item.pages.length?item.pages:[item.page]).map(url=>{
    const a=make('a',url,'source-line');
    a.href=url;a.title=url;a.target='_blank';a.rel='noreferrer';return a;
  }));
  $('original').href=item.url;$('save-photo').href=photoUrl(id,'original');
  $('compare').showModal();
}
async function poll(force=false){
  if((polling && !force)||shuttingDown) return;
  polling=true;
  try{
    const state=await request('status');
    await monitor.prepare(state);
    render(state,force);
  }
  catch(e){
    if(!shuttingDown && workspace && e.status===404){
      if(!deleting)leaveDeletedSearch();
    }else if(!shuttingDown)notify('Cannot reach Sift. Check the local server.');
  }
  finally{polling=false;}
}
async function init(){
  const info=await request('info');
  workspace=info.workspace||'';
  show('browser-mode',info.browser_import);
  document.body.classList.toggle('multi',!!workspace);
  show('searches',workspace);show('multi-guide',workspace);show('temporary-guide',!workspace);
  if(workspace){
    $('quit').title='Save and close Sift';
    $('quit').setAttribute('aria-label',$('quit').title);
    setInterval(loadSearches,3500);
  }
  $('url').value=info.url||'';setReference(info);
  await poll(true);
  if(workspace&&!hasJob())restoreDraft();
  setInterval(()=>{if(busy()||document.visibilityState==='visible') poll();},1100);
}
init();
