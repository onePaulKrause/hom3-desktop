// HOM3 Arcade -- original games, authored for HOM3 (LVL5 lives in lvl5.js).
// Mechanics are old as dirt and not protectable; every line of code and
// every pixel here is fresh. No third-party assets, no trademarks.
(function(){
const G = window.HomeArcade = {};
function setup(canvas){ const c=canvas.getContext('2d'); c.imageSmoothingEnabled=false; return c; }
function loop(fn){ let on=true; function f(){ if(!on) return; fn(); requestAnimationFrame(f);} requestAnimationFrame(f); return ()=>{on=false}; }
const FG='#9fc7b0', DIM='rgba(159,199,176,.35)', BG='#0a0f0d', HOT='#d4c879';

// ---- 1. SERPENT (snake mechanics) ----
G.wormie = function(cv, onScore, onOver){
  onOver=onOver||function(){};
  const c=setup(cv), N=20, S=cv.width/N;
  let snake=[[10,10]], dir=[1,0], food=[15,10], score=0, dead=false, t=0, reported=false;
  function key(e){ const k=e.key;
    if(k==='ArrowUp'&&dir[1]!==1)dir=[0,-1]; if(k==='ArrowDown'&&dir[1]!==-1)dir=[0,1];
    if(k==='ArrowLeft'&&dir[0]!==1)dir=[-1,0]; if(k==='ArrowRight'&&dir[0]!==-1)dir=[1,0];
    if(dead&&k===' '){snake=[[10,10]];dir=[1,0];score=0;dead=false;reported=false;}
    if(['ArrowUp','ArrowDown','ArrowLeft','ArrowRight',' '].includes(k)) e.preventDefault(); }
  window.addEventListener('keydown',key);
  const stop = loop(()=>{ t++;
    if(!dead && t%7===0){
      const h=[(snake[0][0]+dir[0]+N)%N,(snake[0][1]+dir[1]+N)%N];
      if(snake.some(s=>s[0]===h[0]&&s[1]===h[1])){ dead=true; if(!reported){reported=true; onOver(score);} }
      else { snake.unshift(h);
        if(h[0]===food[0]&&h[1]===food[1]){ score+=10; onScore(score);
          food=[Math.random()*N|0,Math.random()*N|0]; }
        else snake.pop(); } }
    c.fillStyle=BG; c.fillRect(0,0,cv.width,cv.height);
    c.fillStyle=HOT; c.fillRect(food[0]*S+2,food[1]*S+2,S-4,S-4);
    c.fillStyle=FG; snake.forEach(s=>c.fillRect(s[0]*S+1,s[1]*S+1,S-2,S-2));
    if(dead){ c.fillStyle=HOT; c.font='16px monospace'; c.fillText('wrecked — SPACE to retry',60,cv.height/2); }
  });
  return ()=>{ stop(); window.removeEventListener('keydown',key); };
};

// ---- 2. BRICKFALL (breakout mechanics) ----
G.brickfall = function(cv, onScore, onOver){
  onOver=onOver||function(){};
  const c=setup(cv); const W=cv.width, H=cv.height;
  const COLS=10, ROWS=5, M=W*0.012, GAP=W*0.008;
  const BW=(W-2*M-(COLS-1)*GAP)/COLS, BH=H*0.035, TOP=H*0.06, RGAP=BH*0.4;
  const PW=W*0.16, PH=Math.max(6,H*0.018), PY=H-H*0.08, R=Math.max(4,W*0.012), SP=H/170;
  let px=W/2, bx=W/2, by=PY-R*3, vx=SP, vy=-SP, score=0, dead=false, reported=false, bricks=[];
  function build(){ bricks=[]; for(let r=0;r<ROWS;r++)for(let q=0;q<COLS;q++)
    bricks.push({x:M+q*(BW+GAP), y:TOP+r*(BH+RGAP), a:true}); }
  function reset(){ build(); bx=W/2; by=PY-R*3; vx=SP*(Math.random()<.5?-1:1); vy=-SP; score=0; dead=false; reported=false; }
  function mv(e){ const r=cv.getBoundingClientRect(); px=(e.clientX-r.left)*(W/r.width); }
  function key(e){ if(dead&&e.key===' ') reset(); }
  cv.addEventListener('mousemove',mv); window.addEventListener('keydown',key);
  reset();
  const stop = loop(()=>{
    if(!dead){ bx+=vx; by+=vy;
      if(bx<R||bx>W-R)vx=-vx; if(by<R)vy=-vy;
      if(vy>0 && by+R>=PY && by+R<=PY+PH+Math.abs(vy) && bx>=px-PW/2 && bx<=px+PW/2){ vy=-Math.abs(vy); vx=(bx-px)/(PW/2)*SP*1.1; }
      if(by-R>H){ dead=true; if(!reported){reported=true; onOver(score);} }
      for(const b of bricks){ if(b.a && bx>b.x && bx<b.x+BW && by-R<b.y+BH && by+R>b.y){ b.a=false; vy=-vy; score+=5; onScore(score); break; } }
    }
    c.fillStyle=BG; c.fillRect(0,0,W,H);
    c.fillStyle=DIM; for(const b of bricks) if(b.a) c.fillRect(b.x,b.y,BW,BH);
    c.fillStyle=FG; c.fillRect(px-PW/2,PY,PW,PH); c.beginPath(); c.arc(bx,by,R,0,7); c.fill();
    if(dead){ c.fillStyle=HOT; c.font='16px monospace'; c.textAlign='center'; c.fillText('dropped -- SPACE to retry', W/2, H/2); c.textAlign='left'; }
  });
  return ()=>{ stop(); cv.removeEventListener('mousemove',mv); window.removeEventListener('keydown',key); };
};

// ---- 3. DRIFTER (asteroids mechanics) -- named levels, evolving shapes, paced fire ----
G.drifter = function(cv, onScore, onOver){
  onOver=onOver||function(){};
  const c=setup(cv);
  // Named levels; difficulty keeps scaling past the last name.
  const NAMES=['THE DRIFT','DEBRIS BELT','THE SHOALS','SHATTER ZONE','THE SWARM','DEEP DARK','EVENT HORIZON'];
  // Fire cooldown: previously every keydown (plus OS key-repeat) spawned a shot,
  // so holding fire while rotating was a spin-and-win spray. A cooldown gates
  // cadence regardless of key-repeat. Tuned ~10% slower than a snappy ~6/sec
  // baseline -> ~5.4/sec. Deliberately gentle: holding still fires, it just paces.
  const FIRE_CD=11;
  let level=0, ship, shots, rocks, score=0, dead=false, reported=false, keys={}, fireTimer=0, banner=0;
  function shapeSides(lv){ return lv<=0?0:Math.max(3, 8-lv); }   // L1 circle, then 7,6,5,4,3...
  function mkRock(lv,x,y){ const sides=shapeSides(lv), verts=[];
    if(sides){ for(let i=0;i<sides;i++) verts.push(0.72+Math.random()*0.46); }  // jagged radii
    const sp=0.8+lv*0.35;
    return {x:(x==null?Math.random()*cv.width:x), y:(y==null?Math.random()*cv.height:y),
      vx:(Math.random()*2-1)*sp, vy:(Math.random()*2-1)*sp, r:17+Math.random()*14,
      sides, verts, ang:Math.random()*6.28, spin:(Math.random()-0.5)*0.05}; }
  function startLevel(lv){ level=lv; rocks=[]; const count=5+lv;
    for(let i=0;i<count;i++) rocks.push(mkRock(lv, 0, Math.random()*cv.height)); banner=110; }
  function reset(){ score=0; dead=false; reported=false; shots=[];
    ship={x:cv.width/2,y:cv.height/2,a:0,vx:0,vy:0}; fireTimer=0; startLevel(0); }
  function fire(){ if(fireTimer>0)return; fireTimer=FIRE_CD;
    shots.push({x:ship.x,y:ship.y,vx:Math.cos(ship.a)*6+ship.vx,vy:Math.sin(ship.a)*6+ship.vy,t:60}); }
  function kd(e){ keys[e.key]=true; if(e.key===' '){ e.preventDefault(); if(dead){ reset(); } else fire(); } }
  function ku(e){ keys[e.key]=false; }
  window.addEventListener('keydown',kd); window.addEventListener('keyup',ku);
  function rockPath(r){ c.beginPath();
    if(!r.sides){ c.arc(r.x,r.y,r.r,0,7); }
    else { for(let i=0;i<r.sides;i++){ const a=r.ang+i/r.sides*6.2832, rad=r.r*r.verts[i];
        const px=r.x+Math.cos(a)*rad, py=r.y+Math.sin(a)*rad; if(i===0)c.moveTo(px,py); else c.lineTo(px,py); }
      c.closePath(); } }
  reset();
  const stop = loop(()=>{
    if(!dead){
      if(fireTimer>0)fireTimer--;
      if(keys.ArrowLeft)ship.a-=.08; if(keys.ArrowRight)ship.a+=.08;
      if(keys.ArrowUp){ship.vx+=Math.cos(ship.a)*.12; ship.vy+=Math.sin(ship.a)*.12;}
      ship.x=(ship.x+ship.vx+cv.width)%cv.width; ship.y=(ship.y+ship.vy+cv.height)%cv.height;
      shots.forEach(s=>{s.x+=s.vx;s.y+=s.vy;s.t--;}); shots=shots.filter(s=>s.t>0);
      rocks.forEach(r=>{ r.x=(r.x+r.vx+cv.width)%cv.width; r.y=(r.y+r.vy+cv.height)%cv.height; r.ang+=r.spin;
        if(Math.hypot(r.x-ship.x,r.y-ship.y)<r.r+6){ dead=true; if(!reported){reported=true; onOver(score);} } });
      shots.forEach(s=>rocks.forEach(r=>{ if(Math.hypot(r.x-s.x,r.y-s.y)<r.r){ s.t=0; r.r-=9; score+=10; onScore(score);}}));
      rocks=rocks.filter(r=>r.r>7);
      if(!rocks.length) startLevel(level+1);
      if(banner>0)banner--;
    }
    c.fillStyle=BG; c.fillRect(0,0,cv.width,cv.height);
    c.strokeStyle=FG; c.lineWidth=1; rocks.forEach(r=>{ rockPath(r); c.stroke(); });
    c.fillStyle=HOT; shots.forEach(s=>c.fillRect(s.x-1,s.y-1,3,3));
    if(!dead){ c.save(); c.translate(ship.x,ship.y); c.rotate(ship.a);
      c.strokeStyle=FG; c.beginPath(); c.moveTo(10,0); c.lineTo(-7,-6); c.lineTo(-7,6); c.closePath(); c.stroke(); c.restore(); }
    const nm=NAMES[Math.min(level,NAMES.length-1)]+(level>=NAMES.length?(' +'+(level-NAMES.length+1)):'');
    c.fillStyle=DIM; c.font='11px monospace'; c.textAlign='left'; c.fillText('LV '+(level+1)+'  '+nm, 8, 16);
    if(banner>0 && !dead){ c.fillStyle=HOT; c.font='bold 18px monospace'; c.textAlign='center'; c.fillText(nm, cv.width/2, cv.height/2-10); }
    if(dead){ c.fillStyle=HOT; c.font='16px monospace'; c.textAlign='center'; c.fillText('drifted out -- SPACE to retry', cv.width/2, cv.height/2); }
    c.textAlign='left';
  });
  return ()=>{ stop(); window.removeEventListener('keydown',kd); window.removeEventListener('keyup',ku); };
};

// ---- 4. STACK16 (merge-tiles mechanics) ----
G.stack16 = function(cv, onScore, onOver){
  onOver=onOver||function(){};
  const c=setup(cv), N=4, S=cv.width/N; let g=[], score=0, over=false, reported=false;
  function reset(){ g=Array.from({length:N},()=>Array(N).fill(0)); score=0; over=false; reported=false; add(); add(); }
  function add(){ const e=[]; g.forEach((row,y)=>row.forEach((v,x)=>{if(!v)e.push([x,y]);}));
    if(e.length){ const [x,y]=e[Math.random()*e.length|0]; g[y][x]=Math.random()<.9?2:4; } }
  function slide(row){ let a=row.filter(v=>v);
    for(let i=0;i<a.length-1;i++) if(a[i]===a[i+1]){ a[i]*=2; score+=a[i]; onScore(score); a.splice(i+1,1); }
    while(a.length<N)a.push(0); return a; }
  function canMove(){ for(let y=0;y<N;y++)for(let x=0;x<N;x++){ if(!g[y][x])return true;
      if(x+1<N&&g[y][x]===g[y][x+1])return true; if(y+1<N&&g[y][x]===g[y+1][x])return true; } return false; }
  function key(e){ const k=e.key;
    if(k===' '){ reset(); e.preventDefault(); return; }
    if(over)return; const before=JSON.stringify(g);
    if(k==='ArrowLeft') g=g.map(slide);
    else if(k==='ArrowRight') g=g.map(r=>slide(r.slice().reverse()).reverse());
    else if(k==='ArrowUp'||k==='ArrowDown'){ for(let x=0;x<N;x++){ let col=g.map(r=>r[x]);
        if(k==='ArrowDown')col.reverse(); col=slide(col); if(k==='ArrowDown')col.reverse();
        col.forEach((v,y)=>g[y][x]=v); } } else return;
    e.preventDefault(); if(JSON.stringify(g)!==before) add();
    if(!canMove()){ over=true; if(!reported){reported=true; onOver(score);} } }
  window.addEventListener('keydown',key); reset();
  const stop = loop(()=>{ c.fillStyle=BG; c.fillRect(0,0,cv.width,cv.height);
    g.forEach((row,y)=>row.forEach((v,x)=>{ c.strokeStyle=DIM; c.strokeRect(x*S+3,y*S+3,S-6,S-6);
      if(v){ c.fillStyle=v>=128?HOT:FG; c.font='bold '+(v>=1024?20:26)+'px monospace';
        c.textAlign='center'; c.fillText(v, x*S+S/2, y*S+S/2+9); } }));
    if(over){ c.fillStyle='rgba(10,15,13,.82)'; c.fillRect(0,0,cv.width,cv.height);
      c.fillStyle=HOT; c.font='bold 18px monospace'; c.textAlign='center'; c.fillText('no moves -- SPACE to reset', cv.width/2, cv.height/2); }
    c.textAlign='left'; });
  return ()=>{ stop(); window.removeEventListener('keydown',key); };
};

// ---- card helpers (shared by blackjack + holdem) ----
const SUITS=['\u2660','\u2665','\u2666','\u2663'], RANKS=['A','2','3','4','5','6','7','8','9','10','J','Q','K'];
function newDeck(){ const d=[]; for(const s of SUITS) for(const r of RANKS) d.push({r,s}); 
  for(let i=d.length-1;i>0;i--){ const j=Math.random()*(i+1)|0; [d[i],d[j]]=[d[j],d[i]]; } return d; }
function isRed(s){ return s==='\u2665'||s==='\u2666'; }
function drawCard(c, card, x, y, w, h, faceDown){
  c.fillStyle = faceDown ? '#16240f' : '#f4f4ec';
  c.strokeStyle = DIM; c.lineWidth=1;
  c.beginPath(); c.roundRect ? c.roundRect(x,y,w,h,Math.max(3,w*0.14)) : c.rect(x,y,w,h); c.fill(); c.stroke();
  if(faceDown){ c.strokeStyle=FG; c.strokeRect(x+w*0.14,y+h*0.10,w*0.72,h*0.80); return; }
  c.fillStyle = isRed(card.s) ? '#c0392b' : '#1a1a1a';
  c.textAlign='left';
  c.font='bold '+Math.round(h*0.36)+'px monospace'; c.fillText(card.r, x+w*0.14, y+h*0.40);
  c.font=Math.round(h*0.42)+'px monospace'; c.fillText(card.s, x+w*0.14, y+h*0.86);
}
function btn(c, label, x, y, w, h, on){
  c.fillStyle = on ? 'rgba(159,199,176,.18)' : 'rgba(159,199,176,.06)';
  c.strokeStyle = on ? FG : DIM; c.lineWidth=1.5;
  c.beginPath(); c.roundRect ? c.roundRect(x,y,w,h,6) : c.rect(x,y,w,h); c.fill(); c.stroke();
  c.fillStyle = on ? FG : DIM; c.font='bold '+Math.max(11,Math.round(h*0.42))+'px monospace'; c.textAlign='center';
  c.fillText(label, x+w/2, y+h/2+Math.round(h*0.16));
  return {x,y,w,h};
}
function hitZone(z, mx, my){ return mx>=z.x && mx<=z.x+z.w && my>=z.y && my<=z.y+z.h; }

// ---- BLACKJACK (up to 4 seats: hotseat humans + AI fill) ----
G.blackjack = function(cv, onScore, onOver){
  onOver=onOver||function(){};
  const c=setup(cv); const BET=10;
  let seats=[], dealer=[], deck=[], phase='config', active=0;
  let nHumans=1, aiFill=true, zones={};
  function humanCount(){ return seats.filter(s=>s.kind==='human').length; }
  function humanProfit(){ return seats.filter(s=>s.kind==='human').reduce((a,s)=>a+s.bank,0) - 100*humanCount(); }
  function report(){ onScore(humanProfit()); }
  function buildSeats(){ seats=[]; const ai = aiFill ? (4-nHumans) : 0;
    for(let i=0;i<nHumans;i++) seats.push({kind:'human',hand:[],bank:100,done:false,res:''});
    for(let i=0;i<ai;i++) seats.push({kind:'ai',hand:[],bank:100,done:false,res:''}); }
  function val(hand){ let t=0,a=0; for(const k of hand){ if(k.r==='A'){a++;t+=11;}
    else if(['J','Q','K'].includes(k.r)) t+=10; else t+=parseInt(k.r);} while(t>21&&a){t-=10;a--;} return t; }
  function startRound(){ deck=newDeck(); dealer=[deck.pop(),deck.pop()];
    for(const s of seats){ if(s.bank<BET) s.bank=100; s.hand=[deck.pop(),deck.pop()]; s.done=false; s.res=''; }
    phase='play'; active=0; report(); stepAuto(); }
  function curSeat(){ return seats[active]; }
  function advance(){ active++; if(active>=seats.length){ dealerPlay(); } else stepAuto(); }
  function stepAuto(){ const s=seats[active]; if(!s) return;
    if(s.done){ advance(); return; }
    if(s.kind==='ai'){ while(val(s.hand)<17) s.hand.push(deck.pop()); s.done=true; advance(); } }
  function hit(){ const s=curSeat(); if(phase!=='play'||!s||s.kind!=='human'||s.done)return;
    s.hand.push(deck.pop()); if(val(s.hand)>21){ s.done=true; advance(); } }
  function stand(){ const s=curSeat(); if(phase!=='play'||!s||s.kind!=='human'||s.done)return; s.done=true; advance(); }
  function dealerPlay(){ phase='resolve'; while(val(dealer)<17) dealer.push(deck.pop()); const dv=val(dealer);
    for(const s of seats){ const sv=val(s.hand);
      if(sv>21){ s.bank-=BET; s.res='BUST'; }
      else if(dv>21||sv>dv){ s.bank+=BET; s.res='WIN'; }
      else if(sv<dv){ s.bank-=BET; s.res='LOSE'; }
      else s.res='PUSH'; }
    phase='done'; report(); }
  function renderConfig(){ const W=cv.width,H=cv.height,f=H/400;
    c.fillStyle=FG; c.font='bold '+Math.round(18*f)+'px monospace'; c.textAlign='center';
    c.fillText('BLACKJACK', W/2, H*0.14);
    c.fillStyle=DIM; c.font=Math.round(11*f)+'px monospace'; c.fillText('up to 4 seats -- AI fills the rest', W/2, H*0.19);
    c.fillStyle=FG; c.textAlign='left'; c.font=Math.round(12*f)+'px monospace'; c.fillText('HUMANS', W*0.1, H*0.345);
    const hb=W*0.10, hh=H*0.06, hy=H*0.31;
    zones.h1=btn(c,'1',W*0.36,hy,hb,hh,nHumans===1); zones.h2=btn(c,'2',W*0.48,hy,hb,hh,nHumans===2);
    zones.h3=btn(c,'3',W*0.60,hy,hb,hh,nHumans===3); zones.h4=btn(c,'4',W*0.72,hy,hb,hh,nHumans===4);
    c.fillStyle=FG; c.textAlign='left'; c.fillText('AI FILL', W*0.1, H*0.485);
    zones.ai=btn(c, aiFill?'ON':'OFF', W*0.36,H*0.45,W*0.18,hh, aiFill);
    c.fillStyle=DIM; c.font=Math.round(11*f)+'px monospace'; c.textAlign='center';
    c.fillText(nHumans+' human'+(nHumans>1?'s':'')+(aiFill&&4-nHumans>0?(' + '+(4-nHumans)+' AI'):''), W/2, H*0.60);
    zones.start=btn(c,'DEAL',W*0.36,H*0.70,W*0.28,H*0.08,true); }
  function click(e){ const r=cv.getBoundingClientRect(); const mx=(e.clientX-r.left)*(cv.width/r.width), my=(e.clientY-r.top)*(cv.height/r.height);
    if(phase==='config'){
      if(zones.h1&&hitZone(zones.h1,mx,my))nHumans=1; else if(zones.h2&&hitZone(zones.h2,mx,my))nHumans=2;
      else if(zones.h3&&hitZone(zones.h3,mx,my))nHumans=3; else if(zones.h4&&hitZone(zones.h4,mx,my))nHumans=4;
      else if(zones.ai&&hitZone(zones.ai,mx,my))aiFill=!aiFill;
      else if(zones.start&&hitZone(zones.start,mx,my)){ buildSeats(); startRound(); }
      return; }
    if(phase==='play'){ const s=curSeat(); if(s&&s.kind==='human'){
        if(zones.hit&&hitZone(zones.hit,mx,my))hit(); else if(zones.stand&&hitZone(zones.stand,mx,my))stand(); } }
    else if(phase==='done'){ if(zones.deal&&hitZone(zones.deal,mx,my)) startRound(); } }
  cv.addEventListener('click',click);
  const stop=loop(()=>{ c.fillStyle=BG; c.fillRect(0,0,cv.width,cv.height); zones={};
    if(phase==='config'){ renderConfig(); return; }
    const W=cv.width, H=cv.height, f=H/400, cw=Math.round(34*f), ch=Math.round(48*f);
    c.fillStyle=FG; c.font='bold '+Math.round(13*f)+'px monospace'; c.textAlign='left';
    c.fillText('DEALER '+((phase==='done'||phase==='resolve')?val(dealer):'?'), W*0.025, H*0.05);
    dealer.forEach((k,i)=> drawCard(c,k,W*0.025+i*(cw*0.85),H*0.065,cw,ch, i>0&&phase==='play'));
    const n=seats.length, colW=W/n;
    const labelY=H*0.30, cardY=H*0.33, cardStep=ch*0.34, bankY=H*0.80, resY=H*0.835, rectY=H*0.31, rectH=H*0.52;
    for(let i=0;i<n;i++){ const s=seats[i], x=i*colW;
      const activeNow = phase==='play' && i===active && s.kind==='human';
      c.fillStyle=(i===active&&phase==='play')?HOT:DIM; c.font='bold '+Math.round(11*f)+'px monospace'; c.textAlign='center';
      c.fillText((s.kind==='ai'?'AI':'P')+(i+1)+'  '+val(s.hand), x+colW/2, labelY);
      s.hand.forEach((k,j)=> drawCard(c,k,x+colW/2-cw/2,cardY+j*cardStep,cw,ch,false));
      c.fillStyle=FG; c.font=Math.round(11*f)+'px monospace'; c.fillText('$'+s.bank, x+colW/2, bankY);
      if(s.res){ c.fillStyle=s.res==='WIN'?HOT:DIM; c.fillText(s.res, x+colW/2, resY); }
      if(activeNow){ c.strokeStyle=HOT; c.lineWidth=1.5; c.strokeRect(x+2,rectY,colW-4,rectH); }
    }
    c.textAlign='center';
    const bw=W*0.30, bh=H*0.07, by=H*0.90;
    if(phase==='play'){ const s=curSeat();
      if(s&&s.kind==='human'){ zones.hit=btn(c,'HIT',W*0.12,by,bw,bh,true); zones.stand=btn(c,'STAND',W*0.58,by,bw,bh,true); }
      else { c.fillStyle=DIM; c.font=Math.round(11*f)+'px monospace'; c.fillText('AI'+(active+1)+' playing...', W/2, H*0.96); } }
    else if(phase==='done'){ zones.deal=btn(c,'NEW ROUND',W*0.32,by,W*0.36,bh,true); }
  });
  return ()=>{ stop(); cv.removeEventListener('click',click); };
};

// ---- TEXAS HOLD'EM (up to 4 seats: hotseat humans + AI fill) ----
G.holdem = function(cv, onScore, onOver){
  onOver=onOver||function(){};
  const c=setup(cv); const ANTE=5, CALL=5;
  let seats=[], board=[], deck=[], phase='config', street=0, actor=0, pot=0, msg='';
  let nHumans=1, aiFill=true, zones={};
  const STREETS=['preflop','flop','turn','river'];
  function humanCount(){ return seats.filter(s=>s.kind==='human').length; }
  function humanProfit(){ return seats.filter(s=>s.kind==='human').reduce((a,s)=>a+s.bank,0) - 100*humanCount(); }
  function report(){ onScore(humanProfit()); }
  function buildSeats(){ seats=[]; const ai = aiFill ? (4-nHumans) : 0;
    for(let i=0;i<nHumans;i++) seats.push({kind:'human',hole:[],bank:100,folded:false,res:''});
    for(let i=0;i<ai;i++) seats.push({kind:'ai',hole:[],bank:100,folded:false,res:''}); }
  function rankVal(r){ return r==='A'?14:r==='K'?13:r==='Q'?12:r==='J'?11:parseInt(r); }
  function straightHigh(arr){ const u=[...new Set(arr)].sort((a,b)=>b-a); if(u.includes(14))u.push(1);
    let run=1; for(let i=1;i<u.length;i++){ if(u[i]===u[i-1]-1){ run++; if(run>=5)return u[i]+4; } else run=1; } return 0; }
  function eval7(cards){ const vals=cards.map(k=>rankVal(k.r)).sort((a,b)=>b-a);
    const bySuit={}; cards.forEach(k=>{(bySuit[k.s]=bySuit[k.s]||[]).push(rankVal(k.r));});
    const cnt={}; vals.forEach(v=>cnt[v]=(cnt[v]||0)+1);
    const groups=Object.entries(cnt).map(([v,n])=>[n,+v]).sort((a,b)=>b[0]-a[0]||b[1]-a[1]);
    let flushSuit=null; for(const s in bySuit) if(bySuit[s].length>=5) flushSuit=s;
    const sfHigh=flushSuit?straightHigh(bySuit[flushSuit]):0, stHigh=straightHigh(vals);
    let cat,tie=[];
    if(sfHigh){ cat=8; tie=[sfHigh]; }
    else if(groups[0][0]===4){ cat=7; tie=[groups[0][1], groups.find(g=>g[0]<4)[1]]; }
    else if(groups[0][0]===3 && groups[1] && groups[1][0]>=2){ cat=6; tie=[groups[0][1],groups[1][1]]; }
    else if(flushSuit){ cat=5; tie=bySuit[flushSuit].sort((a,b)=>b-a).slice(0,5); }
    else if(stHigh){ cat=4; tie=[stHigh]; }
    else if(groups[0][0]===3){ cat=3; tie=[groups[0][1], ...vals.filter(v=>v!==groups[0][1]).slice(0,2)]; }
    else if(groups[0][0]===2 && groups[1] && groups[1][0]===2){ const p1=groups[0][1],p2=groups[1][1];
      cat=2; tie=[Math.max(p1,p2),Math.min(p1,p2), vals.filter(v=>v!==p1&&v!==p2)[0]]; }
    else if(groups[0][0]===2){ cat=1; tie=[groups[0][1], ...vals.filter(v=>v!==groups[0][1]).slice(0,3)]; }
    else { cat=0; tie=vals.slice(0,5); }
    let n=cat; for(let i=0;i<5;i++) n=n*15+(tie[i]||0); return n; }
  const HANDNAME=['high card','pair','two pair','trips','straight','flush','full house','quads','straight flush'];
  function aiDecision(s){ let strength;
    if(board.length===0){ const a=rankVal(s.hole[0].r), b=rankVal(s.hole[1].r);
      strength=(a===b?0.55:0)+(a+b)/40+(s.hole[0].s===s.hole[1].s?0.1:0); }
    else { const cat=Math.floor(eval7(s.hole.concat(board))/Math.pow(15,5)); strength=cat/8+0.18; }
    return (strength+Math.random()*0.25)>0.33 ? 'call':'fold'; }
  function alive(){ return seats.filter(s=>!s.folded); }
  function startHand(){ deck=newDeck(); board=[]; pot=0; street=0; msg='';
    for(const s of seats){ if(s.bank<ANTE) s.bank=100; s.folded=false; s.res=''; s.hole=[deck.pop(),deck.pop()];
      s.bank-=ANTE; pot+=ANTE; }
    phase='preflop'; actor=0; report(); stepStreet(); }
  function dealStreet(){ if(street===1){ board.push(deck.pop(),deck.pop(),deck.pop()); }
    else if(street===2||street===3){ board.push(deck.pop()); } }
  function endStreet(){ if(alive().length<=1){ showdown(); return; }
    street++; if(street>3){ showdown(); return; }
    phase=STREETS[street]; dealStreet(); actor=0; stepStreet(); }
  function stepStreet(){ // find next non-folded actor this street
    while(actor<seats.length && seats[actor].folded) actor++;
    if(actor>=seats.length){ endStreet(); return; }
    const s=seats[actor];
    if(s.kind==='ai'){ const d=aiDecision(s);
      if(d==='fold') s.folded=true; else { const c2=Math.min(CALL,s.bank); s.bank-=c2; pot+=c2; }
      report(); actor++; stepStreet(); } }
  function humanCall(){ const s=seats[actor]; if(phase==='config'||phase==='showdown'||phase==='done')return;
    if(!s||s.kind!=='human'||s.folded)return; const c2=Math.min(CALL,s.bank); s.bank-=c2; pot+=c2; report(); actor++; stepStreet(); }
  function humanFold(){ const s=seats[actor]; if(!s||s.kind!=='human'||s.folded)return; s.folded=true; actor++; stepStreet(); }
  function showdown(){ phase='showdown'; const live=alive();
    if(live.length===1){ live[0].bank+=pot; live[0].res='WINS +'+pot; msg=(live[0].kind==='ai'?'AI':'P')+(seats.indexOf(live[0])+1)+' takes it'; }
    else { let best=-1, winners=[];
      for(const s of live){ const v=eval7(s.hole.concat(board)); s._v=v; if(v>best){ best=v; winners=[s]; } else if(v===best) winners.push(s); }
      const share=Math.floor(pot/winners.length);
      for(const s of live){ const cat=Math.floor(s._v/Math.pow(15,5)); s.res=HANDNAME[cat]; }
      for(const s of winners){ s.bank+=share; s.res='WIN '+HANDNAME[Math.floor(s._v/Math.pow(15,5))]; }
      msg=winners.length>1?'split pot':((winners[0].kind==='ai'?'AI':'P')+(seats.indexOf(winners[0])+1)+' wins'); }
    phase='done'; report(); }
  function renderConfig(){ const W=cv.width,H=cv.height,f=H/400;
    c.fillStyle=FG; c.font='bold '+Math.round(18*f)+'px monospace'; c.textAlign='center';
    c.fillText("HOLD'EM", W/2, H*0.14);
    c.fillStyle=DIM; c.font=Math.round(11*f)+'px monospace'; c.fillText('up to 4 seats -- AI fills the rest', W/2, H*0.19);
    c.fillStyle=FG; c.textAlign='left'; c.font=Math.round(12*f)+'px monospace'; c.fillText('PLAYERS', W*0.1, H*0.345);
    const hb=W*0.10, hh=H*0.06, hy=H*0.31;
    zones.h1=btn(c,'1',W*0.36,hy,hb,hh,nHumans===1); zones.h2=btn(c,'2',W*0.48,hy,hb,hh,nHumans===2);
    zones.h3=btn(c,'3',W*0.60,hy,hb,hh,nHumans===3); zones.h4=btn(c,'4',W*0.72,hy,hb,hh,nHumans===4);
    c.fillStyle=FG; c.textAlign='left'; c.fillText('AI FILL', W*0.1, H*0.485);
    zones.ai=btn(c, aiFill?'ON':'OFF', W*0.36,H*0.45,W*0.18,hh, aiFill);
    c.fillStyle=DIM; c.font=Math.round(11*f)+'px monospace'; c.textAlign='center';
    c.fillText(nHumans+' human'+(nHumans>1?'s':'')+(aiFill&&4-nHumans>0?(' + '+(4-nHumans)+' AI'):''), W/2, H*0.60);
    zones.start=btn(c,'DEAL',W*0.36,H*0.70,W*0.28,H*0.08,true); }
  function click(e){ const r=cv.getBoundingClientRect(); const mx=(e.clientX-r.left)*(cv.width/r.width), my=(e.clientY-r.top)*(cv.height/r.height);
    if(phase==='config'){
      if(zones.h1&&hitZone(zones.h1,mx,my))nHumans=1; else if(zones.h2&&hitZone(zones.h2,mx,my))nHumans=2;
      else if(zones.h3&&hitZone(zones.h3,mx,my))nHumans=3; else if(zones.h4&&hitZone(zones.h4,mx,my))nHumans=4;
      else if(zones.ai&&hitZone(zones.ai,mx,my))aiFill=!aiFill;
      else if(zones.start&&hitZone(zones.start,mx,my)){ buildSeats(); startHand(); }
      return; }
    if(phase==='done'){ if(zones.deal&&hitZone(zones.deal,mx,my)) startHand(); return; }
    const s=seats[actor]; if(s&&s.kind==='human'&&!s.folded){
      if(zones.call&&hitZone(zones.call,mx,my))humanCall(); else if(zones.fold&&hitZone(zones.fold,mx,my))humanFold(); } }
  cv.addEventListener('click',click);
  const stop=loop(()=>{ c.fillStyle=BG; c.fillRect(0,0,cv.width,cv.height); zones={};
    if(phase==='config'){ renderConfig(); return; }
    const W=cv.width, H=cv.height, f=H/400, cw=Math.round(40*f), ch=Math.round(56*f), hw=Math.round(30*f), hh=Math.round(42*f);
    const showAll = (phase==='done');
    c.fillStyle=FG; c.font='bold '+Math.round(12*f)+'px monospace'; c.textAlign='left';
    c.fillText('POT $'+pot+'   '+(STREETS[street]||'').toUpperCase(), W*0.025, H*0.04);
    const by0=H*0.06, bgap=(W-2*(W*0.025)-5*cw)/4;
    for(let i=0;i<5;i++){ const bx=W*0.025+i*(cw+bgap);
      if(board[i]) drawCard(c,board[i],bx,by0,cw,ch,false);
      else { c.strokeStyle=DIM; c.lineWidth=1; c.strokeRect(bx,by0,cw,ch); } }
    const n=seats.length, colW=W/n;
    const labelY=H*0.30, holeY=H*0.33, bankY=H*0.80, resY=H*0.835, rectY=H*0.31, rectH=H*0.52;
    for(let i=0;i<n;i++){ const s=seats[i], x=i*colW;
      const isActor = (phase!=='done') && i===actor && !s.folded && s.kind==='human';
      c.fillStyle=(i===actor&&phase!=='done'&&!s.folded)?HOT:DIM; c.font='bold '+Math.round(11*f)+'px monospace'; c.textAlign='center';
      c.fillText((s.kind==='ai'?'AI':'P')+(i+1)+(s.folded?' (fold)':''), x+colW/2, labelY);
      const reveal = (s.kind==='human') || showAll;
      s.hole.forEach((k,j)=> drawCard(c,k,x+colW/2-hw+j*(hw+2),holeY,hw,hh, !reveal));
      c.fillStyle=FG; c.font=Math.round(11*f)+'px monospace'; c.fillText('$'+s.bank, x+colW/2, bankY);
      if(s.res){ c.fillStyle=(''+s.res).indexOf('WIN')===0?HOT:DIM; c.font=Math.round(9*f)+'px monospace'; c.fillText(s.res, x+colW/2, resY); }
      if(isActor){ c.strokeStyle=HOT; c.lineWidth=1.5; c.strokeRect(x+2,rectY,colW-4,rectH); }
    }
    c.textAlign='center';
    const bw=W*0.38, bh=H*0.07, by=H*0.90;
    if(phase==='done'){ if(msg){ c.fillStyle=HOT; c.font='bold '+Math.round(13*f)+'px monospace'; c.fillText(msg, W/2, H*0.86); }
      zones.deal=btn(c,'NEW HAND',W*0.32,by,W*0.36,bh,true); }
    else { const s=seats[actor];
      if(s&&s.kind==='human'&&!s.folded){ zones.call=btn(c,'CALL',W*0.06,by,bw,bh,true); zones.fold=btn(c,'FOLD',W*0.56,by,bw,bh,true); }
      else { c.fillStyle=DIM; c.font=Math.round(11*f)+'px monospace'; c.fillText('AI'+(actor+1)+' acting...', W/2, H*0.96); } }
  });
  return ()=>{ stop(); cv.removeEventListener('click',click); };
};
})();
