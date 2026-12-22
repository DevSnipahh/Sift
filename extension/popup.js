'use strict';
const $=id=>document.getElementById(id);
const originURL='http://127.0.0.1:8766';
const storage=chrome.storage.session;
let token='',items=[],snapshot=null,working=false;

function message(text='',tone=''){
  $('message').textContent=text;
  $('message').dataset.tone=tone;
  $('message').hidden=!text;
}
function reset(){
  snapshot=null;
  $('images').replaceChildren();
  $('found').hidden=$('result').hidden=true;
  $('collect').hidden=false;
  $('source').textContent='';
  $('source').title='';
  message();
}
function disconnect(){
  token='';items=[];reset();
  $('search').replaceChildren();
  $('picker').hidden=$('disconnect').hidden=true;
  $('pair').hidden=false;
  $('code').value='';
  $('open').href=originURL+'/';
  return storage.remove(['pair','destination']);
}
async function api(path,body){
  const options={
    headers:{'X-FrameScout-Pair':token},credentials:'omit',cache:'no-store',
    referrerPolicy:'no-referrer',redirect:'error',signal:AbortSignal.timeout(10000)
  };
  if(body){
    options.method='POST';options.headers['Content-Type']='application/json';
    options.body=JSON.stringify(body);
  }
  let response;
  try {response=await fetch(originURL+'/api/extension/'+path,options);}
  catch {throw new Error('Start Sift on port 8766, then try again.');}
  const data=await response.json().catch(()=>({}));
  if(response.status===403||response.status===401){
    await disconnect();
    throw new Error('Pair again using the current code from Browser in Sift.');
  }
  if(!response.ok)throw new Error(data.error||'Sift could not complete this request.');
  return data;
}
function selected(){
  return items.find(item=>item.id===$('search').value);
}
function canImport(item){
  return !!(item?.has_job&&item.ready&&!item.running);
}
function counts(){
  const boxes=Array.from($('images').querySelectorAll('input'));
  const checked=boxes.filter(b=>b.checked).length;
  $('all').checked=!!boxes.length&&checked===boxes.length;
  $('all').indeterminate=checked>0&&checked<boxes.length;
  $('count').textContent=checked+' of '+boxes.length+' selected';
  $('send').disabled=working||!checked;
  $('send').textContent=checked?'Queue '+checked+' image URL'+(checked===1?'':'s'):'Queue selected URLs';
}
function buttons(){
  for(const id of ['connect','refresh','disconnect','search','code','all'])$(id).disabled=working;
  $('search').disabled=working||!items.length;
  $('collect').disabled=working||!canImport(selected());
  for(const input of $('images').querySelectorAll('input'))input.disabled=working;
  counts();
}
async function perform(fn){
  if(working)return;
  working=true;buttons();
  try{await fn();}
  catch(e){message(e.message||'Try again in Sift.','warning');}
  finally{working=false;buttons();}
}
function destination(){
  reset();
  const item=selected();
  $('search').title=item?.url||'';
  $('open').href=originURL+(item?'/w/'+encodeURIComponent(item.id)+'/':'/');
  $('reason').textContent=!item?'Start a search in Sift, then refresh this list.':
    item.running?'Use Stop in Sift to save this search before importing. Pause alone keeps it running.':
    !canImport(item)?'This search cannot accept new images. Choose another search or refresh its status.':
    item.external_images?'Open a public page on this site. Off-site images are included.':
    'Open a public page on this site. Only images hosted on the same site are included.';
}
async function load(preferred){
  message('Connecting to Sift…');
  const data=await api('searches');
  if(!Array.isArray(data.items))throw new Error('Open the current Sift app and try again.');
  items=data.items.filter(s=>s.has_job&&s.url);
  $('search').replaceChildren(...items.map(s=>new Option(s.url+' · '+s.photos.toLocaleString()+' images',s.id)));
  if(!items.length)$('search').add(new Option('No saved searches',''));
  const target=items.find(s=>s.id===preferred)||items.find(canImport)||items[0];
  if(target)$('search').value=target.id;
  $('pair').hidden=true;
  $('picker').hidden=$('disconnect').hidden=false;
  $('code').value='';
  destination();
  await storage.set({pair:token,destination:target?.id||''});
}
async function collect(){
  reset();
  const item=selected();
  if(!canImport(item))return;
  const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
  if(!tab?.id||!/^https?:\/\//i.test(tab.url||''))throw new Error('Open an ordinary public web page, then click the extension again.');
  let data;
  try{
    const [frame]=await chrome.scripting.executeScript({
      target:{tabId:tab.id},func:visibleImages,args:[item.url,!!item.external_images]
    });
    data=frame.result;
  }catch{throw new Error('This tab is unavailable. Use a public web page you have permission to access.');}
  if(data?.error==='host')throw new Error('The active page must be on the same host as the search.');
  if(!data||data.error)throw new Error('Only public pages are supported. Private, sign-in, and verification pages are excluded.');
  if(!data.images.length)throw new Error('No eligible images in view. Scroll to a public image and try again.');
  snapshot={id:item.id,page:data.page,images:data.images};
  $('source').textContent=$('source').title=data.page;
  const fragment=document.createDocumentFragment();
  for(const [i,image] of data.images.entries()){
    const label=document.createElement('label'),box=document.createElement('input');
    const body=document.createElement('span'),url=document.createElement('span'),details=document.createElement('small');
    label.className='image';box.type='checkbox';box.value=i;
    url.className='url';url.textContent=label.title=image.url;
    details.textContent=image.width+' × '+image.height+' px';
    body.append(url,details);label.append(box,body);fragment.append(label);
  }
  $('images').replaceChildren(fragment);
  $('found').hidden=false;$('collect').hidden=true;
  if(data.limited)message('Showing the first 500 eligible images.');
}
async function send(){
  if(!snapshot||selected()?.id!==snapshot.id||!canImport(selected()))return;
  const images=Array.from($('images').querySelectorAll('input:checked'),b=>snapshot.images[Number(b.value)].url);
  if(!images.length)return;
  const {id,page}=snapshot;
  message('Sending selected URLs…');
  const result=await api('import',{id,page,images});
  reset();
  $('result').href=originURL+'/w/'+encodeURIComponent(id)+'/';
  $('result').hidden=false;$('collect').hidden=true;
  message(result.added+' queued · '+result.ignored+' skipped.'+
    (result.added?' Choose Resume in Sift to download the queued images.':''),'success');
}
$('pair').onsubmit=e=>{
  e.preventDefault();
  const value=$('code').value.trim().toLowerCase();
  if(!/^[a-f0-9]{16}$/.test(value)){message('Paste the 16-character pairing code from Sift.','warning');return;}
  token=value;perform(()=>load());
};
$('disconnect').onclick=()=>perform(disconnect);
$('refresh').onclick=()=>perform(()=>load($('search').value));
$('search').onchange=()=>{
  destination();buttons();storage.set({destination:$('search').value});
};
$('collect').onclick=()=>perform(collect);
$('images').onchange=counts;
$('all').onchange=()=>{
  for(const b of $('images').querySelectorAll('input'))b.checked=$('all').checked;
  counts();
};
$('send').onclick=()=>perform(send);
perform(async()=>{
  const saved=await storage.get(['pair','destination']);
  $('pair').hidden=false;
  if(!saved.pair)return;
  token=saved.pair;
  await load(saved.destination);
});
