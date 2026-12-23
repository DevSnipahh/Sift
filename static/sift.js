(()=>{
let matches=location.hash==='#matches', items=[], selected, signature=''
const nav=document.querySelector('nav')
window.addEventListener('hashchange',()=>{matches=location.hash==='#matches';render(job,true)})
$('searches').after(nav)
nav.after($('menu'))
nav.addEventListener('click',e=>{matches=!!e.target.closest('#matches')},true)
$('matches').onclick=()=>{
  offsets.photos=0
  pageFilter=''
  $('photo-search').value=''
  $('format').value=''
  switchTab('photos')
  history.replaceState(null,'','#matches')
}
$('toggle').onclick=()=>$('pause').click()
$('change').onclick=()=>document.querySelector('[data-tab=photos]').click()
$('hero').onclick=()=>inspect(Number($('hero').dataset.id))
$('next-photo').onclick=()=>select((items.findIndex(i=>i.id==$('hero').dataset.id)+1)%items.length,true)
window.siftUpdate=(s,t)=>{
  if(t!=='photos')matches=false
  const active=matches&&t==='photos'&&!!s.photos&&!!s.matched
  $("matches").disabled=!s.matched||!s.photos
  document.body.classList.toggle('match-mode',active)
  $('matches').classList.toggle('chosen',active)
  show('stage',active)
  if(!active)return
  const found=s.phase==='found', paused=s.paused||s.resumable
  text('run',found?'Found':s.running&&!paused?'Scanning':paused?'Paused':'Finished')
  text('toggle',found?'Extend search':paused?'Resume':'Pause')
  show('toggle',s.running||s.resumable)
  $('meter').value=s.image_total?100*s.image_done/s.image_total:0
  $('meter').title=fmt(s.image_remaining)+' images left in queue'
  text('domain',new URL(s.url).hostname)
  if($('reference').src!==$('target').src)$('target').src=$('reference').src
  show('target',!!$('reference').src)
}
function select(index,pin){
  const i=items[index]
  if(!i)return
  if(pin)selected=i.id
  const hero=$('hero')
  if(hero.src!==new URL(photoUrl(i.id,'preview'),location.href).href)hero.src=photoUrl(i.id,'preview')
  hero.dataset.id=i.id
  text('strength',i.score>=90?'Strong match':i.score==null?'Photo':index?'Possible match':'Closest match')
  text('rating',i.score==null?'Unscored':i.score.toFixed(1)+' of 100')
  text('dimensions',i.width+' × '+i.height)
  text('type',i.ext.toUpperCase())
  $('source').href=i.page||i.url
  $('download').href=photoUrl(i.id,'original')
  Array.from($('strip').children).forEach((el,k)=>el.setAttribute('aria-pressed',k===index))
  if(pin)$('strip').children[index].scrollIntoView({block:'nearest',inline:'nearest'})
}
window.siftItems=data=>{
  if(!matches||!job.matched)return
  items=data.items
  const key=job.key+JSON.stringify(items.map(i=>[i.id,i.score]))
  text('rank',fmt(data.total)+' photos')
  text('runner',items[1]?.score!=null?'Second closest · '+items[1].score.toFixed(1):'')
  if(key===signature)return
  signature=key
  $('strip').replaceChildren(...items.map((i,k)=>{
    const b=make('button'),img=make('img')
    img.src=photoUrl(i.id,'thumb')
    img.loading='lazy'
    img.alt='Photo '+(k+1)
    b.append(img,make('span',i.score?.toFixed(1)??i.ext))
    b.onclick=()=>select(k,true)
    return b
  }))
  select(Math.max(0,items.findIndex(i=>i.id===selected)))
}
const form=$('preferences')
function defaults(p){
  if(job.key)return
  for(const name of ['workers','delay'])$(name).value=p[name]
  $('originals').checked=p.originals
}
$('options').onclick=async()=>{
  try{
    const {prefs,free,total,path,items}=await request('preferences')
    for(const [name,value] of Object.entries(prefs))form.elements[name][name==='originals'?'checked':'value']=value
    text('location',path)
    $('drive').max=total
    $('drive').value=total-free
    text('usage',bytes(free)+' free of '+bytes(total)+' on this drive')
    const sum=rows=>rows.reduce((n,x)=>n+x.bytes,0)
    text('measured',bytes(sum(items))+' in originals. Measure to include previews and databases.')
    const renderStorage=rows=>$('storage').replaceChildren(...rows.sort((a,b)=>b.bytes-a.bytes).map(x=>{
      const a=make('a',x.url||'New search')
      a.href=workspacePath(x.id)
      a.append(make('strong',bytes(x.bytes)))
      return a
    }))
    renderStorage(items)
    $('measure').onclick=async()=>{
      $('measure').disabled=true
      text('measured','Measuring saved files…')
      try{
        const {sizes,partial,database}=await request('storage',{})
        const rows=items.map(x=>({...x,bytes:sizes[x.id]??x.bytes}))
        renderStorage(rows)
        text('measured',bytes(sum(rows)+(database||0))+' in saved searches'+(partial?' · Some files were unavailable.':' including previews and databases.'))
      }catch(e){text('measured',e.message)}
      finally{$('measure').disabled=false}
    }
    $('prefs').showModal()
  }catch(e){notify(e.message)}
}
$('done').onclick=()=>$('prefs').close()
form.onsubmit=async e=>{
  e.preventDefault()
  const data=Object.fromEntries(new FormData(form))
  data.originals=form.elements.originals.checked
  try{
    defaults((await request('preferences',data)).prefs)
    $('prefs').close()
    notify('Settings saved')
  }catch(e){alert(e.message)}
}
request('preferences').then(x=>defaults(x.prefs)).catch(()=>show('options',false))
})()
