'use strict';

const angle = Math.PI * (3 - Math.sqrt(5));


function communities(adj) {
  const n = adj.length, order = Array.from(adj.keys());
  if (n < 38) return [order];
  const group = Int32Array.from(order), sums = Int32Array.from(adj, a => a.length);
  const counts = new Int32Array(n), total = sums.reduce((s,x) => s+x, 0) || 1;
  let seed = 41;
  for (let i=n-1; i>0; i--) {
    seed = (Math.imul(seed,1664525) + 1013904223) >>> 0;
    const k = seed % (i+1);
    [order[k],order[i]] = [order[i],order[k]];
  }
  for (let pass=0; pass<14; pass++) {
    let changes=0;
    for (const i of order) {
      const near=adj[i], d=near.length, old=group[i];
      sums[old]-=d;
      for (const j of near) counts[group[j]]++;
      const weight = 1.6*d/total;
      let best=old, score=counts[old]-weight*sums[old];
      for (const j of near) {
        const k=group[j], value=counts[k]-weight*sums[k];
        if (value>score+1e-8) { best=k; score=value; }
        counts[k]=0;
      }
      if (best!==old) changes++;
      group[i]=best;
      sums[best]+=d;
    }
    if (!changes) break;
  }
  const sets=Array.from({length:n},()=>[]);
  group.forEach((g,i)=>sets[g].push(i));

  const kept=sets.filter(s=>s.length>=Math.max(4,n/240)).sort((a,b)=>b.length-a.length).slice(0,66);
  if (!kept.length) return [order];
  const assigned=new Int32Array(n).fill(-1), queue=[];
  kept.forEach((set,k)=>{for(const i of set){assigned[i]=k;queue.push(i);}});
  for(let p=0; p<queue.length; p++){
    const i=queue[p];
    for (const j of adj[i]) if(assigned[j]<0){
      assigned[j]=assigned[i]; kept[assigned[i]].push(j); queue.push(j);
    }
  }
  const islands=order.filter(i=>assigned[i]<0);
  if(islands.length) kept.push(islands);
  return kept.sort((a,b)=>b.length-a.length);
}

function layout(adj) {
  const n=adj.length, sets=communities(adj), group=new Uint16Array(n);
  const x=new Float32Array(n), y=new Float32Array(n);
  const centers=sets.map((nodes,k)=>{
    nodes.forEach(i=>{group[i]=k;});
    const d=Math.sqrt(k*n/sets.length)*1.3;
    return {x:d*Math.cos(k*angle)*1.5, y:d*Math.sin(k*angle), r:1.04*Math.sqrt(nodes.length)+1.2};
  });
  const ties=sets.map(()=>new Float32Array(sets.length));
  adj.forEach((list,i)=>{for(const j of list) ties[group[i]][group[j]]++;});

  for(let t=0;t<115;t++){
    for(let i=0;i<centers.length;i++){
      const a=centers[i];
      a.x*=.994; a.y*=.982;
      for(let j=0;j<i;j++){
        const b=centers[j], dx=a.x-b.x, dy=a.y-b.y;
        const d=Math.hypot(dx,dy)||.01, gap=d-a.r-b.r;
        const f=(gap<0?-.47*gap:-.00032*Math.sqrt(ties[i][j])*gap)/d;
        const share=b.r/(a.r+b.r);
        a.x+=dx*f*share; a.y+=dy*f*share;
        b.x-=dx*f*(1-share); b.y-=dy*f*(1-share);
      }
    }
  }
  sets.forEach((nodes,k)=>{
    const c=centers[k];
    nodes.sort((i,j)=>adj[j].length-adj[i].length);
    nodes.forEach((i,p)=>{
      const r=Math.sqrt(p);
      x[i]=c.x+r*Math.cos((p+k)*angle);
      y[i]=c.y+r*Math.sin((p+k)*angle);
    });
  });


  const vx=new Float32Array(n), vy=new Float32Array(n);
  const radius=Float32Array.from(adj,(a,i)=>.54+.2*Math.sin(i*173.7)+Math.min(.85,.055*Math.sqrt(a.length)));
  const next=new Int32Array(n), bins=new Map(), cell=3.3;
  for(let step=0;step<68;step++){
    const temp=Math.max(0,1-step/60);
    bins.clear();
    for(let i=0;i<n;i++){
      const c=centers[group[i]], near=adj[i];
      let fx=(c.x-x[i])*.009, fy=(c.y-y[i])*.009;
      if(temp)for(const j of near){
        const f=(group[i]===group[j] ? .084 : .013)/Math.max(1,near.length);
        fx+=(x[j]-x[i])*f; fy+=(y[j]-y[i])*f;
      }
      vx[i]=vx[i]*.42+fx*temp; vy[i]=vy[i]*.42+fy*temp;
    }
    for(let i=0;i<n;i++){
      const k=Math.floor(x[i]/cell)+Math.floor(y[i]/cell)*65536;
      for(let row=-65536;row<=65536;row+=65536){
        for(let col=-1;col<=1;col++){
          for(let j=bins.get(k+row+col);j>=0;j=next[j]){
            const dx=x[i]-x[j], dy=y[i]-y[j], d2=dx*dx+dy*dy;
            if(d2>cell*cell)continue;
            const d=Math.sqrt(d2)||.001, limit=radius[i]+radius[j];
            const f=(Math.max(0,limit-d)*.31+temp*.043*(cell-d))/d;
            vx[i]+=dx*f; vy[i]+=dy*f; vx[j]-=dx*f; vy[j]-=dy*f;
          }
        }
      }
      next[i]=bins.get(k)??-1; bins.set(k,i);
    }
    for(let i=0;i<n;i++){
      x[i]+=Math.max(-.9,Math.min(.9,vx[i]));
      y[i]+=Math.max(-.9,Math.min(.9,vy[i]));
    }
  }


  const lines=[], seen=new Set(), quota=n<80?8:n<700?4:2;
  for(let i=0;i<n;i++){
    const dist=j=>(x[i]-x[j])**2+(y[i]-y[j])**2;
    const peers=adj[i];
    peers.sort((a,b)=>dist(a)-dist(b));
    for(let p=0;p<Math.min(quota,peers.length);p++){
      const j=peers[p], key=Math.max(i,j)*n+Math.min(i,j);
      if(seen.has(key))continue;
      if(n>200 && group[i]!==group[j] && p>0 && dist(j)>n*.12)continue;
      seen.add(key); lines.push(i,j);
    }
    if(n>200 && (i%9===1||peers.length>48)){
      const peer=peers.find(j=>group[j]!==group[i]);
      if(peer===undefined)continue;
      const id=Math.max(i,peer)*n+Math.min(i,peer);
      if(!seen.has(id)){seen.add(id);lines.push(i,peer);}
    }
  }
  return {x,y,group,edges:Uint32Array.from(lines)};
}

self.onmessage=({data:{n,edges}})=>{
  const adj=Array.from({length:n},()=>[]);
  for(let i=0;i<edges.length;i+=2){
    const a=edges[i], b=edges[i+1]; adj[a].push(b); adj[b].push(a);
  }
  const result=layout(adj);
  self.postMessage(result,Object.values(result).map(x=>x.buffer));
};
