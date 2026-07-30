// HOME UI/UX layer (homev1w) — two reusable behaviors, loaded globally, so
// modular reorder + quiet notes work everywhere without rewriting templates.
(function(){
  "use strict";

  // ---------------------------------------------------------------------
  // 1. MODULAR TILES — move sections up/down, order persisted per page.
  //    Opt-in: a container marked data-reorderable gets ⠿ up/down controls
  //    on each direct .tile/.reorder-item child. Order saved to the server
  //    (ui_settings) keyed by page path. The long-promised "move tiles up/
  //    down the page, persisted" — now real and generic.
  // ---------------------------------------------------------------------
  async function loadOrder(pageKey){
    try{
      var r = await fetch('/api/ui/layout?page='+encodeURIComponent(pageKey),{credentials:'same-origin'});
      var d = await r.json();
      return (d && d.order) || [];
    }catch(e){ return []; }
  }
  async function saveOrder(pageKey, order){
    try{
      await fetch('/api/ui/layout',{method:'POST',credentials:'same-origin',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({page:pageKey, order:order})});
    }catch(e){}
  }
  function itemsOf(container){
    // homev2a: ANY direct child section/div with an id is movable —
    // "make everything movable" means everything, not just .tile.
    return Array.prototype.filter.call(container.children, function(c){
      if(!c.id || !c.classList) return false;
      if(c.classList.contains('tile') || c.classList.contains('reorder-item')) return true;
      return c.tagName === 'SECTION';
    });
  }
  function applyOrder(container, order){
    if(!order || !order.length) return;
    var byId = {};
    itemsOf(container).forEach(function(el){ byId[el.id] = el; });
    order.forEach(function(id){ if(byId[id]) container.appendChild(byId[id]); });
  }
  function addControls(container, pageKey){
    itemsOf(container).forEach(function(el){
      if(el.querySelector(':scope > .reorder-ctl')) return;
      var ctl = document.createElement('div');
      ctl.className = 'reorder-ctl';
      ctl.style.cssText = 'position:absolute;top:6px;right:8px;display:flex;gap:2px;z-index:5;opacity:.4;transition:opacity .15s;';
      ctl.innerHTML =
        '<button title="move up" aria-label="move up" style="background:#0a0f0d;color:#9fc7b0;border:1px solid #2e4d3c;border-radius:3px;cursor:pointer;font:11px monospace;padding:0 5px;">▲</button>'+
        '<button title="move down" aria-label="move down" style="background:#0a0f0d;color:#9fc7b0;border:1px solid #2e4d3c;border-radius:3px;cursor:pointer;font:11px monospace;padding:0 5px;">▼</button>';
      if(getComputedStyle(el).position === 'static') el.style.position = 'relative';
      el.addEventListener('mouseenter', function(){ ctl.style.opacity='1'; });
      el.addEventListener('mouseleave', function(){ ctl.style.opacity='.4'; });
      var btns = ctl.querySelectorAll('button');
      btns[0].addEventListener('click', function(e){ e.stopPropagation(); move(container,pageKey,el,-1); });
      btns[1].addEventListener('click', function(e){ e.stopPropagation(); move(container,pageKey,el,1); });
      el.appendChild(ctl);
    });
  }
  function move(container, pageKey, el, dir){
    var items = itemsOf(container);
    var i = items.indexOf(el);
    var j = i + dir;
    if(j < 0 || j >= items.length) return;
    if(dir < 0) container.insertBefore(el, items[j]);
    else container.insertBefore(items[j], el);
    saveOrder(pageKey, itemsOf(container).map(function(x){ return x.id; }));
  }
  async function initReorder(){
    var container = document.querySelector('[data-reorderable]');
    if(!container) return;
    var pageKey = location.pathname || '/';
    var order = await loadOrder(pageKey);
    applyOrder(container, order);
    addControls(container, pageKey);
    // homev2g: a saved order needs a way back — ↺ chip in the dock.
    if(order && order.length){
      var dock = document.getElementById('home-dock');
      if(dock && !document.getElementById('layout-reset-chip')){
        var chip = document.createElement('button');
        chip.id = 'layout-reset-chip';
        chip.textContent = '↺ layout';
        chip.title = 'reset this page\'s tile order to default';
        chip.style.cssText = 'background:#0a0f0d;color:#9fc7b0;border:1px solid #2e4d3c;border-radius:22px;padding:8px 12px;cursor:pointer;font:11px monospace;box-shadow:0 3px 14px rgba(0,0,0,.45);';
        chip.addEventListener('click', async function(){
          await saveOrder(pageKey, []);
          location.reload();
        });
        dock.appendChild(chip);
      }
    }
  }

  // ---------------------------------------------------------------------
  // 2. QUIET NOTES — collapse helper/warning copy into (i)/(!) affordances.
  //    Markup: <span class="note" data-level="info|warn">long text…</span>
  //    becomes a small clickable (i) or (!) that expands on tap/hover.
  //    Ceremonies and critical/blocking copy are deliberately NOT touched
  //    (they don't carry .note) — those stay fully visible by design.
  // ---------------------------------------------------------------------
  function quietNotes(){
    document.querySelectorAll('.note:not([data-quieted])').forEach(function(n){
      n.setAttribute('data-quieted','1');
      var level = n.getAttribute('data-level') || 'info';
      var glyph = level === 'warn' ? '!' : 'i';
      var color = level === 'warn' ? '#d4c879' : '#9fc7b0';
      var text = n.innerHTML;
      var wrap = document.createElement('span');
      wrap.style.cssText = 'position:relative;display:inline-block;';
      var dot = document.createElement('button');
      dot.textContent = glyph;
      dot.setAttribute('aria-label', level === 'warn' ? 'warning, expand' : 'info, expand');
      dot.style.cssText = 'width:15px;height:15px;line-height:13px;border-radius:50%;border:1px solid '+color+';'+
        'background:transparent;color:'+color+';font:bold 10px monospace;cursor:pointer;padding:0;vertical-align:middle;';
      var pop = document.createElement('span');
      pop.innerHTML = text;
      pop.style.cssText = 'display:none;position:absolute;left:18px;top:-2px;z-index:20;min-width:200px;max-width:340px;'+
        'background:#0a0f0d;border:1px solid '+color+';border-radius:6px;padding:6px 9px;font:11px monospace;'+
        'color:#9fc7b0;box-shadow:0 4px 16px rgba(0,0,0,.5);white-space:normal;';
      var open = false;
      function toggle(show){ pop.style.display = show ? 'block' : 'none'; open = show; }
      dot.addEventListener('click', function(e){ e.stopPropagation(); toggle(!open); });
      dot.addEventListener('mouseenter', function(){ toggle(true); });
      wrap.addEventListener('mouseleave', function(){ toggle(false); });
      wrap.appendChild(dot); wrap.appendChild(pop);
      n.replaceWith(wrap);
    });
  }

  function init(){ initReorder(); quietNotes(); }
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
  // re-quiet after dynamic renders
  window.HomeUIUX = { quietNotes: quietNotes, initReorder: initReorder };
})();

// ---------------------------------------------------------------------
// 3. FIRST MATE corner panel (homev1z) — single canonical implementation.
//    Lives HERE (a real .js file, node-lintable) after two regex-surgery
//    incidents broke inline copies. Every Lite button + the dock calls this.
// ---------------------------------------------------------------------
window.toggleLitePanel = function(){
  var p = document.getElementById('lite-split-panel');
  if (p){ p.remove(); return; }
  p = document.createElement('div');
  p.id = 'lite-split-panel';
  p.style.cssText = 'position:fixed;right:24px;bottom:64px;width:340px;height:420px;z-index:900;'
    + 'background:#0a0f0d;border:1px solid #2e4d3c;border-radius:8px;box-shadow:0 8px 28px rgba(0,0,0,.55);'
    + 'display:flex;flex-direction:column;resize:both;overflow:hidden;min-width:240px;min-height:280px;';
  p.innerHTML = '<div id="lite-drag" style="display:flex;justify-content:space-between;align-items:center;cursor:move;'
    + 'padding:5px 10px;border-bottom:1px solid #2e4d3c;font-size:11px;letter-spacing:.08em;user-select:none;color:#9fc7b0;">'
    + '<span>FIRST MATE</span>'
    + '<select id="lite-voice-sel" title="voice" style="background:#0a0f0d;color:#9fc7b0;border:1px solid #2e4d3c;font-size:10px;max-width:110px;"></select>'
    + '<span><button id="lite-big-btn" class="lb-btn" style="padding:1px 8px;cursor:pointer;font-size:10px;">big</button> '
    + '<button id="lite-close-btn" class="lb-btn" style="padding:1px 8px;cursor:pointer;font-size:10px;">close</button></span></div>'
    + '<iframe src="/avatar?embed=1" style="flex:1;border:0;width:100%;background:#000;"></iframe>';
  document.body.appendChild(p);
  // homev2b: remember where the operator put the face (position + size)
  try{
    var saved = JSON.parse(localStorage.getItem('litePanelBox') || 'null');
    if (saved){
      p.style.right = 'auto'; p.style.bottom = 'auto';
      p.style.left = saved.l + 'px'; p.style.top = saved.t + 'px';
      p.style.width = saved.w + 'px'; p.style.height = saved.h + 'px';
    }
  }catch(e){}
  function saveBox(){
    var r = p.getBoundingClientRect();
    localStorage.setItem('litePanelBox', JSON.stringify({l:Math.max(0,r.left), t:Math.max(0,r.top), w:r.width, h:r.height}));
  }
  new ResizeObserver(saveBox).observe(p);
  document.getElementById('lite-close-btn').addEventListener('click', function(){ window.toggleLitePanel(); });
  // homev2s: voice select — downloaded voices, like models (Settings has the full card)
  (async function(){
    try{
      var r = await fetch('/api/voice/options', {credentials:'same-origin'});
      var d = await r.json();
      var sel = document.getElementById('lite-voice-sel');
      if (!sel) return;
      sel.innerHTML = d.installed.map(function(v){
        return '<option value="'+v+'"'+(v===d.selected?' selected':'')+'>'+v.replace(/^en_(US|GB)-/,'').replace(/-(low|medium|high)$/,'')+'</option>';
      }).join('') || '<option>no voices yet</option>';
      sel.addEventListener('change', function(){
        fetch('/api/voice/select', {method:'POST', credentials:'same-origin',
          headers:{'Content-Type':'application/json'},
          body: JSON.stringify({voice: sel.value})});
      });
    }catch(e){}
  })();
  // homev2s: auto-minimize after idle, expand on hover — the face waits politely
  (function(){
    var FULL = p.style.height || '420px';
    var timer = null;
    function minimize(){
      FULL = p.style.height || FULL;
      p.style.transition = 'height .35s ease';
      p.style.height = '34px';
      p.dataset.min = '1';
    }
    function expand(){
      if (p.dataset.min === '1'){ p.style.height = FULL; p.dataset.min = ''; }
      restart();
    }
    function restart(){
      if (timer) clearTimeout(timer);
      timer = setTimeout(minimize, 12000);
    }
    p.addEventListener('mouseenter', expand);
    p.addEventListener('mousemove', restart);
    p.addEventListener('mouseleave', restart);
    restart();
  })();
  document.getElementById('lite-big-btn').addEventListener('click', function(){
    p.style.width = '50vw'; p.style.height = '100vh'; p.style.right = '0'; p.style.bottom = '0';
    p.style.left = 'auto'; p.style.top = 'auto';
  });
  var drag = document.getElementById('lite-drag'), sx, sy, ox, oy, moving = false;
  drag.addEventListener('mousedown', function(e){
    if (e.target.tagName === 'BUTTON') return;
    moving = true; sx = e.clientX; sy = e.clientY;
    var r = p.getBoundingClientRect(); ox = r.left; oy = r.top;
    p.style.right = 'auto'; p.style.bottom = 'auto'; p.style.left = ox + 'px'; p.style.top = oy + 'px';
    e.preventDefault();
  });
  window.addEventListener('mousemove', function(e){
    if (!moving) return;
    p.style.left = (ox + e.clientX - sx) + 'px'; p.style.top = (oy + e.clientY - sy) + 'px';
  });
  window.addEventListener('mouseup', function(){ if(moving){ moving = false; saveBox(); } });
};


// ---------------------------------------------------------------------
// 4. htmx full-page guard (homev2a). Root cause of "FIRST MATE + COMMAND
//    TRIAGE appearing twice at the bottom": a polled partial (e.g. the
//    activity feed) receiving a FULL PAGE (gate/redirect/error renders the
//    whole dashboard) and htmx swapping it INSIDE the tile — duplicating
//    the page within the page. Never approved, never again: any partial
//    response that looks like a full document is refused.
// ---------------------------------------------------------------------
document.addEventListener('htmx:beforeSwap', function(e){
  try{
    var x = (e.detail && e.detail.serverResponse) || '';
    if (x.indexOf('<html') !== -1 || x.indexOf('tab-nav') !== -1 || x.indexOf('id="firstmate-card"') !== -1){
      e.detail.shouldSwap = false;
    }
  }catch(err){}
});


// license chip (homev2h): quiet status, never nagging (EULA §12.1).
(async function(){
  try{
    var r = await fetch('/api/license/status',{credentials:'same-origin'});
    var d = await r.json();
    var el = document.getElementById('license-chip');
    if(!el) return;
    el.style.display = 'flex';
    el.textContent = d.footer || (d.licensed ? 'Licensed' : 'Unlicensed');
    el.title = d.licensed ? ('license ' + (d.license_id||'') + ' · ' + (d.edition||'')) : 'no valid license file (data/license.json) — software fully functional; updates require a license';
  }catch(e){}
})();
