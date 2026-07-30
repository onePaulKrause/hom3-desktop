// HOM3 Arcade -- LVL5 (HOM3v2a)
// The dimension-climbing five-cell well, ported from the standalone LVL5 page
// into the arcade contract: window.HomeArcade.lvl5(canvas, onScore) -> stopFn.
// Runs in the single shared arc-canvas exactly like wormie/drifter/holdem:
// no iframe, no extra DOM, no separate route. Everything (well, HUD, next/hold,
// the adaptive control pad, overlays) is drawn into the one canvas; keyboard is
// full-fidelity and an on-canvas tap pad mirrors it for touch. All listeners are
// scoped to this launch and removed by the returned stop fn.
//
// Original engine authored for HOM3 (2D->3D->4D->5D, 12 pentominoes / 23
// pentacubes / 26 tesseract pieces, Fibonacci scoring, golden-angle hues,
// isoclinic double-rotation at 5D). Mechanics are generic; every line here is
// fresh, no third-party assets.
(function(){
if(!window.HomeArcade) window.HomeArcade={};

window.HomeArcade.lvl5 = function(cv, onScore, onOver){
  onOver=onOver||function(){};
  const c = cv.getContext('2d');
  const CW = cv.width, CH = cv.height;
  const mod=(n,m)=>((n%m)+m)%m;
  const PHI=1.6180339887, GA=137.50776405, FIB=[0,100,300,500,800,1300], PERFECT=3000;
  const H=13;                                   // gravity-axis height
  const PERP={2:[8],3:[5,5],4:[3,3,3],5:[2,2,2,2]};
  const GROUND_LOCK=480, MAX_RESETS=12, FLASH_MS=160;
  const BASE_YAW=Math.PI/4;

  // ---- palette (LVL5's blueprint look, kept for fidelity) ----
  const GOLD='#D4A24E', GOLDS='#E7C079', INK='#E7E0CF', MUTED='#8A96AC', PANEL='#161F2E', LINEC='#33415F';
  function hslToHex(h,s,l){ s/=100;l/=100; const k=n=>(n+h/30)%12; const a=s*Math.min(l,1-l);
    const f=n=>l-a*Math.max(-1,Math.min(k(n)-3,Math.min(9-k(n),1)));
    const to=x=>Math.round(255*x).toString(16).padStart(2,'0'); return '#'+to(f(0))+to(f(8))+to(f(4)); }
  const WARM=['#C2603F','#4E8C8A','#B07D2E','#7E6BA8','#6F9B57','#4A6FA5','#B8506E','#C77B3A','#8AA34B','#A85CA0','#5FA8B8','#9C6B4A'];
  function shade(hex,f){ const n=parseInt(hex.slice(1),16); return `rgb(${Math.round(((n>>16)&255)*f)},${Math.round(((n>>8)&255)*f)},${Math.round((n&255)*f)})`; }

  // ---- generic piece generation ----
  function signedPerms(D){ const perms=[];
    (function go(a,rest){ if(!rest.length){perms.push(a.slice());return;}
      for(let i=0;i<rest.length;i++){ a.push(rest[i]); go(a,rest.slice(0,i).concat(rest.slice(i+1))); a.pop(); } })([], [...Array(D).keys()]);
    const out=[]; for(const p of perms){ for(let s=0;s<(1<<D);s++){ const sg=[]; for(let i=0;i<D;i++) sg.push((s>>i)&1?-1:1); out.push({p,s:sg}); } }
    return out; }
  const applyM=(m,cc)=>m.p.map((pi,i)=>m.s[i]*cc[pi]);
  function normD(cells){ const D=cells[0].length; const mn=Array(D).fill(Infinity);
    for(const cc of cells)for(let i=0;i<D;i++)mn[i]=Math.min(mn[i],cc[i]);
    return cells.map(cc=>cc.map((v,i)=>v-mn[i])).sort((a,b)=>{for(let i=0;i<D;i++)if(a[i]!==b[i])return a[i]-b[i];return 0;}); }
  const keyD=cells=>cells.map(cc=>cc.join(',')).join(';');
  const PIECECACHE={}, PERMCACHE={};
  function getMats(D){ if(!PERMCACHE[D])PERMCACHE[D]=signedPerms(D); return PERMCACHE[D]; }
  function genPieces(D){
    if(PIECECACHE[D]) return PIECECACHE[D];
    if(D===5){ const p=genPieces(4).map(pc=>({cells:normD(pc.cells.map(cc=>cc.concat([0]))), color:pc.color, flat:pc.flat}));
      PIECECACHE[5]=p; return p; }
    let polys=new Map(); const o=Array(D).fill(0); polys.set(o.join(','),[o.slice()]);
    const dirs=[]; for(let i=0;i<D;i++){ const a=Array(D).fill(0);a[i]=1;dirs.push(a.slice()); const b=Array(D).fill(0);b[i]=-1;dirs.push(b.slice()); }
    for(let n=1;n<5;n++){ const next=new Map();
      for(const cells of polys.values()){ const set=new Set(cells.map(cc=>cc.join(',')));
        for(const cc of cells)for(const d of dirs){ const nc=cc.map((v,i)=>v+d[i]); if(set.has(nc.join(',')))continue;
          const nn=normD(cells.concat([nc])); next.set(keyD(nn),nn); } }
      polys=next; }
    const mats=getMats(D), seen=new Set(), free=[];
    for(const cells of polys.values()){ let canon=null;
      for(const m of mats){ const t=normD(cells.map(cc=>applyM(m,cc))); const k=keyD(t); if(canon===null||k<canon)canon=k; }
      if(!seen.has(canon)){ seen.add(canon); free.push(cells); } }
    let w=0,cool=0;
    const pieces=free.map(cells=>{ let mxAxis=Array(D).fill(0); for(const cc of cells)for(let i=0;i<D;i++)mxAxis[i]=Math.max(mxAxis[i],cc[i]);
      const flat=mxAxis.some(v=>v===0);
      const color= flat? WARM[w++%WARM.length] : hslToHex((cool++*GA)%360, 30, 60);
      return {cells:normD(cells), color, flat}; });
    PIECECACHE[D]=pieces; return pieces; }
  function fitOrientation(cells){ let best=null, bestScore=1e9;
    for(const m of getMats(D)){ const t=normD(cells.map(cc=>applyM(m,cc)));
      let ok=true,maxPerp=0; for(let i=0;i<D-1;i++){ let e=0; for(const cc of t)e=Math.max(e,cc[i]); if(e>SIZE[i]-1){ok=false;break;} maxPerp=Math.max(maxPerp,e); }
      if(!ok) continue; let ge=0; for(const cc of t)ge=Math.max(ge,cc[D-1]); const score=ge*10+maxPerp;
      if(score<bestScore){ bestScore=score; best=t; } }
    return best; }

  // ---- engine state ----
  let D, SIZE, PERPN, PERPPROD, PLANES, PIECES, PLACEABLE, SPAWNCELLS;
  let board, layerCount, score, layers, level, tierLayers, combo;
  let current, nextIdx, holdIdx, holdUsed, bag, over, paused, started;
  let dropAcc, softHeld, lockTimer, lockResets, lastT, yaw, viewIdx, flash, advancing;
  let splash=null;                              // {text, until} non-blocking tier banner
  let lastScore=-1, overReported=false;
  const timers=[];
  function later(fn,ms){ const id=setTimeout(fn,ms); timers.push(id); return id; }

  // ---- layout regions (HUD top / play middle / pad bottom) ----
  const HUD_H = 34;
  let PADS=[];                                  // tap buttons: {x,y,w,h,act}
  let PAD_H = 84;
  let PX,PY,PW,PH;                              // play region rect
  function computeLayout(){
    PX=0; PY=HUD_H; PW=CW; PH=CH-HUD_H-PAD_H;
    if(D===3) isoFit(SIZE[0],SIZE[1],PX,PW,PH,PY);
  }

  function setTier(nd, keepScore){
    D=nd; SIZE=[...PERP[D], H]; PERPN=D-1; PERPPROD=PERP[D].reduce((a,b)=>a*b,1);
    PLANES=[]; for(let i=0;i<D;i++)for(let j=i+1;j<D;j++)PLANES.push([i,j]);
    PIECES=genPieces(D);
    SPAWNCELLS=PIECES.map(p=>fitOrientation(p.cells)); PLACEABLE=[]; PIECES.forEach((p,i)=>{ if(SPAWNCELLS[i])PLACEABLE.push(i); });
    board=new Map(); layerCount=Array(H).fill(0);
    if(!keepScore){ score=0; layers=0; level=1; } tierLayers=0; combo=0; advancing=false;
    bag=[]; holdIdx=null; holdUsed=false; nextIdx=drawBag(); viewIdx=0; yaw=BASE_YAW;
    buildPad(); computeLayout();
  }
  function drawBag(){ if(bag.length===0){ bag=[...PLACEABLE]; for(let i=bag.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[bag[i],bag[j]]=[bag[j],bag[i]];} } return bag.pop(); }

  function spawn(fromHold){
    const idx = fromHold!==undefined? fromHold : (()=>{const x=nextIdx; nextIdx=drawBag(); return x;})();
    const cells=(SPAWNCELLS[idx]||PIECES[idx].cells).map(cc=>cc.slice());
    const pos=Array(D).fill(0);
    for(let i=0;i<PERPN;i++){ let mx=0; for(const cc of cells)mx=Math.max(mx,cc[i]); pos[i]=Math.floor((SIZE[i]-(mx+1))/2); }
    pos[D-1]=0;
    current={idx,cells,pos}; lockTimer=0; lockResets=0;
    if(collide(cells,pos)){ topOut(); }
  }
  function ckey(world){ const w=world.slice(); for(let i=0;i<PERPN;i++)w[i]=mod(w[i],SIZE[i]); return w.join(','); }
  function collide(cells,pos){ const seen=new Set();
    for(const cc of cells){ const world=cc.map((v,i)=>v+pos[i]); const g=world[D-1];
      if(g>=H) return true; const k=ckey(world);
      if(seen.has(k)) return true; seen.add(k);
      if(g>=0 && board.has(k)) return true; }
    return false; }
  const grounded=()=>{ const p=current.pos.slice(); p[D-1]++; return collide(current.cells,p); };
  function touchLock(){ if(grounded()&&lockResets<MAX_RESETS){ lockTimer=0; lockResets++; } }
  const live=()=>started&&!over&&!paused&&!!current;

  function basis(){ return [ {r:[1,0],u:[0,-1]},{r:[0,1],u:[1,0]},{r:[-1,0],u:[0,1]},{r:[0,-1],u:[-1,0]} ][viewIdx]; }
  function panNamed(dir){ if(!live())return; let dx=0,dy=0;
    if(D===2){ if(dir==='right')dx=1; else if(dir==='left')dx=-1; else return; }
    else { const b=basis();
      if(dir==='right'){dx=b.r[0];dy=b.r[1];} else if(dir==='left'){dx=-b.r[0];dy=-b.r[1];}
      else if(dir==='up'){dx=b.u[0];dy=b.u[1];} else {dx=-b.u[0];dy=-b.u[1];} }
    const p=current.pos.slice(); p[0]+=dx; if(D>=3)p[1]+=dy;
    if(!collide(current.cells,p)){ current.pos=p; touchLock(); } }
  function panAxis(ax,dir){ if(!live())return; const p=current.pos.slice(); p[ax]+=dir;
    if(!collide(current.cells,p)){ current.pos=p; touchLock(); } }
  function tryPlace(nc){ const kicks=[Array(D).fill(0)]; for(let a=0;a<D;a++){ const k1=Array(D).fill(0);k1[a]=1;kicks.push(k1); const k2=Array(D).fill(0);k2[a]=-1;kicks.push(k2); }
    for(const k of kicks){ const p=current.pos.map((v,ix)=>v+k[ix]); if(!collide(nc,p)){ current.cells=nc; current.pos=p; touchLock(); return true; } } return false; }
  const spin=(cells,i,j)=>cells.map(cc=>{ const n=cc.slice(); n[i]=-cc[j]; n[j]=cc[i]; return n; });
  function rotate(planeIdx){ if(!live())return; if(planeIdx>=PLANES.length)return; const [i,j]=PLANES[planeIdx]; tryPlace(normD(spin(current.cells,i,j))); }
  function isoRotate(){ if(!live()||D<5)return; tryPlace(normD(spin(spin(current.cells,0,1),2,3))); }
  function softDrop(){ if(!live())return; const p=current.pos.slice(); p[D-1]++;
    if(!collide(current.cells,p)){ current.pos=p; score+=1; dropAcc=0; pushScore(); } }
  function hardDrop(){ if(!live())return; let d=0; while(true){ const p=current.pos.slice(); p[D-1]++; if(collide(current.cells,p))break; current.pos=p; d++; } score+=d*2; lock(); }
  function hold(){ if(!live()||holdUsed)return; const cur=current.idx;
    if(holdIdx===null){ holdIdx=cur; spawn(); } else { const h=holdIdx; holdIdx=cur; spawn(h); }
    holdUsed=true; }
  function ghostPos(){ const p=current.pos.slice(); let it=0; while(it++<H+3){ const n=p.slice(); n[D-1]++; if(collide(current.cells,n))break; p[D-1]++; } return p; }

  function topOut(){ over=true; started=false; if(!overReported){ overReported=true; pushScore(); onOver(score); } }
  function pushScore(){ if(score!==lastScore){ lastScore=score; try{ onScore(score); }catch(e){} } }

  function lock(){ const flashKeys=[];
    for(const cc of current.cells){ const world=cc.map((v,i)=>v+current.pos[i]); const g=world[D-1];
      if(g<0){ topOut(); return; }
      const k=ckey(world); board.set(k,current.idx); layerCount[g]++; flashKeys.push(k); }
    flash={keys:new Set(flashKeys), t:performance.now()};
    clearLayers(); holdUsed=false; if(!over) spawn(); pushScore();
  }
  function clearLayers(){ const full=[]; for(let g=0;g<H;g++) if(layerCount[g]===PERPPROD) full.push(g);
    const n=full.length; if(n===0){ combo=0; return; }
    const F=new Set(full); const nb=new Map(); const nc=Array(H).fill(0);
    for(const [k,idx] of board){ const coords=k.split(',').map(Number); const g=coords[D-1]; if(F.has(g))continue;
      let shift=0; for(const f of full) if(f>g) shift++; coords[D-1]=g+shift; const nk=coords.join(',');
      nb.set(nk,idx); nc[g+shift]++; }
    board=nb; layerCount=nc; layers+=n; tierLayers+=n;
    let pts=FIB[Math.min(n,5)]*level; if(combo>0)pts=Math.round(pts*(1+0.382*combo*PHI)); combo++;
    if(board.size===0) pts+=PERFECT; score+=pts;
    const within=Math.min(10,1+Math.floor(tierLayers/2)); level=(D-2)*10+within;
    if(tierLayers>=16 && D<5 && !advancing){ advancing=true; later(()=>advanceTier(),420); }
  }
  function advanceTier(){ const nd=D+1; started=false; current=null; setTier(nd,true);
    over=false; started=true; spawn(); showTierSplash(nd); pushScore(); }
  function showTierSplash(nd){ paused=true; splash={text:'TIER '+nd+'D', until:0};
    later(()=>{ splash=null; paused=false; lastT=performance.now(); }, 1300); }

  const speedMs=()=>{ const within=((level-1)%10); return Math.max(110,Math.round(950*Math.pow(0.84,within))); };

  // ---- iso projection (shared by 3D + 4D/5D slices) ----
  let SCALE=20, OFFX=0, OFFY=0, FW=5, FD=5;
  function rawXY(gx,gy,h){ const x=gx-FW/2, y=gy-FD/2;
    const X=x*Math.cos(yaw)-y*Math.sin(yaw); const Yd=(x*Math.sin(yaw)+y*Math.cos(yaw))*0.52;
    return [X, Yd - h*0.80]; }
  function P(gx,gy,h){ const [rx,ry]=rawXY(gx,gy,h); return [OFFX+rx*SCALE, OFFY+ry*SCALE]; }
  function quad(ctx,pts,fill,stroke){ ctx.beginPath(); ctx.moveTo(pts[0][0],pts[0][1]);
    for(let i=1;i<pts.length;i++)ctx.lineTo(pts[i][0],pts[i][1]); ctx.closePath();
    if(fill){ctx.fillStyle=fill;ctx.fill();} if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=1;ctx.stroke();} }
  function drawCube(ctx,gx,gy,gz,color,wire,hi){ const h0=(H-1-gz),h1=h0+1,g=0.07;
    const x0=gx+g,x1=gx+1-g,y0=gy+g,y1=gy+1-g; const cs=Math.cos(yaw),sn=Math.sin(yaw);
    const xf=(cs>=0)?x1:x0, yf=(sn>=0)?y1:y0;
    const top=[P(x0,y0,h1),P(x1,y0,h1),P(x1,y1,h1),P(x0,y1,h1)];
    const fX=[P(xf,y0,h0),P(xf,y1,h0),P(xf,y1,h1),P(xf,y0,h1)];
    const fY=[P(x0,yf,h0),P(x1,yf,h0),P(x1,yf,h1),P(x0,yf,h1)];
    if(wire){ const st='rgba(231,224,207,.32)'; quad(ctx,top,null,st); quad(ctx,fX,null,'rgba(231,224,207,.16)'); quad(ctx,fY,null,'rgba(231,224,207,.16)'); return; }
    quad(ctx,fX,shade(color,0.58),'rgba(0,0,0,.30)'); quad(ctx,fY,shade(color,0.74),'rgba(0,0,0,.30)');
    quad(ctx,top,hi?'#F2E4C0':color,'rgba(255,255,255,.10)'); }
  function isoWell(){
    c.strokeStyle='#202c44'; c.lineWidth=1;
    for(let i=0;i<=FW;i++){const a=P(i,0,0),b=P(i,FD,0);c.beginPath();c.moveTo(a[0],a[1]);c.lineTo(b[0],b[1]);c.stroke();}
    for(let j=0;j<=FD;j++){const a=P(0,j,0),b=P(FW,j,0);c.beginPath();c.moveTo(a[0],a[1]);c.lineTo(b[0],b[1]);c.stroke();}
    c.strokeStyle='rgba(212,162,78,.5)'; c.lineWidth=2;
    for(const [vx,vy] of [[0,0],[FW,0],[FW,FD],[0,FD]]){const a=P(vx,vy,0),b=P(vx,vy,H);c.beginPath();c.moveTo(a[0],a[1]);c.lineTo(b[0],b[1]);c.stroke();} }
  function isoFit(fw,fd,regionX,regionW,regionH,regionY){ FW=fw; FD=fd; regionY=regionY||0;
    let minx=1e9,maxx=-1e9,miny=1e9,maxy=-1e9;
    for(const gx of[0,fw])for(const gy of[0,fd])for(const h of[0,H]){const[rx,ry]=rawXY(gx,gy,h);
      minx=Math.min(minx,rx);maxx=Math.max(maxx,rx);miny=Math.min(miny,ry);maxy=Math.max(maxy,ry);}
    const m=8; SCALE=Math.min((regionW-2*m)/(maxx-minx),(regionH-2*m)/(maxy-miny));
    OFFX=regionX+(regionW-(minx+maxx)*SCALE)/2; OFFY=regionY+(regionH-(miny+maxy)*SCALE)/2; }

  // ---- render dispatch ----
  function render(){ c.fillStyle='#0F1622'; c.fillRect(0,0,CW,CH);
    if(D===2) render2D(); else if(D===3) render3D(); else renderSlices();
    renderHUD(); renderPad(); renderOverlay(); }

  function render2D(){ const Wd=SIZE[0], cell=Math.min(PW/Wd, PH/H);
    const offx=PX+(PW-cell*Wd)/2, offy=PY+(PH-cell*H)/2;
    c.strokeStyle='#222e46'; c.lineWidth=1;
    for(let x=0;x<=Wd;x++){c.beginPath();c.moveTo(offx+x*cell+.5,offy);c.lineTo(offx+x*cell+.5,offy+H*cell);c.stroke();}
    for(let y=0;y<=H;y++){c.beginPath();c.moveTo(offx,offy+y*cell+.5);c.lineTo(offx+Wd*cell,offy+y*cell+.5);c.stroke();}
    const dc=(x,y,col,mode,hi)=>{ const px=offx+x*cell,py=offy+y*cell,p=Math.max(1,cell*0.06);
      if(mode==='ghost'){c.strokeStyle='rgba(231,224,207,.30)';c.lineWidth=1;c.strokeRect(px+p,py+p,cell-2*p,cell-2*p);return;}
      c.fillStyle=hi?'#F2E4C0':col; c.fillRect(px+p,py+p,cell-2*p,cell-2*p);
      c.fillStyle='rgba(255,255,255,.13)'; c.fillRect(px+p,py+p,cell-2*p,(cell-2*p)*.34);
      c.strokeStyle='rgba(0,0,0,.3)'; c.strokeRect(px+p,py+p,cell-2*p,cell-2*p); };
    for(const [k,idx] of board){ const [x,y]=k.split(',').map(Number); dc(x,y,PIECES[idx].color,'solid', flash&&flash.keys.has(k)); }
    if(live()){ const gp=ghostPos();
      for(const cc of current.cells){ const y=gp[1]+cc[1]; if(y>=0) dc(mod(gp[0]+cc[0],Wd),y,PIECES[current.idx].color,'ghost'); }
      for(const cc of current.cells){ const y=current.pos[1]+cc[1]; if(y>=0) dc(mod(current.pos[0]+cc[0],Wd),y,PIECES[current.idx].color,'solid'); } }
  }
  function collectCubes(filters){ filters=filters||[]; const cs=Math.cos(yaw),sn=Math.sin(yaw); const cubes=[];
    for(const [k,idx] of board){ const cc=k.split(',').map(Number);
      if(filters.some(f=>cc[f.ax]!==f.val)) continue;
      cubes.push({x:cc[0],y:cc[1],z:cc[D-1],color:shade(PIECES[idx].color,0.92),wire:false,hi:flash&&flash.keys.has(k)}); }
    if(live()){ const gp=ghostPos();
      const push=(pos,wire)=>{ for(const cc of current.cells){ const world=cc.map((v,i)=>v+pos[i]);
        if(filters.some(f=>mod(world[f.ax],SIZE[f.ax])!==f.val)) continue; const z=world[D-1]; if(z<0)continue;
        cubes.push({x:mod(world[0],SIZE[0]),y:mod(world[1],SIZE[1]),z,color:wire?null:PIECES[current.idx].color,wire}); } };
      push(gp,true); push(current.pos,false); }
    cubes.sort((a,b)=>((a.x+0.5-FW/2)*cs+(a.y+0.5-FD/2)*sn+(H-1-a.z)*1.2)-((b.x+0.5-FW/2)*cs+(b.y+0.5-FD/2)*sn+(H-1-b.z)*1.2));
    return cubes; }
  function render3D(){ isoWell();
    if(live()){ const foot=new Set(); for(const cc of current.cells)foot.add(mod(current.pos[0]+cc[0],SIZE[0])+','+mod(current.pos[1]+cc[1],SIZE[1]));
      for(const f of foot){ const[fx,fy]=f.split(',').map(Number); quad(c,[P(fx+.06,fy+.06,0),P(fx+.94,fy+.06,0),P(fx+.94,fy+.94,0),P(fx+.06,fy+.94,0)],'rgba(212,162,78,.15)',null); } }
    for(const cu of collectCubes()) drawCube(c,cu.x,cu.y,cu.z,cu.color,cu.wire,cu.hi); }
  function renderSlices(){
    const extra=[]; for(let i=2;i<D-1;i++) extra.push(i);
    const a2=SIZE[2], a3=extra.length>1?SIZE[3]:1;
    const cols=a2, rows=a3, rw=PW/cols, rh=PH/rows;
    for(let v3=0; v3<a3; v3++) for(let v2=0; v2<a2; v2++){
      isoFit(SIZE[0],SIZE[1], PX+v2*rw, rw, rh, PY+v3*rh); isoWell();
      const filters=[{ax:2,val:v2}]; if(extra.length>1) filters.push({ax:3,val:v3});
      if(live()){ const foot=new Set();
        for(const cc of current.cells){ if(filters.some(f=>mod(current.pos[f.ax]+cc[f.ax],SIZE[f.ax])!==f.val)) continue;
          foot.add(mod(current.pos[0]+cc[0],SIZE[0])+','+mod(current.pos[1]+cc[1],SIZE[1])); }
        for(const f of foot){ const[fx,fy]=f.split(',').map(Number); quad(c,[P(fx+.06,fy+.06,0),P(fx+.94,fy+.06,0),P(fx+.94,fy+.94,0),P(fx+.06,fy+.94,0)],'rgba(212,162,78,.15)',null); } }
      for(const cu of collectCubes(filters)) drawCube(c,cu.x,cu.y,cu.z,cu.color,cu.wire,cu.hi);
      c.fillStyle='rgba(212,162,78,.6)'; c.font='9px monospace'; c.textAlign='center';
      c.fillText(extra.length>1?('w='+v2+','+v3):('w='+v2), PX+v2*rw+rw/2, PY+v3*rh+rh-3);
    } }

  // ---- HUD ----
  function tierLabel(){ return D+'D'; }
  function renderHUD(){
    c.fillStyle=PANEL; c.fillRect(0,0,CW,HUD_H);
    c.fillStyle=LINEC; c.fillRect(0,HUD_H-1,CW,1);
    c.textAlign='left'; c.textBaseline='alphabetic';
    c.fillStyle=GOLD; c.font='bold 15px Georgia, serif'; c.fillText('LVL5', 8, 23);
    c.fillStyle=MUTED; c.font='8px monospace'; c.fillText(tierLabel(), 50, 14);
    c.fillStyle=INK; c.font='9px monospace';
    c.fillText('PLANES '+PLANES.length, 50, 25);
    // score / level / lines, right-aligned cluster
    c.textAlign='right';
    c.fillStyle=GOLD; c.font='bold 14px monospace'; c.fillText(score.toLocaleString(), CW-8, 15);
    c.fillStyle=MUTED; c.font='8px monospace';
    c.fillText('LV '+level+'   LAYERS '+layers+(combo>1?('   x'+combo):''), CW-8, 27);
    // next-piece chip (centre)
    miniNext(CW/2-16, 4, 30, HUD_H-8);
  }
  function miniNext(bx,by,bw,bh){
    if(nextIdx===null||nextIdx===undefined) return;
    const pc=PIECES[nextIdx], cells=pc.cells, Dl=cells[0].length;
    let X=0,Y=0; for(const cc of cells){X=Math.max(X,cc[0]);Y=Math.max(Y,cc[1]);}
    const sc=Math.min(bw/(X+1.6),bh/(Y+1.6)), ox=bx+(bw-(X+1)*sc)/2, oy=by+(bh-(Y+1)*sc)/2;
    c.fillStyle=pc.color;
    for(const cc of cells){ c.fillRect(ox+cc[0]*sc+0.5, oy+cc[1]*sc+0.5, sc-1, sc-1); }
  }

  // ---- adaptive on-canvas control pad ----
  function buildPad(){
    const rows=[];
    const rot=[]; for(let i=0;i<PLANES.length;i++) rot.push({act:'rot:'+i, label:'R'+(i+1)});
    for(let s=0;s<rot.length;s+=6) rows.push(rot.slice(s,s+6));
    if(D===2){ rows.push([{act:'pan:left',label:'<'},{act:'rot:0',label:'ROT'},{act:'pan:right',label:'>'}]); }
    else { rows.push([{act:'pan:up',label:'BACK'},{act:'pan:left',label:'<'},{act:'pan:down',label:'FRNT'},{act:'pan:right',label:'>'}]); }
    const extra=[]; for(let i=2;i<D-1;i++) extra.push(i);
    if(extra.length){ const r=[]; const NM=['U','V'];
      extra.forEach((ax,k)=>{ r.push({act:'axis:'+ax+':-1',label:NM[k]+'-'}); r.push({act:'axis:'+ax+':1',label:NM[k]+'+'}); });
      rows.push(r); }
    const act=[{act:'hold',label:'HOLD'},{act:'soft',label:'SOFT'},{act:'hard',label:'DROP'}];
    if(D>=3) act.push({act:'orbit',label:'ORBIT'});
    if(D>=5) act.push({act:'iso',label:'ISO'});
    rows.push(act);
    // size the pad band to the row count, then place rects
    const gap=3, rowH=Math.max(20, Math.min(26, Math.floor((CH*0.42-gap*(rows.length+1))/rows.length)));
    PAD_H = rows.length*(rowH+gap)+gap;
    PADS=[];
    let y=CH-PAD_H+gap;
    for(const row of rows){
      const n=row.length, bw=(CW-gap*(n+1))/n;
      let x=gap;
      for(const b of row){ PADS.push({x,y,w:bw,h:rowH,act:b.act,label:b.label}); x+=bw+gap; }
      y+=rowH+gap;
    }
  }
  function renderPad(){
    c.textAlign='center'; c.textBaseline='middle';
    for(const b of PADS){
      const rot=b.act.indexOf('rot')===0 || b.act==='iso';
      c.fillStyle='rgba(28,39,58,.95)'; c.fillRect(b.x,b.y,b.w,b.h);
      c.strokeStyle=LINEC; c.lineWidth=1; c.strokeRect(b.x+0.5,b.y+0.5,b.w-1,b.h-1);
      c.fillStyle=rot?GOLDS:MUTED; c.font='bold 9px monospace';
      c.fillText(b.label, b.x+b.w/2, b.y+b.h/2+1);
    }
    c.textBaseline='alphabetic';
  }
  function doAct(a){
    const parts=a.split(':');
    if(a==='soft'){ softHeld=true; softDrop(); }
    else if(a==='hard') hardDrop(); else if(a==='hold') hold(); else if(a==='orbit') orbit(1); else if(a==='iso') isoRotate();
    else if(parts[0]==='rot') rotate(+parts[1]); else if(parts[0]==='pan') panNamed(parts[1]); else if(parts[0]==='axis') panAxis(+parts[1],+parts[2]);
  }

  // ---- overlay (topout / pause / tier splash) ----
  function renderOverlay(){
    if(splash){ c.fillStyle='rgba(15,22,34,.6)'; c.fillRect(PX,PY,PW,PH);
      c.fillStyle=GOLD; c.font='bold 22px Georgia, serif'; c.textAlign='center';
      c.fillText(splash.text, PX+PW/2, PY+PH/2); c.textAlign='left'; return; }
    if(over){ c.fillStyle='rgba(15,22,34,.86)'; c.fillRect(PX,PY,PW,PH);
      c.fillStyle=GOLD; c.font='bold 18px Georgia, serif'; c.textAlign='center';
      c.fillText('TOPPED OUT', PX+PW/2, PY+PH/2-14);
      c.fillStyle=INK; c.font='10px monospace';
      c.fillText('tier '+D+'D  score '+score.toLocaleString(), PX+PW/2, PY+PH/2+6);
      c.fillStyle=MUTED; c.fillText('SPACE to restart', PX+PW/2, PY+PH/2+24);
      c.textAlign='left'; }
  }

  function orbit(dir){ viewIdx=mod(viewIdx+dir,4); yaw=BASE_YAW+viewIdx*Math.PI/2; if(D===3)isoFit(SIZE[0],SIZE[1],PX,PW,PH,PY); }

  // ---- lifecycle ----
  function begin(){ setTier(2,false); started=true; over=false; paused=false; softHeld=false; dropAcc=0;
    lastT=performance.now(); lastScore=-1; overReported=false; spawn(); pushScore(); }

  // ---- input ----
  const ROT_KEYS=['KeyZ','KeyX','KeyC','KeyV','KeyB','KeyN','KeyM','Comma','Period','Slash'];
  function kd(e){
    if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Space','ShiftLeft','ShiftRight'].includes(e.code)) e.preventDefault();
    if(over){ if(e.code==='Space') begin(); return; }
    if(e.code==='ArrowLeft')panNamed('left'); else if(e.code==='ArrowRight')panNamed('right');
    else if(e.code==='ArrowUp'){ if(D===2)rotate(0); else panNamed('up'); }
    else if(e.code==='ArrowDown'){ if(D===2){softHeld=true;softDrop();} else panNamed('down'); }
    else if(e.code==='KeyQ'&&D>=4)panAxis(2,-1); else if(e.code==='KeyE'&&D>=4)panAxis(2,1);
    else if(e.code==='KeyR'&&D>=5)panAxis(3,-1); else if(e.code==='KeyF'&&D>=5)panAxis(3,1);
    else if(e.code==='KeyG'&&D>=5)isoRotate();
    else if(ROT_KEYS.includes(e.code)){ const i=ROT_KEYS.indexOf(e.code); if(i<PLANES.length)rotate(i); }
    else if(e.code==='ShiftLeft'||e.code==='ShiftRight'){softHeld=true;softDrop();}
    else if(e.code==='Space')hardDrop(); else if(e.code==='KeyH')hold();
    else if(e.code==='BracketLeft')orbit(-1); else if(e.code==='BracketRight')orbit(1);
    else if(e.code==='KeyP'){ if(started&&!over){ paused=!paused; if(!paused)lastT=performance.now(); } }
  }
  function ku(e){ if(['ShiftLeft','ShiftRight','ArrowDown'].includes(e.code))softHeld=false; }
  function pd(e){ const r=cv.getBoundingClientRect();
    const mx=(e.clientX-r.left)*(cv.width/r.width), my=(e.clientY-r.top)*(cv.height/r.height);
    if(over){ begin(); return; }
    for(const b of PADS){ if(mx>=b.x&&mx<=b.x+b.w&&my>=b.y&&my<=b.y+b.h){ e.preventDefault(); doAct(b.act); return; } }
  }
  function pu(){ softHeld=false; }
  window.addEventListener('keydown',kd); window.addEventListener('keyup',ku);
  cv.addEventListener('pointerdown',pd); window.addEventListener('pointerup',pu);

  // ---- main loop ----
  let on=true;
  function tick(t){ if(!on) return; requestAnimationFrame(tick);
    if(live()){
      const dt=Math.min(100,t-lastT); lastT=t;
      const interval=softHeld?Math.min(50,speedMs()):speedMs();
      if(grounded()){ lockTimer+=dt; if(lockTimer>=GROUND_LOCK) lock(); }
      else { dropAcc+=dt; while(dropAcc>=interval){ dropAcc-=interval; const p=current.pos.slice(); p[D-1]++;
          if(!collide(current.cells,p)){ current.pos=p; if(softHeld){score+=1;} } else break; } lockTimer=0; }
      if(flash && t-flash.t>FLASH_MS) flash=null;
      pushScore();
    } else { lastT=t; }
    render();
  }

  begin(); render(); requestAnimationFrame(tick);

  // ---- stop: cancel loop, drop every listener and timer ----
  return ()=>{ on=false;
    window.removeEventListener('keydown',kd); window.removeEventListener('keyup',ku);
    cv.removeEventListener('pointerdown',pd); window.removeEventListener('pointerup',pu);
    for(const id of timers){ clearTimeout(id); } timers.length=0;
  };
};
})();
