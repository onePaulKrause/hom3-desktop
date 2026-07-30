// LLM-Ops Sandbox v2 — LIVE-WIRED to real bot registry + pirate beach theme.
// Polls /api/sandbox/state every 3s for real bot state, XP, and speech bubbles.

const { useState, useEffect, useRef } = React;

// ––––– RANK TIERS –––––
const RANKS = [
  { name: "Wood",      minLvl: 1,  color: "#8B6F47", edge: "#5C4628", glow: "#C79668" },
  { name: "Stone",     minLvl: 3,  color: "#8A8A8A", edge: "#505050", glow: "#B8B8B8" },
  { name: "Iron",      minLvl: 6,  color: "#D8D8D8", edge: "#808080", glow: "#FFFFFF" },
  { name: "Gold",      minLvl: 10, color: "#FCEE52", edge: "#B38A00", glow: "#FFF6A0" },
  { name: "Diamond",   minLvl: 15, color: "#5EEAD4", edge: "#0E7490", glow: "#A5F3FC" },
  { name: "Netherite", minLvl: 22, color: "#3F3A3A", edge: "#1A1616", glow: "#6B5F5F" },
];
const rankOf = (lvl) => {
  for (let i = RANKS.length - 1; i >= 0; i--) if (lvl >= RANKS[i].minLvl) return RANKS[i];
  return RANKS[0];
};

const JOBS = {
  orchestrator: { name: "Orchestrator", hat: "#E8B923", body: "#F5C930", accent: "#A07B0A" },
  architect:    { name: "Architect",    hat: "#3B82F6", body: "#60A5FA", accent: "#1E40AF" },
  codesmith:    { name: "Code Smith",   hat: "#F97316", body: "#FB923C", accent: "#9A3412" },
  debughunter:  { name: "Debug Hunter", hat: "#EF4444", body: "#F87171", accent: "#991B1B" },
  dataminer:    { name: "Data Miner",   hat: "#A855F7", body: "#C084FC", accent: "#6B21A8" },
  docscribe:    { name: "Doc Scribe",   hat: "#10B981", body: "#34D399", accent: "#065F46" },
  sentinel:     { name: "Sentinel",     hat: "#64748B", body: "#94A3B8", accent: "#1E293B" },
};

// Workstations arranged on the beach
const WORKSTATIONS = {
  orchestrator:{x:50,y:18}, architect:{x:22,y:28}, codesmith:{x:78,y:28},
  debughunter:{x:82,y:72},  dataminer:{x:18,y:72},
  docscribe:{x:12,y:50},    sentinel:{x:88,y:50},
};

// Council table (bonfire + driftwood) in the middle
const TABLE = { x:50, y:52, w:24, h:14 };
const SEATS = [
  {x:50,y:40},{x:36,y:46},{x:64,y:46},
  {x:34,y:60},{x:66,y:60},{x:43,y:66},{x:57,y:66},
];

const clamp = (v,a,b) => Math.max(a, Math.min(b, v));
const randWander = (job) => {
  const ws = WORKSTATIONS[job] || { x: 50, y: 50 };
  const ang = Math.random() * Math.PI * 2;
  const r = 3 + Math.random() * 8;
  return { tx: clamp(ws.x + Math.cos(ang)*r, 8, 92), ty: clamp(ws.y + Math.sin(ang)*r, 16, 86) };
};

// ============================================================
// PIXEL SUB-COMPONENTS
// ============================================================
const Block = ({ x, y, w, h, color, edge, z = 0 }) => (
  <div style={{
    position:"absolute", left:x, top:y, width:w, height:h,
    background:color,
    boxShadow:`inset 0 -2px 0 ${edge}, inset -1px 0 0 ${edge}, 0 1px 0 rgba(0,0,0,0.25)`,
    imageRendering:"pixelated", zIndex:z,
  }}/>
);

function BotSprite({ bot, selected }) {
  const j = JOBS[bot.job] || JOBS.codesmith;
  const rk = rankOf(bot.level);
  const walking = Math.hypot(bot.tx - bot.x, bot.ty - bot.y) > 0.4;
  const bob = walking ? Math.sin(bot.step*0.6)*1.2 : Math.sin(bot.step*0.15)*0.5;
  const legOffset = walking ? Math.sin(bot.step*0.6)*2 : 0;
  return (
    <div style={{position:"relative",width:26,height:42,transform:`translateY(${bob}px) scaleX(${bot.facing})`,transition:"transform 0.12s linear"}}>
      <div style={{position:"absolute",left:3,top:40,width:20,height:4,background:"rgba(0,0,0,0.4)",borderRadius:"50%",filter:"blur(1px)"}}/>
      <div style={{position:"absolute",left:8,top:-10,width:10,height:10,background:rk.color,
        boxShadow:`inset 0 -2px 0 ${rk.edge}, inset -1px 0 0 ${rk.edge}, 0 0 6px ${rk.glow}AA`}}/>
      {/* Pirate bandana instead of plain hat */}
      <Block x={4} y={0} w={18} h={3} color={j.accent} edge="#000"/>
      <Block x={2} y={3} w={22} h={5} color={j.hat} edge={j.accent}/>
      <div style={{position:"absolute",left:22,top:2,width:4,height:6,background:j.hat,transform:"rotate(30deg)"}}/>
      <Block x={5} y={8} w={16} h={12} color="#F5DCB3" edge="#A07552"/>
      <div style={{position:"absolute",left:8,top:13,width:3,height:3,background:"#1A1A2E"}}/>
      <div style={{position:"absolute",left:15,top:13,width:3,height:3,background:"#1A1A2E"}}/>
      {/* Eye patch for busy bots */}
      {bot.busy && <div style={{position:"absolute",left:7,top:12,width:5,height:5,background:"#1A1A1A",border:"1px solid #000"}}/>}
      <div style={{position:"absolute",left:10,top:17,width:6,height:1,background:"#5C3317"}}/>
      <Block x={3} y={20} w={20} h={12} color={j.body} edge={j.accent}/>
      <Block x={0} y={21} w={4} h={9} color={j.hat} edge={j.accent}/>
      <Block x={22} y={21} w={4} h={9} color={j.hat} edge={j.accent}/>
      <Block x={5} y={32+legOffset} w={6} h={8} color="#3B2A1E" edge="#1F1309"/>
      <Block x={15} y={32-legOffset} w={6} h={8} color="#3B2A1E" edge="#1F1309"/>
      {selected && (
        <div style={{position:"absolute",left:-4,top:36,width:34,height:10,border:"2px solid #FCEE52",
          borderRadius:"50%",boxShadow:"0 0 8px #FCEE52",animation:"sbx-pulse 1.2s infinite"}}/>
      )}
      {/* Status dot for disabled */}
      {!bot.enabled && (
        <div style={{position:"absolute",left:20,top:-12,width:6,height:6,background:"#EF4444",
          border:"1px solid #000",borderRadius:"50%"}}/>
      )}
    </div>
  );
}

// ============================================================
// PIRATE BEACH BACKGROUND
// ============================================================
function BeachBackground() {
  // Sky + ocean + sand in bands
  return (
    <div style={{position:"absolute",inset:0,imageRendering:"pixelated"}}>
      {/* Sky — soft sunset gradient */}
      <div style={{position:"absolute",left:0,right:0,top:0,height:"28%",
        background:"linear-gradient(180deg, #FFB88C 0%, #FFCAB0 40%, #FFE5D2 80%, #F4E4C1 100%)"}}/>
      {/* Sun */}
      <div style={{position:"absolute",right:"12%",top:"8%",width:38,height:38,borderRadius:"50%",
        background:"radial-gradient(circle,#FFE066 0%,#FFB347 60%,rgba(255,179,71,0) 90%)",
        boxShadow:"0 0 30px #FFD580"}}/>
      {/* Ocean */}
      <div style={{position:"absolute",left:0,right:0,top:"28%",height:"22%",
        background:"linear-gradient(180deg, #0EA5B7 0%, #0891A8 50%, #0E7490 100%)"}}>
        {/* Wave lines */}
        {[0,1,2,3].map(i => (
          <div key={i} style={{position:"absolute",left:`${(i*27)%100}%`,top:`${20+i*18}%`,
            width:"18%",height:2,background:"rgba(255,255,255,0.35)",borderRadius:2}}/>
        ))}
      </div>
      {/* Beach foam line */}
      <div style={{position:"absolute",left:0,right:0,top:"50%",height:"3%",
        background:"linear-gradient(180deg, rgba(255,255,255,0.7), rgba(255,255,255,0))"}}/>
      {/* Sand */}
      <div style={{position:"absolute",left:0,right:0,top:"52%",bottom:0,
        background:"linear-gradient(180deg, #F4D9A1 0%, #E8C482 60%, #D4A762 100%)"}}>
        {/* Sand speckles */}
        {Array.from({length:60}).map((_,i) => {
          const x = (i * 97) % 100;
          const y = (i * 43) % 100;
          return <div key={i} style={{position:"absolute",left:`${x}%`,top:`${y}%`,width:2,height:2,
            background:i%3===0?"#B5864A":"#C99B5C",opacity:0.7}}/>;
        })}
      </div>
      {/* Distant ship on horizon */}
      <div style={{position:"absolute",left:"8%",top:"30%",width:26,height:16}}>
        <div style={{position:"absolute",left:4,bottom:0,width:18,height:5,background:"#3B240E",
          clipPath:"polygon(10% 0, 90% 0, 100% 100%, 0 100%)"}}/>
        <div style={{position:"absolute",left:12,bottom:4,width:2,height:10,background:"#1F1309"}}/>
        <div style={{position:"absolute",left:8,bottom:6,width:10,height:6,background:"#E5E7EB",
          clipPath:"polygon(50% 0, 100% 100%, 0 100%)"}}/>
        <div style={{position:"absolute",left:11,bottom:11,width:4,height:3,background:"#1A1A1A"}}/>
      </div>
    </div>
  );
}

function PalmTree({ x, y, scale = 1 }) {
  const s = scale;
  return (
    <div style={{position:"absolute",left:`${x}%`,top:`${y}%`,transform:`translate(-50%,-100%) scale(${s})`,
      transformOrigin:"bottom center",zIndex:3,pointerEvents:"none"}}>
      {/* Trunk */}
      <div style={{position:"relative",width:8,height:54}}>
        {Array.from({length:7}).map((_,i) => (
          <div key={i} style={{position:"absolute",left:0,top:i*8,width:8,height:7,
            background:i%2?"#7C4A1E":"#6B3E18",boxShadow:"inset -2px 0 0 #3B240E"}}/>
        ))}
      </div>
      {/* Leaves */}
      <div style={{position:"absolute",left:-16,top:-18,width:40,height:26}}>
        {[
          {r:-40,w:20,h:6,bg:"#2F6B2E"},
          {r:-15,w:22,h:7,bg:"#3F8A3E"},
          {r:15, w:22,h:7,bg:"#3F8A3E"},
          {r:40, w:20,h:6,bg:"#2F6B2E"},
          {r:-60,w:16,h:5,bg:"#245224"},
          {r:60, w:16,h:5,bg:"#245224"},
        ].map((l,i) => (
          <div key={i} style={{position:"absolute",left:20,top:14,width:l.w,height:l.h,
            background:l.bg,borderRadius:"50% 10% 50% 10%",
            transformOrigin:"left center",transform:`rotate(${l.r}deg)`,
            boxShadow:"inset 0 -2px 0 rgba(0,0,0,0.2)"}}/>
        ))}
      </div>
      {/* Coconuts */}
      <div style={{position:"absolute",left:0,top:-2,width:5,height:5,background:"#3B240E",borderRadius:"50%"}}/>
      <div style={{position:"absolute",left:6,top:-4,width:5,height:5,background:"#3B240E",borderRadius:"50%"}}/>
    </div>
  );
}

function Clubhouse({ x, y }) {
  return (
    <div style={{position:"absolute",left:`${x-6}%`,top:`${y-12}%`,width:"12%",height:"18%",zIndex:2}}>
      {/* Stilts */}
      <div style={{position:"absolute",left:"15%",bottom:0,width:"8%",height:"30%",background:"#5C3A1E",boxShadow:"inset -1px 0 0 #3B240E"}}/>
      <div style={{position:"absolute",right:"15%",bottom:0,width:"8%",height:"30%",background:"#5C3A1E",boxShadow:"inset -1px 0 0 #3B240E"}}/>
      {/* Deck */}
      <div style={{position:"absolute",left:0,right:0,bottom:"28%",height:"8%",background:"#8B5E2E",
        boxShadow:"inset 0 -2px 0 #5C3A1E"}}/>
      {/* Walls */}
      <div style={{position:"absolute",left:"10%",right:"10%",bottom:"36%",height:"34%",
        background:"repeating-linear-gradient(90deg,#A0733F 0,#A0733F 5px,#8B5E2E 5px,#8B5E2E 6px)",
        boxShadow:"inset -2px -2px 0 #5C3A1E, inset 2px 2px 0 #C49567"}}>
        {/* Window */}
        <div style={{position:"absolute",left:"20%",top:"25%",width:"25%",height:"40%",background:"#FEF3C7",
          border:"1px solid #3B240E",boxShadow:"inset 0 0 0 1px #FBBF24"}}/>
        {/* Door */}
        <div style={{position:"absolute",right:"15%",bottom:0,width:"25%",height:"70%",background:"#3B240E"}}/>
      </div>
      {/* Thatched roof */}
      <div style={{position:"absolute",left:"-5%",right:"-5%",bottom:"70%",height:"20%",
        background:"linear-gradient(180deg,#8B5E2E 0%,#6B3E18 100%)",
        clipPath:"polygon(10% 100%, 50% 0%, 90% 100%)",
        boxShadow:"inset 0 -2px 0 #3B240E"}}/>
      {/* Pirate flag */}
      <div style={{position:"absolute",left:"45%",bottom:"92%",width:2,height:"15%",background:"#3B240E"}}/>
      <div style={{position:"absolute",left:"47%",bottom:"95%",width:"14%",height:"7%",background:"#1A1A1A",
        color:"#FFF",fontSize:6,display:"flex",alignItems:"center",justifyContent:"center",fontWeight:900}}>☠</div>
    </div>
  );
}

function BonfireTable() {
  return (
    <div style={{position:"absolute",left:`${TABLE.x-TABLE.w/2}%`,top:`${TABLE.y-TABLE.h/2}%`,
      width:`${TABLE.w}%`,height:`${TABLE.h}%`,zIndex:5}}>
      <div style={{position:"absolute",inset:"20% -4% -8% -4%",background:"rgba(0,0,0,0.35)",borderRadius:"50%",filter:"blur(6px)"}}/>
      {/* Stone fire ring */}
      <div style={{position:"absolute",inset:"30% 20% 10% 20%",background:"#4B5563",
        borderRadius:"50%",boxShadow:"inset 0 -3px 0 #1F2937, inset 0 2px 0 #6B7280"}}/>
      {/* Driftwood logs */}
      <div style={{position:"absolute",left:"28%",top:"40%",width:"44%",height:"8%",
        background:"repeating-linear-gradient(90deg,#8B5E2E 0,#8B5E2E 4px,#6B3E18 4px,#6B3E18 5px)",
        borderRadius:"50%",transform:"rotate(-10deg)"}}/>
      <div style={{position:"absolute",left:"32%",top:"50%",width:"36%",height:"8%",
        background:"repeating-linear-gradient(90deg,#8B5E2E 0,#8B5E2E 4px,#6B3E18 4px,#6B3E18 5px)",
        borderRadius:"50%",transform:"rotate(15deg)"}}/>
      {/* Flames */}
      <div style={{position:"absolute",left:"40%",top:"20%",width:"20%",height:"40%",
        background:"radial-gradient(ellipse at center bottom, #FCEE52 0%, #F97316 40%, #EF4444 80%, rgba(239,68,68,0) 100%)",
        animation:"sbx-flicker 0.4s infinite alternate",filter:"blur(0.5px)"}}/>
    </div>
  );
}

function Workstation({ x, y, job }) {
  const j = JOBS[job];
  return (
    <div style={{position:"absolute",left:`${x-3.5}%`,top:`${y-4}%`,width:"7%",height:"9%",zIndex:2}}>
      {/* Driftwood desk */}
      <div style={{position:"absolute",inset:"45% 0 0 0",background:"#8B5E2E",
        boxShadow:"inset 0 -3px 0 #5C3A1E, inset 2px 0 0 #A0733F"}}/>
      {/* Monitor */}
      <div style={{position:"absolute",inset:"0 15% 55% 15%",background:"#1F2937",
        boxShadow:`inset 0 0 0 2px #111827, inset 0 0 0 3px ${j.hat}`}}>
        <div style={{position:"absolute",inset:2,background:j.body,opacity:0.4,
          backgroundImage:`repeating-linear-gradient(0deg,${j.accent} 0 1px,transparent 1px 3px)`}}/>
      </div>
    </div>
  );
}

function SpeechBubble({ text }) {
  return (
    <div style={{
      position:"absolute",left:"50%",top:-26,transform:"translateX(-50%)",
      background:"#FFFFFF",color:"#1F2937",border:"2px solid #1F2937",borderRadius:6,
      padding:"3px 7px",fontFamily:"'JetBrains Mono', monospace",fontSize:10,fontWeight:700,
      whiteSpace:"nowrap",zIndex:30,boxShadow:"2px 2px 0 rgba(0,0,0,0.4)",
      animation:"sbx-bob 1.4s ease-in-out infinite",
    }}>
      {text}
      <div style={{position:"absolute",left:"50%",bottom:-6,transform:"translateX(-50%)",
        width:0,height:0,borderLeft:"4px solid transparent",borderRight:"4px solid transparent",
        borderTop:"6px solid #1F2937"}}/>
    </div>
  );
}

// ============================================================
// PLAYER AVATAR -- you, walking the cove (environmental seed; no
// charchain / identity binding yet -- that is LastLight Drop 1)
// ============================================================
function PlayerSprite({ p }) {
  const walking = p.moving;
  const bob = walking ? Math.sin(p.step*0.6)*1.2 : Math.sin(p.step*0.15)*0.5;
  const legOffset = walking ? Math.sin(p.step*0.6)*2 : 0;
  const HAT="#14B8A6", BODY="#2DD4BF", ACC="#0F766E", SKIN="#F5DCB3";
  return (
    <div style={{position:"relative",width:26,height:42,transform:`translateY(${bob}px) scaleX(${p.facing})`,transition:"transform 0.12s linear"}}>
      <div style={{position:"absolute",left:3,top:40,width:20,height:4,background:"rgba(0,0,0,0.4)",borderRadius:"50%",filter:"blur(1px)"}}/>
      {/* bobbing marker so you can always find yourself */}
      <div style={{position:"absolute",left:8,top:-16,width:0,height:0,
        borderLeft:"5px solid transparent",borderRight:"5px solid transparent",borderTop:"7px solid #FCEE52",
        animation:"sbx-bob 1.2s ease-in-out infinite",filter:"drop-shadow(0 0 3px #FCEE52)"}}/>
      <Block x={4} y={0} w={18} h={3} color={ACC} edge="#000"/>
      <Block x={2} y={3} w={22} h={5} color={HAT} edge={ACC}/>
      <Block x={5} y={8} w={16} h={12} color={SKIN} edge="#A07552"/>
      <div style={{position:"absolute",left:8,top:13,width:3,height:3,background:"#1A1A2E"}}/>
      <div style={{position:"absolute",left:15,top:13,width:3,height:3,background:"#1A1A2E"}}/>
      <div style={{position:"absolute",left:10,top:17,width:6,height:1,background:"#5C3317"}}/>
      <Block x={3} y={20} w={20} h={12} color={BODY} edge={ACC}/>
      <Block x={0} y={21} w={4} h={9} color={HAT} edge={ACC}/>
      <Block x={22} y={21} w={4} h={9} color={HAT} edge={ACC}/>
      <Block x={5} y={32+legOffset} w={6} h={8} color="#1F2937" edge="#0B0F14"/>
      <Block x={15} y={32-legOffset} w={6} h={8} color="#1F2937" edge="#0B0F14"/>
    </div>
  );
}

// ============================================================
// MAIN APP
// ============================================================
function LLMOpsSandbox() {
  const [liveBots, setLiveBots] = useState([]);
  const [bots, setBots] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [gathering, setGathering] = useState(false);
  const [meta, setMeta] = useState({ running_count: 0, total_runs: 0 });
  const [loading, setLoading] = useState(true);
  const prevBubbleRef = useRef({});
  // Player avatar (environmental seed): driven by WASD/arrows, walks the cove.
  const playerRef = useRef({ x:50, y:84, facing:1, step:0, moving:false });
  const [player, setPlayer] = useState(playerRef.current);
  const keysRef = useRef({});
  const botsRef = useRef([]);

  // Fetch live state from backend
  const fetchState = async () => {
    try {
      const r = await fetch("/api/sandbox/state");
      const data = await r.json();
      setLiveBots(data.bots || []);
      setMeta({ running_count: data.running_count || 0, total_runs: data.total_runs || 0 });
      setLoading(false);
    } catch (e) { /* network blip; keep last state */ }
  };

  useEffect(() => {
    fetchState();
    const loop = setInterval(fetchState, 3000);
    return () => clearInterval(loop);
  }, []);

  // When live bots update, merge into animated bot state
  useEffect(() => {
    if (!liveBots.length) return;
    setBots(prev => {
      const existing = Object.fromEntries(prev.map(b => [b.id, b]));
      return liveBots.map((lb, i) => {
        const e = existing[lb.id];
        const ws = WORKSTATIONS[lb.job] || { x: 50, y: 50 };
        const now = Date.now();
        const newBubble = lb.bubble && lb.bubble !== prevBubbleRef.current[lb.id];
        if (newBubble) prevBubbleRef.current[lb.id] = lb.bubble;
        return {
          ...lb,
          x: e ? e.x : ws.x + (i - 3) * 2,
          y: e ? e.y : ws.y,
          tx: e ? e.tx : ws.x,
          ty: e ? e.ty : ws.y,
          facing: e ? e.facing : 1,
          step: e ? e.step : 0,
          stats: e ? e.stats : { pwr: 3, mem: 3, spd: 3, acc: 3 },
          bubble: lb.bubble || (e ? e.bubble : null),
          bubbleUntil: newBubble ? now + 4000 : (e ? e.bubbleUntil : 0),
        };
      });
    });
    if (!selectedId && liveBots.length) setSelectedId(liveBots[0].id);
  }, [liveBots, selectedId]);

  // Movement + bubble decay loop
  useEffect(() => {
    const loop = setInterval(() => {
      setBots(prev => prev.map((b, i) => {
        const dx = b.tx - b.x, dy = b.ty - b.y, dist = Math.hypot(dx, dy);
        const speed = 0.45 + (b.busy ? 0.3 : 0.1);
        let nx = b.x, ny = b.y, ntx = b.tx, nty = b.ty, facing = b.facing;
        if (dist < 0.5) {
          if (gathering) { const s = SEATS[i % SEATS.length]; ntx = s.x; nty = s.y; }
          else if (Math.random() < 0.25) { const w = randWander(b.job); ntx = w.tx; nty = w.ty; }
        } else {
          nx = b.x + (dx/dist)*speed; ny = b.y + (dy/dist)*speed;
          if (dx !== 0) facing = dx > 0 ? 1 : -1;
        }
        const now = Date.now();
        const bubble = b.bubbleUntil && now > b.bubbleUntil ? null : b.bubble;
        return { ...b, x:nx, y:ny, tx:ntx, ty:nty, facing, step: b.step + 1, bubble };
      }));
    }, 80);
    return () => clearInterval(loop);
  }, [gathering]);

  // Keep a ref of bot positions for proximity checks (avoids stale closures).
  useEffect(() => { botsRef.current = bots; }, [bots]);

  // Keyboard: WASD / arrow keys drive the avatar. Movement keys are captured
  // (preventDefault) so arrows do not scroll the page while you walk.
  useEffect(() => {
    const MOVE = new Set(["arrowup","arrowdown","arrowleft","arrowright","w","a","s","d"]);
    const dn = e => { const k = e.key.toLowerCase(); if (MOVE.has(k)) { keysRef.current[k] = true; e.preventDefault(); } };
    const up = e => { const k = e.key.toLowerCase(); if (MOVE.has(k)) { keysRef.current[k] = false; e.preventDefault(); } };
    window.addEventListener("keydown", dn);
    window.addEventListener("keyup", up);
    return () => { window.removeEventListener("keydown", dn); window.removeEventListener("keyup", up); };
  }, []);

  // Player movement loop: integrate input, clamp to the cove, and let walking
  // up to a crewmate select them (the "talk to" feel) -- no deselect on leave.
  useEffect(() => {
    const loop = setInterval(() => {
      const p = playerRef.current, k = keysRef.current;
      let dx = (k.arrowright||k.d?1:0) - (k.arrowleft||k.a?1:0);
      let dy = (k.arrowdown||k.s?1:0) - (k.arrowup||k.w?1:0);
      const moving = dx !== 0 || dy !== 0;
      if (moving) { const m = Math.hypot(dx, dy) || 1; dx /= m; dy /= m; }
      const SP = 0.9;
      const nx = clamp(p.x + dx*SP, 6, 94), ny = clamp(p.y + dy*SP, 16, 92);
      const facing = dx !== 0 ? (dx > 0 ? 1 : -1) : p.facing;
      const np = { x:nx, y:ny, facing, step: p.step + (moving?1:0), moving };
      playerRef.current = np;
      setPlayer(np);
      if (moving) {
        let best = null, bd = 6;
        for (const b of botsRef.current) { const d = Math.hypot(b.x - nx, b.y - ny); if (d < bd) { bd = d; best = b; } }
        if (best) setSelectedId(best.id);
      }
    }, 33);
    return () => clearInterval(loop);
  }, []);

  const selected = bots.find(b => b.id === selectedId);

  return (
    <div style={{padding:12, fontFamily:"'JetBrains Mono',monospace", color:"#E5E7EB"}}>
      <style>{`
        @keyframes sbx-bob { 0%,100%{transform:translateX(-50%) translateY(0)} 50%{transform:translateX(-50%) translateY(-2px)} }
        @keyframes sbx-pulse { 0%,100%{opacity:1} 50%{opacity:0.4} }
        @keyframes sbx-flicker { 0%{transform:scaleY(1) scaleX(1);opacity:0.9} 100%{transform:scaleY(1.15) scaleX(0.92);opacity:1} }
        .sbx-btn { font-family:'JetBrains Mono',monospace; font-weight:700; font-size:11px; padding:6px 10px; border:2px solid #000; cursor:pointer; box-shadow:2px 2px 0 #000; transition:all 0.1s; }
        .sbx-btn:hover { transform:translate(-1px,-1px); box-shadow:3px 3px 0 #000; }
        .sbx-btn:active { transform:translate(1px,1px); box-shadow:1px 1px 0 #000; }
      `}</style>

      {/* Header */}
      <div style={{background:"#1E293B",border:"3px solid #000",boxShadow:"4px 4px 0 #000",
        padding:"10px 14px",marginBottom:12,display:"flex",alignItems:"center",
        justifyContent:"space-between",flexWrap:"wrap",gap:8}}>
        <div>
          <div style={{fontSize:18,fontWeight:900,letterSpacing:2,color:"#FCEE52",textShadow:"2px 2px 0 #000"}}>
            ☠ PIRATE COVE OPS
          </div>
          <div style={{fontSize:9,color:"#94A3B8"}}>
            live agent feed · {meta.running_count} active · {meta.total_runs} past runs · polling 3s
          </div>
        </div>
        <div style={{display:"flex",gap:6,flexWrap:"wrap"}}>
          {!gathering ? (
            <button className="sbx-btn" style={{background:"#10B981",color:"#000"}} onClick={() => setGathering(true)}>⚑ RALLY AT BONFIRE</button>
          ) : (
            <button className="sbx-btn" style={{background:"#EF4444",color:"#FFF"}} onClick={() => setGathering(false)}>✗ DISPERSE</button>
          )}
        </div>
      </div>

      {/* Play area */}
      <div style={{position:"relative",width:"100%",aspectRatio:"13/8",
        border:"3px solid #000",boxShadow:"4px 4px 0 #000",overflow:"hidden",marginBottom:12}}>
        <BeachBackground/>
        {/* Palm trees */}
        <PalmTree x={6} y={62} scale={1.1}/>
        <PalmTree x={94} y={60} scale={1.2}/>
        <PalmTree x={92} y={90} scale={0.9}/>
        <PalmTree x={8} y={92} scale={1}/>
        {/* Clubhouse back-right */}
        <Clubhouse x={74} y={46}/>
        {/* Workstations */}
        {Object.entries(WORKSTATIONS).map(([job, pos]) => (<Workstation key={job} x={pos.x} y={pos.y} job={job}/>))}
        {/* Bonfire in the middle */}
        <BonfireTable/>
        {/* Bots */}
        {loading && <div style={{position:"absolute",inset:0,display:"flex",alignItems:"center",justifyContent:"center",color:"#FFF",textShadow:"1px 1px 0 #000"}}>loading live agents...</div>}
        {bots.map(bot => (
          <div key={bot.id} onClick={() => setSelectedId(bot.id)}
            style={{position:"absolute",left:`${bot.x}%`,top:`${bot.y}%`,
              transform:"translate(-50%,-100%)",cursor:"pointer",
              zIndex:Math.round(bot.y)+10, transition:"left 0.08s linear, top 0.08s linear"}}>
            <BotSprite bot={bot} selected={bot.id === selectedId}/>
            {bot.bubble && <SpeechBubble text={bot.bubble}/>}
            <div style={{position:"absolute",left:"50%",top:44,transform:"translateX(-50%)",
              fontSize:8,fontWeight:700,color:"#FFF",
              textShadow:"1px 1px 0 #000,-1px 1px 0 #000,1px -1px 0 #000,-1px -1px 0 #000",
              whiteSpace:"nowrap",pointerEvents:"none"}}>{bot.name}</div>
          </div>
        ))}
        {/* Player avatar -- you, walking the cove */}
        <div style={{position:"absolute",left:`${player.x}%`,top:`${player.y}%`,
          transform:"translate(-50%,-100%)",zIndex:Math.round(player.y)+11,
          transition:"left 0.05s linear, top 0.05s linear",pointerEvents:"none"}}>
          <PlayerSprite p={player}/>
          <div style={{position:"absolute",left:"50%",top:44,transform:"translateX(-50%)",
            fontSize:8,fontWeight:700,color:"#FCEE52",
            textShadow:"1px 1px 0 #000,-1px 1px 0 #000,1px -1px 0 #000,-1px -1px 0 #000",
            whiteSpace:"nowrap",pointerEvents:"none"}}>YOU</div>
        </div>
      </div>

      <div style={{fontSize:9,color:"#94A3B8",textAlign:"center",marginBottom:12}}>
        WASD / arrow keys to walk your avatar &middot; bump into a crewmate to inspect them
      </div>

      {/* Roster */}
      <div style={{background:"#0F172A",border:"3px solid #000",boxShadow:"4px 4px 0 #000",padding:10,marginBottom:12}}>
        <div style={{fontSize:12,fontWeight:900,color:"#FCEE52",marginBottom:8,letterSpacing:1}}>▼ CREW MANIFEST (LIVE)</div>
        <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fill,minmax(150px,1fr))",gap:6}}>
          {bots.map(b => {
            const j = JOBS[b.job] || JOBS.codesmith;
            const rk = rankOf(b.level);
            const isSel = b.id === selectedId;
            return (
              <button key={b.id} onClick={() => setSelectedId(b.id)} style={{
                width:"100%",textAlign:"left",padding:8,
                background: isSel ? "#374151" : "#1F2937",
                border:`2px solid ${isSel ? rk.color : "#000"}`,
                color:"#E5E7EB",cursor:"pointer",fontFamily:"'JetBrains Mono',monospace",
                boxShadow: isSel ? `0 0 8px ${rk.glow}` : "2px 2px 0 #000",
              }}>
                <div style={{display:"flex",alignItems:"center",gap:6,marginBottom:4}}>
                  <div style={{width:12,height:12,background:j.hat,boxShadow:`inset 0 -2px 0 ${j.accent}`}}/>
                  <span style={{fontWeight:700,fontSize:11}}>{b.name}</span>
                  {b.busy && <span style={{marginLeft:"auto",padding:"1px 4px",background:"#10B981",color:"#000",fontSize:8,fontWeight:700}}>● LIVE</span>}
                  {!b.busy && !b.enabled && <span style={{marginLeft:"auto",padding:"1px 4px",background:"#EF4444",color:"#FFF",fontSize:8,fontWeight:700}}>OFF</span>}
                  {!b.busy && b.enabled && <span style={{marginLeft:"auto",padding:"1px 4px",background:rk.color,color:"#000",fontSize:8,fontWeight:700}}>{rk.name.toUpperCase()}</span>}
                </div>
                <div style={{fontSize:9,color:"#9CA3AF"}}>{j.name} · Lv.{b.level} · {b.kind}</div>
              </button>
            );
          })}
        </div>
      </div>

      {/* Detail */}
      {selected && (
        <div style={{background:"#0F172A",border:"3px solid #000",boxShadow:"4px 4px 0 #000",padding:12}}>
          <div style={{display:"flex",alignItems:"center",gap:10}}>
            <div style={{transform:"scale(1.2)"}}><BotSprite bot={selected} selected={false}/></div>
            <div>
              <div style={{fontSize:18,fontWeight:900,color:(JOBS[selected.job]||JOBS.codesmith).hat,textShadow:"2px 2px 0 #000"}}>{selected.name}</div>
              <div style={{fontSize:10,color:"#9CA3AF"}}>{(JOBS[selected.job]||JOBS.codesmith).name} · Lv.{selected.level} · {rankOf(selected.level).name} · {selected.kind}</div>
              <div style={{fontSize:9,color:selected.busy?"#10B981":"#64748B",fontStyle:"italic",marginTop:2}}>
                {selected.busy ? `● ACTIVE · ${selected.bubble || "working"}` : (selected.enabled ? "standing by" : "disabled")}
              </div>
            </div>
            <div style={{marginLeft:"auto",textAlign:"right"}}>
              <div style={{fontSize:9,color:"#9CA3AF"}}>XP TO NEXT LEVEL</div>
              <div style={{fontSize:22,fontWeight:900,color:"#FCEE52"}}>{selected.xp}/50</div>
              <div style={{width:120,height:6,background:"#1F2937",border:"1px solid #000",marginTop:4}}>
                <div style={{height:"100%",width:`${(selected.xp/50)*100}%`,background:"linear-gradient(90deg,#FCEE52,#F59E0B)"}}/>
              </div>
            </div>
          </div>
          <div style={{marginTop:10,fontSize:10,color:"#64748B"}}>
            XP accrues automatically when this bot is dispatched as part of a team run. Completed runs = +25 XP · killed runs = +10 XP.
          </div>
        </div>
      )}

      <div style={{marginTop:12,fontSize:9,color:"#64748B",textAlign:"center"}}>
        live feed polls /api/sandbox/state every 3 seconds · click any bot for details
      </div>
    </div>
  );
}
