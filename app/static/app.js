// HOM3 Console v4 -- with voice I/O

// ============================================================
// VOICE STATE
// ============================================================
const VOICE = {
    ttsEnabled: localStorage.getItem('tts_enabled') === '1',
    ttsRate: parseFloat(localStorage.getItem('tts_rate') || '1.0'),
    recognition: null,
    listening: false,
    // home1y: browser SpeechRecognition is DISABLED for sovereignty.
    // The Web Speech API egresses microphone audio to a vendor cloud
    // (Chrome -> Google servers; WebKit -> Apple). That crosses the
    // localhost hard line even though the code was engine-independent.
    // Voice dictation in the rooms is intentionally unavailable until it
    // can be routed to the parlor's ON-DEVICE whisper (native, sovereign,
    // no egress). Do NOT re-enable window.SpeechRecognition here.
    supported: false,
    ttsSupported: !!window.speechSynthesis,
};

function speak(text, priority) {
    if (!VOICE.ttsEnabled || !VOICE.ttsSupported) return;
    // Cancel lower-priority speech if something critical comes in
    if (priority === 'critical') {
        window.speechSynthesis.cancel();
    }
    const utt = new SpeechSynthesisUtterance(text);
    utt.rate = VOICE.ttsRate;
    utt.pitch = 0.9;
    // Try to pick a decent voice
    const voices = window.speechSynthesis.getVoices();
    const preferred = voices.find(v => v.name.includes('David') || v.name.includes('Zira')
                                     || v.name.includes('Google') || v.name.includes('Samantha'));
    if (preferred) utt.voice = preferred;
    window.speechSynthesis.speak(utt);
}

function initTTS() {
    const toggle = document.getElementById('tts-toggle');
    if (toggle) toggle.checked = VOICE.ttsEnabled;
    // Chrome needs a user gesture before getVoices works; load them early
    if (VOICE.ttsSupported) window.speechSynthesis.getVoices();
}

function toggleTTS(on) {
    VOICE.ttsEnabled = on;
    localStorage.setItem('tts_enabled', on ? '1' : '0');
    if (on) speak('Voice output enabled.', 'normal');
}

// ============================================================
// DICTATION (Speech-to-Text)
// ============================================================
function initDictation() {
    // home1y: intentionally does NOT instantiate window.SpeechRecognition.
    // That API egresses mic audio to a vendor cloud (localhost-line
    // violation). Room voice dictation stays disabled until it routes to
    // the parlor's on-device whisper. The seam: when the parlor exposes a
    // local on-device transcribe path, wire toggleMic() to capture audio
    // locally and POST it to that LOCAL endpoint -- never to a browser
    // speech API. Until then, supported=false and the mic button is inert.
    return;
}

function toggleMic() {
    // home1y: disabled for sovereignty. The browser speech API would ship
    // microphone audio to Google/Apple. Surface this honestly rather than
    // silently doing nothing or (worse) egressing.
    if (typeof showToast === 'function') {
        showToast('Voice dictation is disabled in-browser for sovereignty '
            + '(the browser speech API sends audio to a vendor cloud). '
            + 'On-device voice runs in the parlor.');
    } else {
        console.warn('[sovereignty] in-browser dictation disabled; '
            + 'browser SpeechRecognition egresses audio to a vendor cloud. '
            + 'Use the parlor for on-device voice.');
    }
    setMicState(false);
}

function setMicState(on) {
    VOICE.listening = on;
    const btn = document.getElementById('mic-btn');
    if (btn) {
        btn.classList.toggle('listening', on);
        btn.textContent = on ? '...' : '\u{1F399}';
        btn.title = on ? 'listening...' : 'dictate';
    }
}

// ============================================================
// CHAT
// ============================================================
async function sendChat(ev) {
    ev.preventDefault();
    const input = document.getElementById('chat-input');
    const botSel = document.getElementById('chat-bot');
    const botId = botSel.value;
    const botLabel = botSel.options[botSel.selectedIndex].text;
    const text = input.value.trim();
    if (!text) return;

    appendMsg('user', 'YOU \u2192 ' + botLabel, text, '');
    input.value = '';
    input.disabled = true;

    const fd = new FormData();
    fd.append('message', text);
    fd.append('bot_id', botId);

    try {
        const resp = await fetch('/api/chat', { method: 'POST', body: fd });
        const data = await resp.json();
        if (data.ok) {
            const meta = `${data.model} \xb7 ${data.tokens}t \xb7 ${data.latency_ms}ms \xb7 $${data.cost_usd.toFixed(4)}`;
            appendMsg('assistant', data.bot, data.text, meta);
            // Speak the response if TTS is on
            speak(data.bot + ' says: ' + data.text.substring(0, 500), 'normal');
        } else {
            appendMsg('assistant', 'ERROR', data.error || 'unknown error', '');
        }
    } catch (err) {
        appendMsg('assistant', 'ERROR', String(err), '');
    } finally {
        input.disabled = false;
        input.focus();
    }
}

function appendMsg(cls, who, body, meta) {
    const log = document.getElementById('chat-log');
    if (!log) return;
    const el = document.createElement('div');
    el.className = 'msg';
    el.innerHTML = `
        <div class="who ${cls}">\u25b8 ${esc(who)}</div>
        <div class="body">${esc(body)}</div>
        ${meta ? `<div class="meta">${esc(meta)}</div>` : ''}
    `;
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
}

function esc(s) {
    return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

// v19: shared formatters - used by research.html, messages.html, arena_account.html
function formatNumber(n) {
    if (n === null || n === undefined || isNaN(n)) return '--';
    if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(2) + 'K';
    if (n >= 1)   return n.toFixed(2);
    return n.toFixed(6);
}
function formatMoney(n) {
    if (n === null || n === undefined || isNaN(n)) return '--';
    const sign = n < 0 ? '-' : '';
    const abs = Math.abs(n);
    if (abs >= 1e12) return sign + '$' + (abs / 1e12).toFixed(2) + 'T';
    if (abs >= 1e9)  return sign + '$' + (abs / 1e9).toFixed(2) + 'B';
    if (abs >= 1e6)  return sign + '$' + (abs / 1e6).toFixed(2) + 'M';
    if (abs >= 1e3)  return sign + '$' + (abs / 1e3).toFixed(2) + 'K';
    return sign + '$' + abs.toFixed(2);
}

// ============================================================
// RUNS
// ============================================================
async function startRun(ev) {
    ev.preventDefault();
    const form = ev.target;
    const fd = new FormData(form);
    try {
        const resp = await fetch('/api/runs', { method: 'POST', body: fd });
        if (!resp.ok) {
            const err = await resp.json();
            alert('could not dispatch run: ' + (err.detail || resp.status));
            return;
        }
        form.reset();
        speak('Run dispatched.', 'normal');
    } catch (err) {
        alert('network error: ' + err);
    }
}

async function killRun(id) {
    if (!confirm('kill run ' + id + '?')) return;
    try { await fetch('/api/runs/' + id + '/kill', { method: 'POST' }); } catch (err) { alert(err); }
}

// ============================================================
// PROJECTS, NOTES, ACTIONS
// ============================================================
async function createProject(ev) {
    ev.preventDefault();
    const form = ev.target;
    const fd = new FormData(form);
    try {
        const resp = await fetch('/api/projects', { method: 'POST', body: fd });
        if (!resp.ok) { alert('could not create project'); return; }
        form.reset();
        location.reload();
    } catch (err) { alert(err); }
}

async function addNote(ev, projectId) {
    ev.preventDefault();
    const form = ev.target;
    const fd = new FormData(form);
    try {
        const resp = await fetch('/api/projects/' + projectId + '/notes', { method: 'POST', body: fd });
        if (!resp.ok) { alert('failed to add note'); return; }
        form.reset();
        location.reload();
    } catch (err) { alert(err); }
}

async function deleteNote(noteId) {
    if (!confirm('delete this note?')) return;
    try {
        await fetch('/api/notes/' + noteId + '/delete', { method: 'POST' });
        location.reload();
    } catch (err) { alert(err); }
}

async function addAction(ev, projectId) {
    ev.preventDefault();
    const form = ev.target;
    const fd = new FormData(form);
    try {
        const resp = await fetch('/api/projects/' + projectId + '/actions', { method: 'POST', body: fd });
        if (!resp.ok) { alert('failed to add action'); return; }
        form.reset();
        location.reload();
    } catch (err) { alert(err); }
}

async function toggleAction(itemId) {
    try {
        await fetch('/api/actions/' + itemId + '/toggle', { method: 'POST' });
        location.reload();
    } catch (err) { alert(err); }
}

async function deleteAction(itemId) {
    if (!confirm('delete this action?')) return;
    try {
        await fetch('/api/actions/' + itemId + '/delete', { method: 'POST' });
        location.reload();
    } catch (err) { alert(err); }
}

// ============================================================
// RUN DETAIL MODAL
// ============================================================
async function openRunModal(runId) {
    const modal = document.getElementById('run-modal');
    const content = document.getElementById('modal-content');
    const title = document.getElementById('modal-title');
    if (!modal || !content || !title) return;

    title.textContent = 'RUN ' + runId;
    modal.classList.remove('hidden');
    modal.dataset.runId = runId;

    // Build the stable shell ONCE -- meta strips, intervention bar, transcript
    // container -- so subsequent refreshes only update the inner regions.
    // The intervention panel is OUTSIDE the auto-refresh zone, so it survives.
    content.innerHTML = `
        <div id="modal-meta-region"></div>
        <div id="modal-intervention-region"></div>
        <div id="modal-goal-region"></div>
        <div id="modal-final-region"></div>
        <div style="font-size:10px; color:var(--ink-dim); letter-spacing:1px; margin:14px 0 8px;">TRANSCRIPT</div>
        <div id="modal-transcript-region" class="transcript">
            <div class="empty">loading...</div>
        </div>
    `;

    await refreshRunModal(runId, /*firstLoad=*/true);

    // Auto-refresh while the run is active
    if (RUN_MODAL_TIMER) clearInterval(RUN_MODAL_TIMER);
    RUN_MODAL_TIMER = setInterval(async () => {
        const stillOpen = !document.getElementById('run-modal').classList.contains('hidden');
        if (!stillOpen) { clearInterval(RUN_MODAL_TIMER); RUN_MODAL_TIMER = null; return; }
        await refreshRunModal(runId, /*firstLoad=*/false);
    }, 3000);
}

let RUN_MODAL_TIMER = null;

async function refreshRunModal(runId, firstLoad) {
    const content = document.getElementById('modal-content');
    const title = document.getElementById('modal-title');
    if (!content || !title) return;

    try {
        const resp = await fetch('/api/runs/' + runId);
        if (!resp.ok) {
            const tr = document.getElementById('modal-transcript-region');
            if (tr) tr.innerHTML = '<div class="empty">run not found</div>';
            return;
        }
        const r = await resp.json();
        title.textContent = r.name + ' :: ' + r.status.toUpperCase();

        // ---- meta strips (always update) ----
        const meta = document.getElementById('modal-meta-region');
        if (meta) {
            meta.innerHTML = `
                <div class="modal-meta">
                    <div>STATUS<b>${esc(r.status)}</b></div>
                    <div>TURNS<b>${r.turn}</b></div>
                    <div>TOKENS<b>${r.tokens_used}</b></div>
                    <div>COST<b>$${r.cost_usd.toFixed(4)}</b></div>
                </div>
                <div class="modal-meta">
                    <div>PROJECT<b>${esc(r.project_id)}</b></div>
                    <div>TEAM<b>${esc(r.team_id)}</b></div>
                    <div>ELAPSED<b>${r.elapsed_seconds}s</b></div>
                    <div>LAST SPEAKER<b>${esc(r.last_speaker || '-')}</b></div>
                </div>
            `;
        }

        // ---- intervention bar (only re-render IF panel is closed; otherwise leave alone) ----
        const intRegion = document.getElementById('modal-intervention-region');
        if (intRegion) {
            const isLive = r.status === 'running';
            const existingPanel = document.getElementById('intv-panel-' + runId);
            const panelOpen = existingPanel && !existingPanel.classList.contains('hidden');

            if (firstLoad || (!panelOpen && intRegion.dataset.lastStatus !== r.status)) {
                intRegion.dataset.lastStatus = r.status;
                if (isLive) {
                    intRegion.innerHTML = `
                        <div class="intervention-bar">
                            <div class="intervention-label">▸ OPERATOR CONTROLS</div>
                            <div class="intervention-buttons">
                                <button class="intv-btn inject" onclick="openInjectPanel('${esc(runId)}')">✦ INJECT</button>
                                <button class="intv-btn force" onclick="openForceResponsePanel('${esc(runId)}')">✎ FORCE RESPONSE</button>
                                <button class="intv-btn force-done" onclick="forceDone('${esc(runId)}')">✓ FORCE DONE</button>
                                <button class="intv-btn kill" onclick="killRun('${esc(runId)}')">✕ KILL</button>
                            </div>
                            <div id="intv-panel-${esc(runId)}" class="intv-panel hidden"></div>
                        </div>
                    `;
                } else {
                    intRegion.innerHTML = '';
                }
            }
            // If panel is open, do NOT re-render -- preserve user's typing.
        }

        // ---- goal (rarely changes; render once) ----
        const goalRegion = document.getElementById('modal-goal-region');
        if (goalRegion && firstLoad) {
            goalRegion.innerHTML = `
                <div style="font-size:10px; color:var(--ink-dim); letter-spacing:1px; margin-bottom:8px;">GOAL</div>
                <div class="turn-text" style="margin-bottom:16px;">${esc(r.goal)}</div>
            `;
        }

        // ---- final answer (only when set) ----
        const finalRegion = document.getElementById('modal-final-region');
        if (finalRegion) {
            if (r.final_answer) {
                if (finalRegion.dataset.lastFinal !== r.final_answer) {
                    finalRegion.dataset.lastFinal = r.final_answer;
                    finalRegion.innerHTML = `
                        <div class="final-answer">
                            <div class="final-answer-label">\u25b6 FINAL ANSWER</div>
                            <div class="final-answer-text">${esc(r.final_answer)}</div>
                        </div>
                    `;
                    if (VOICE.ttsEnabled) {
                        speak('Final answer for run ' + r.name + ': ' + r.final_answer.substring(0, 800), 'normal');
                    }
                }
            } else {
                finalRegion.innerHTML = '';
            }
        }

        // ---- transcript (always update) ----
        const tr = document.getElementById('modal-transcript-region');
        if (tr) {
            const transcriptHtml = (r.transcript || []).map(t => {
                const cls = t.operator ? 'OPERATOR' : (t.forced ? 'FORCED ' + esc(t.speaker) : esc(t.speaker));
                return `
                    <div class="turn-block ${cls}">
                        <div class="turn-speaker">${esc(t.speaker)}${t.operator ? ' · INJECTED' : ''}${t.forced ? ' · FORCED' : ''}</div>
                        <div class="turn-text">${esc(t.text)}</div>
                    </div>
                `;
            }).join('');
            tr.innerHTML = transcriptHtml || '<div class="empty">no turns yet</div>';
        }
    } catch (err) {
        const tr = document.getElementById('modal-transcript-region');
        if (tr) tr.innerHTML = '<div class="empty">error: ' + esc(String(err)) + '</div>';
    }
}

// v9: intervention panels
function openInjectPanel(runId) {
    const panel = document.getElementById('intv-panel-' + runId);
    if (!panel) return;
    panel.classList.remove('hidden');
    const draftKey = 'inject_draft_' + runId;
    const draft = localStorage.getItem(draftKey) || '';
    panel.innerHTML = `
        <div class="intv-panel-head">▸ INJECT MESSAGE -- visible to all bots from this point on. Press Ctrl+Enter to send fast.</div>
        <textarea id="intv-inject-text-${esc(runId)}" rows="3"
                  oninput="localStorage.setItem('${draftKey}', this.value)"
                  onkeydown="if(event.ctrlKey && event.key==='Enter'){event.preventDefault(); submitInject('${esc(runId)}');}"
                  placeholder="e.g. 'Stop debating X and focus on Y. Skip the abstract framing and produce concrete steps.'">${esc(draft)}</textarea>
        <div class="intv-panel-actions">
            <button class="intv-btn" onclick="closeInterventionPanel('${esc(runId)}')">CANCEL</button>
            <button class="intv-btn inject" onclick="submitInject('${esc(runId)}')">✦ SEND (Ctrl+Enter)</button>
        </div>
    `;
    const ta = document.getElementById('intv-inject-text-' + runId);
    ta.focus();
    // Move cursor to end if there was a draft
    ta.setSelectionRange(ta.value.length, ta.value.length);
}

async function submitInject(runId) {
    const ta = document.getElementById('intv-inject-text-' + runId);
    if (!ta) return;
    const msg = ta.value.trim();
    if (!msg) return;
    const fd = new FormData();
    fd.append('message', msg);
    try {
        const r = await fetch('/api/runs/' + runId + '/inject', { method: 'POST', body: fd });
        if (!r.ok) { alert('inject failed: ' + r.status); return; }
        // Clear the saved draft on successful send
        localStorage.removeItem('inject_draft_' + runId);
        closeInterventionPanel(runId);
        await refreshRunModal(runId, /*firstLoad=*/false);
    } catch (err) {
        alert('error: ' + err);
    }
}

async function openForceResponsePanel(runId) {
    const panel = document.getElementById('intv-panel-' + runId);
    if (!panel) return;
    panel.classList.remove('hidden');
    panel.innerHTML = '<div class="empty" style="padding:8px;">loading bot list...</div>';
    try {
        const r = await fetch('/api/runs/' + runId + '/roster');
        const data = await r.json();
        const bots = data.bots || [];
        const opts = bots.map(b => `<option value="${esc(b.id)}">${esc(b.name)}</option>`).join('');
        panel.innerHTML = `
            <div class="intv-panel-head">✎ FORCE RESPONSE -- substitute your text for one bot's next turn (no model call)</div>
            <select id="intv-force-bot-${esc(runId)}">${opts}</select>
            <textarea id="intv-force-text-${esc(runId)}" rows="4"
                      placeholder="Type the response you want this bot to 'say' on its next turn..."></textarea>
            <div class="intv-panel-actions">
                <button class="intv-btn" onclick="closeInterventionPanel('${esc(runId)}')">CANCEL</button>
                <button class="intv-btn force" onclick="submitForceResponse('${esc(runId)}')">✎ FORCE</button>
            </div>
        `;
        document.getElementById('intv-force-text-' + runId).focus();
    } catch (err) {
        panel.innerHTML = '<div class="empty">error loading roster: ' + esc(String(err)) + '</div>';
    }
}

async function submitForceResponse(runId) {
    const botSel = document.getElementById('intv-force-bot-' + runId);
    const ta = document.getElementById('intv-force-text-' + runId);
    if (!botSel || !ta) return;
    const botId = botSel.value;
    const text = ta.value.trim();
    if (!botId || !text) return;
    const fd = new FormData();
    fd.append('bot_id', botId);
    fd.append('text', text);
    try {
        const r = await fetch('/api/runs/' + runId + '/force_response', { method: 'POST', body: fd });
        if (!r.ok) { alert('force_response failed: ' + r.status); return; }
        closeInterventionPanel(runId);
        await refreshRunModal(runId, true);
    } catch (err) {
        alert('error: ' + err);
    }
}

async function forceDone(runId) {
    if (!confirm('Force this run to DONE? The moderator will skip its next call and synthesize a final from the transcript so far.')) return;
    try {
        const r = await fetch('/api/runs/' + runId + '/force_done', { method: 'POST' });
        if (!r.ok) { alert('force_done failed: ' + r.status); return; }
        await refreshRunModal(runId, true);
    } catch (err) {
        alert('error: ' + err);
    }
}

async function killRun(runId) {
    if (!confirm('Kill this run? It will stop on the next budget check.')) return;
    try {
        await fetch('/api/runs/' + runId + '/kill', { method: 'POST' });
        await refreshRunModal(runId, true);
    } catch (err) { alert('error: ' + err); }
}

function closeInterventionPanel(runId) {
    const panel = document.getElementById('intv-panel-' + runId);
    if (panel) { panel.classList.add('hidden'); panel.innerHTML = ''; }
}

function closeRunModal(ev) {
    if (ev && ev.target.id !== 'run-modal' && ev.type === 'click') return;
    const modal = document.getElementById('run-modal');
    if (modal) modal.classList.add('hidden');
    // Stop speaking when closing modal
    if (VOICE.ttsSupported) window.speechSynthesis.cancel();
}

document.addEventListener('keydown', e => { if (e.key === 'Escape') closeRunModal(); });

// ============================================================
// SCANNER ALERTS + AUDIO
// ============================================================
const SCANNER_STATE = {
    lastSeverity: 'normal',
    lastCritCount: 0,
    lastWarnCount: 0,
    dismissed: false,
    audioEnabled: localStorage.getItem('arby_audio') === '1',
    audioCtx: null,
};

function initAudioToggle() {
    const el = document.getElementById('audio-toggle-input');
    if (el) el.checked = SCANNER_STATE.audioEnabled;
}

function toggleAudioAlerts(on) {
    SCANNER_STATE.audioEnabled = on;
    localStorage.setItem('arby_audio', on ? '1' : '0');
    if (on) {
        try {
            SCANNER_STATE.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
            playAlertChime();
        } catch (e) { console.warn('audio init failed', e); }
    }
}

function playAlertChime() {
    if (!SCANNER_STATE.audioEnabled) return;
    try {
        if (!SCANNER_STATE.audioCtx) {
            SCANNER_STATE.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        }
        const ctx = SCANNER_STATE.audioCtx;
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.type = 'sine';
        osc.frequency.setValueAtTime(880, ctx.currentTime);
        osc.frequency.setValueAtTime(1320, ctx.currentTime + 0.15);
        gain.gain.setValueAtTime(0.15, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
        osc.start(ctx.currentTime);
        osc.stop(ctx.currentTime + 0.35);
    } catch (e) { console.warn('chime failed', e); }
}

function showAlertBanner(text) {
    const banner = document.getElementById('alert-banner');
    const textEl = document.getElementById('alert-text');
    if (!banner || !textEl) return;
    textEl.textContent = text;
    banner.classList.remove('hidden');
}

function dismissAlert() {
    const banner = document.getElementById('alert-banner');
    if (banner) banner.classList.add('hidden');
    SCANNER_STATE.dismissed = true;
    if (VOICE.ttsSupported) window.speechSynthesis.cancel();
    setTimeout(() => { SCANNER_STATE.dismissed = false; }, 5 * 60 * 1000);
}

function updateTabBadge(severity, count) {
    const badge = document.getElementById('arby-badge');
    if (!badge) return;
    if (severity === 'critical') {
        badge.textContent = count + '!';
        badge.className = 'tab-badge';
    } else if (severity === 'warn') {
        badge.textContent = count;
        badge.className = 'tab-badge warn';
    } else {
        badge.className = 'tab-badge hidden';
    }
}

function processScannerData() {
    const data = document.getElementById('scanner-data');
    if (!data) return;

    const severity = data.dataset.severity || 'normal';
    const critCount = parseInt(data.dataset.critical || '0', 10);
    const warnCount = parseInt(data.dataset.warn || '0', 10);

    const total = critCount + warnCount;
    updateTabBadge(severity, severity === 'critical' ? critCount : total);

    if (severity === 'critical' && !SCANNER_STATE.dismissed) {
        const isNew = critCount > SCANNER_STATE.lastCritCount
                    || SCANNER_STATE.lastSeverity !== 'critical';
        if (isNew) {
            const msg = `Critical: ${critCount} executable ${critCount > 1 ? 'opportunities' : 'opportunity'} detected`;
            showAlertBanner(msg);
            playAlertChime();
            speak(msg, 'critical');
            // v8: auto-draft a social post about this opportunity
            autoDraftAlertPost(critCount);
        }
    }

    SCANNER_STATE.lastSeverity = severity;
    SCANNER_STATE.lastCritCount = critCount;
    SCANNER_STATE.lastWarnCount = warnCount;
}

// v8: Auto-compose a social draft when scanner fires critical.
// The draft is put on the clipboard and a small toast appears with
// a "Copy" button in case the user missed the clipboard write.
async function autoDraftAlertPost(critCount) {
    if (localStorage.getItem('auto_draft_disabled') === '1') return;
    try {
        const fd = new FormData();
        fd.append('topic', `A high-confidence DeFi arbitrage opportunity just appeared on the scanner (${critCount} executable spread${critCount > 1 ? 's' : ''}, net of fees). Frame it as market commentary -- educational, NOT financial advice. Mention that spreads of this size close fast.`);
        fd.append('platform', 'twitter');
        fd.append('tone', 'bold');
        fd.append('variants', '1');
        fd.append('context', 'You run an LLM-powered DeFi monitoring console. Do not promote specific tokens or positions. Treat this as a market observation post.');
        fd.append('cta', '');
        const r = await fetch('/api/media/compose', { method: 'POST', body: fd });
        const data = await r.json();
        if (!data.ok || !data.drafts || !data.drafts.length) return;
        const draft = data.drafts[0].text;
        try { await navigator.clipboard.writeText(draft); } catch (e) { /* clipboard may be blocked */ }
        showDraftToast(draft);
    } catch (err) { /* silent */ }
}

function showDraftToast(draft) {
    const existing = document.getElementById('draft-toast');
    if (existing) existing.remove();
    const toast = document.createElement('div');
    toast.id = 'draft-toast';
    toast.className = 'draft-toast';
    toast.innerHTML =
        '<div class="draft-toast-head">' +
            '<span>✦ AUTO-DRAFTED SOCIAL POST · COPIED TO CLIPBOARD</span>' +
            '<button onclick="document.getElementById(\'draft-toast\').remove()">✕</button>' +
        '</div>' +
        '<div class="draft-toast-body"></div>' +
        '<div class="draft-toast-actions">' +
            '<button onclick="copyDraftToast()">📋 COPY AGAIN</button>' +
            '<button onclick="disableAutoDraft()">✗ TURN OFF AUTO-DRAFT</button>' +
        '</div>';
    toast.querySelector('.draft-toast-body').textContent = draft;
    document.body.appendChild(toast);
    setTimeout(() => {
        const t = document.getElementById('draft-toast');
        if (t) t.remove();
    }, 30000);
}

function copyDraftToast() {
    const body = document.querySelector('#draft-toast .draft-toast-body');
    if (body) navigator.clipboard.writeText(body.textContent);
}

function disableAutoDraft() {
    localStorage.setItem('auto_draft_disabled', '1');
    const t = document.getElementById('draft-toast');
    if (t) t.remove();
    alert('auto-draft disabled. Re-enable: localStorage.removeItem("auto_draft_disabled") in console.');
}

document.body.addEventListener('htmx:afterSwap', processScannerData);

// ============================================================
// INIT
// ============================================================
document.addEventListener('DOMContentLoaded', () => {
    initAudioToggle();
    initTTS();
    initDictation();
    processScannerData();
});

// ============================================================
// v6: Revenue entry
// ============================================================
function openRevenueModal(ev) {
    if (ev) ev.preventDefault();
    const modal = document.getElementById('revenue-modal');
    const title = document.getElementById('revenue-modal-title');
    const pidInput = document.getElementById('revenue-project-id');
    if (!modal) return;
    pidInput.value = '';
    title.textContent = '▸ ADD REVENUE (UNATTRIBUTED)';
    modal.classList.remove('hidden');
    document.getElementById('revenue-amount').focus();
}

function openProjectRevenueModal(ev, projectId) {
    if (ev) ev.preventDefault();
    const modal = document.getElementById('revenue-modal');
    const title = document.getElementById('revenue-modal-title');
    const pidInput = document.getElementById('revenue-project-id');
    if (!modal) return;
    pidInput.value = projectId;
    title.textContent = '▸ ADD REVENUE FOR THIS PROJECT';
    modal.classList.remove('hidden');
    document.getElementById('revenue-amount').focus();
}

function closeRevenueModal(ev) {
    if (ev && ev.target.id !== 'revenue-modal' && ev.type === 'click') return;
    const modal = document.getElementById('revenue-modal');
    if (modal) modal.classList.add('hidden');
    const form = modal ? modal.querySelector('form') : null;
    if (form) form.reset();
}

async function submitRevenue(ev) {
    ev.preventDefault();
    const form = ev.target;
    const fd = new FormData(form);
    try {
        const resp = await fetch('/api/revenue', { method: 'POST', body: fd });
        if (!resp.ok) {
            alert('could not save revenue');
            return;
        }
        closeRevenueModal();
        location.reload();
    } catch (err) {
        alert('network error: ' + err);
    }
}

async function deleteRevenue(ev, entryId) {
    if (ev) ev.preventDefault();
    if (!confirm('delete this revenue entry?')) return;
    try {
        await fetch('/api/revenue/' + entryId + '/delete', { method: 'POST' });
        location.reload();
    } catch (err) {
        alert('error: ' + err);
    }
}

// ============================================================
// v7: Validation panel
// ============================================================
let VALIDATION_POLL = null;

async function runValidation() {
    const btn = document.getElementById('validation-run-btn');
    const status = document.getElementById('validation-status');
    const output = document.getElementById('validation-output');
    if (!btn) return;

    btn.disabled = true;
    status.textContent = 'starting...';
    output.textContent = 'launching validation script...';

    try {
        const resp = await fetch('/api/validate/run', { method: 'POST' });
        const data = await resp.json();
        if (!data.ok) {
            status.textContent = 'error';
            output.textContent = 'could not start: ' + (data.error || 'unknown');
            btn.disabled = false;
            return;
        }
        status.textContent = 'running...';
        status.className = 'validation-status running';
        pollValidation();
    } catch (err) {
        status.textContent = 'error';
        output.textContent = 'network error: ' + err;
        btn.disabled = false;
    }
}

function pollValidation() {
    if (VALIDATION_POLL) clearInterval(VALIDATION_POLL);
    VALIDATION_POLL = setInterval(async () => {
        try {
            const r = await fetch('/api/validate/status');
            const s = await r.json();
            const status = document.getElementById('validation-status');
            const output = document.getElementById('validation-output');
            const btn = document.getElementById('validation-run-btn');

            if (s.running) {
                status.textContent = 'running...';
                status.className = 'validation-status running';
                if (s.stdout) output.textContent = s.stdout;
            } else if (s.finished_at) {
                clearInterval(VALIDATION_POLL);
                VALIDATION_POLL = null;
                const passed = s.exit_code === 0;
                const failed = s.exit_code === 2;
                status.textContent = passed ? 'PASS' : (failed ? 'FAIL' : `exit ${s.exit_code}`);
                status.className = 'validation-status ' + (passed ? 'pass' : 'fail');
                output.textContent = (s.stdout || '') + (s.stderr ? '\n\n--- STDERR ---\n' + s.stderr : '');
                btn.disabled = false;
            }
        } catch (err) { /* keep polling */ }
    }, 1500);
}

// Fetch current validation state on page load so we can resume display
document.addEventListener('DOMContentLoaded', async () => {
    try {
        const r = await fetch('/api/validate/status');
        const s = await r.json();
        const output = document.getElementById('validation-output');
        const status = document.getElementById('validation-status');
        if (!output || !status) return;
        if (s.running) {
            status.textContent = 'running...';
            status.className = 'validation-status running';
            document.getElementById('validation-run-btn').disabled = true;
            pollValidation();
        } else if (s.finished_at) {
            const passed = s.exit_code === 0;
            const failed = s.exit_code === 2;
            status.textContent = passed ? 'PASS' : (failed ? 'FAIL' : `exit ${s.exit_code}`);
            status.className = 'validation-status ' + (passed ? 'pass' : 'fail');
            output.textContent = (s.stdout || '') + (s.stderr ? '\n\n--- STDERR ---\n' + s.stderr : '');
        }
    } catch (err) { /* ignore */ }
});

// ============================================================
// v7b: Launch overlay (Sinatra), DNA screensaver, vault
// ============================================================

// ---- Launch overlay ----
// Fires on:
//   (a) first page load after the server started (detected via /api/boot_id), OR
//   (b) wake from the DNA screensaver (screensaverLaunched flag)
// NEVER on tab navigation. sessionStorage persists across same-window nav;
// we also compare the server's boot_id so restarting the app re-triggers it.
// Boot lines are now built dynamically from /api/system_info so we never
// have stale hardcoded model names. The runtime config is the source of truth.
async function buildBootLines() {
    try {
        const r = await fetch('/api/system_info');
        const info = await r.json();
        return [
            `[ok] local model :: ${info.local_model || 'unknown'}`,
            `[ok] cloud model :: ${info.cloud_model || 'unknown'}`,
            `[ok] bot roster  :: ${info.bot_count || 0} agents online`,
            `[ok] installed   :: ${info.installed_count || 0} models on this machine`,
            `[ok] scanner     :: funding / depegs / lsts`,
            `[ok] vault       :: secured`,
            `[ok] console     :: ready`,
        ];
    } catch (e) {
        return [
            '[ok] local model :: detecting...',
            '[ok] cloud model :: detecting...',
            '[ok] bot roster  :: online',
            '[ok] scanner     :: funding / depegs / lsts',
            '[ok] vault       :: secured',
            '[ok] console     :: ready',
        ];
    }
}
// homev2a: benediction removed per operator.

async function showLaunchOverlay(force) {
    if (!force && localStorage.getItem('launch_skip') === '1') return;
    // homev2f: ONE lock, not two. When an office PIN is set, the server-side
    // room unlock page IS the front door (fail-closed, no F5 around it) —
    // the launch overlay stands down entirely so there's never a second,
    // cosmetic lock to walk past.
    if (!force) {
        try {
            const pr = await fetch('/api/room/office/status', { credentials: 'same-origin' });
            if (pr.ok) { const pd = await pr.json(); if (pd.pin_set) return; }
        } catch (e) {}
    }

    if (!force) {
        try {
            const r = await fetch('/api/boot_id');
            const { boot_id } = await r.json();
            const seen = sessionStorage.getItem('launch_boot_id');
            if (seen === String(boot_id)) return;
            sessionStorage.setItem('launch_boot_id', String(boot_id));
        } catch (e) {
            if (sessionStorage.getItem('launch_shown') === '1') return;
            sessionStorage.setItem('launch_shown', '1');
        }
    }

    const overlay = document.getElementById('launch-overlay');
    if (!overlay) return;
    overlay.classList.remove('hidden');
    overlay.style.opacity = '1';
    runBootSequence();
}

async function runBootSequence() {
    const bootEl = document.getElementById('launch-boot');
    const enterBtn = document.getElementById('launch-enter-btn');
    if (!bootEl) return;

    bootEl.textContent = '';
    if (enterBtn) enterBtn.style.display = 'none';

    const lines = await buildBootLines();
    for (const line of lines) {
        await typeLine(bootEl, line + '\n', 18);
        await sleep(120);
    }
    await sleep(300);
    // homev2c: the overlay IS the office lock. If a room PIN is set, the
    // door asks for it right here — the page that always shows at boot.
    try {
        const pr = await fetch('/api/room/office/status', { credentials: 'same-origin' });
        if (pr.ok) {
            const pd = await pr.json();
            window._officePinSet = !!(pd.pin_set || pd.gated || pd.set);
        }
    } catch (e) { window._officePinSet = false; }
    // homev2f: overlay PIN row retired — the room unlock page is the one door.
    if (enterBtn) enterBtn.style.display = 'inline-block';
}

function typeLine(el, text, delayMs) {
    return new Promise(resolve => {
        let i = 0;
        const tick = () => {
            if (i >= text.length) { resolve(); return; }
            el.textContent += text.charAt(i);
            i++;
            setTimeout(tick, delayMs);
        };
        tick();
    });
}

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

async function enterConsole() {
    // homev2c: when an office PIN exists, ENTER verifies it here first.
    if (false && window._officePinSet) { // homev2f: room page is the door
        const pinEl = document.getElementById('launch-pin');
        const msg = document.getElementById('launch-pin-msg');
        const pin = pinEl ? pinEl.value : '';
        if (!pin) { if (msg) msg.textContent = 'PIN required'; return; }
        try {
            const r = await fetch('/api/room/office/unlock', { method: 'POST', credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pin: pin }) });
            if (!r.ok) {
                const d = await r.json().catch(() => ({}));
                if (msg) msg.textContent = d.detail || 'wrong PIN';
                if (pinEl) pinEl.value = '';
                return;
            }
        } catch (e) { if (msg) msg.textContent = 'error: ' + e.message; return; }
    }
    const skip = document.getElementById('launch-skip-toggle');
    if (skip && skip.checked) localStorage.setItem('launch_skip', '1');
    // home3bf: entering the console walks you into the PARLOR. If we're already
    // somewhere specific (a deep link opened the splash), stay put and just
    // reveal it; otherwise travel to the room.
    const overlay = document.getElementById('launch-overlay');
    const here = window.location.pathname;
    const landInParlor = (here === '/' || here === '');
    if (overlay) {
        overlay.style.transition = 'opacity 0.6s';
        overlay.style.opacity = '0';
        setTimeout(() => {
            overlay.classList.add('hidden'); overlay.style.opacity = '1';
            if (landInParlor) window.location.href = '/parlor';
        }, 600);
    } else if (landInParlor) {
        window.location.href = '/parlor';
    }
}

// ---- lock screen (idle) ----
// home3c: idle timeout is operator-configurable (Settings -> Screen Lock).
// 0 = off (never auto-lock). Loaded from /api/settings/lock_timing.
let IDLE_MS = 5 * 60 * 1000;   // default 5min until the setting loads
let idleTimer = null;
let dnaAnimFrame = null;
let dnaStart = 0;

(async function loadLockTimingSetting() {
    try {
        const r = await fetch('/api/settings/lock_timing', { credentials: 'same-origin' });
        const d = await r.json();
        IDLE_MS = (d.lock_timing_seconds || 0) * 1000;
        resetIdleTimer();
    } catch (e) { /* keep default */ }
})();

function resetIdleTimer() {
    if (idleTimer) clearTimeout(idleTimer);
    if (IDLE_MS <= 0) return;   // off -> never auto-lock
    idleTimer = setTimeout(showScreensaver, IDLE_MS);
}

function showScreensaver() {
    const ss = document.getElementById('screensaver');
    if (!ss || !ss.classList.contains('hidden')) return;
    ss.classList.remove('hidden');
    startDNA();
    updateClock();
}

function wakeScreensaver() {
    const ss = document.getElementById('screensaver');
    const wasShowing = ss && !ss.classList.contains('hidden');
    if (ss) ss.classList.add('hidden');
    stopDNA();
    resetIdleTimer();
    // If we were actually waking from sleep (not just a noop call),
    // re-fire the launch overlay regardless of session state.
    if (wasShowing) {
        showLaunchOverlay(true);
    }
}

function updateClock() {
    const el = document.getElementById('screensaver-clock');
    if (!el) return;
    const d = new Date();
    el.textContent = d.toTimeString().substring(0, 5);
}

// ---- Celestial lock-screen sky (home2a, Build 1) ----
// Replaces the DNA strand. Positions are computed SERVER-SIDE (Skyfield +
// bundled DE440s, offline, sovereign) and fetched from /api/celestial/sky;
// the browser only DRAWS them (canvas-2D). Latitude never reaches the
// browser -- only altitude/azimuth positions. Display only; witnesses
// nothing. The unlock box stays centered on top; agents' load screen is
// post-unlock.
let _skyData = null;
let _skyFetchedAt = 0;
let _skyStarSeed = null;

async function _fetchSky() {
    // Recompute once per minute (matches the server cache cadence).
    if (_skyData && (Date.now() - _skyFetchedAt) < 60000) return _skyData;
    try {
        const r = await fetch('/api/celestial/sky', { credentials: 'same-origin' });
        _skyData = await r.json();
        _skyFetchedAt = Date.now();
    } catch (e) {
        _skyData = { available: false };
    }
    return _skyData;
}

function _projectAltAz(alt, az, w, h) {
    // Horizon-dome projection: az around, alt from horizon (edge) to
    // zenith (center). Bodies below horizon (alt<0) map outside the dome
    // and are skipped by the caller.
    const cx = w / 2, cy = h * 0.92;          // horizon near the bottom
    const radius = Math.min(w, h) * 0.8;
    const r = radius * (1 - Math.max(0, alt) / 90);
    const a = (az - 180) * Math.PI / 180;     // south at center
    return { x: cx + r * Math.sin(a), y: cy - r * Math.cos(a) * 0.55 };
}

function startCelestial() {
    const canvas = document.getElementById('dna-canvas');  // reuse element id
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = window.innerWidth * dpr;
    canvas.height = window.innerHeight * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);

    // Deterministic background star field (seeded so it doesn't jitter).
    if (!_skyStarSeed) {
        _skyStarSeed = [];
        let s = 1337;
        const rnd = () => { s = (s * 1103515245 + 12345) & 0x7fffffff; return s / 0x7fffffff; };
        for (let i = 0; i < 220; i++) {
            _skyStarSeed.push({ x: rnd(), y: rnd(), mag: rnd(), tw: rnd() * Math.PI * 2 });
        }
    }

    function frame() {
        const w = window.innerWidth, h = window.innerHeight;
        const t = Date.now() / 1000;
        const sky = _skyData;
        const night = !(sky && sky.available && sky.is_daytime);

        // Sky gradient: deep night vs. dusk depending on sun
        const g = ctx.createLinearGradient(0, 0, 0, h);
        if (night) {
            g.addColorStop(0, '#05060f');
            g.addColorStop(1, '#0a0e1a');
        } else {
            g.addColorStop(0, '#1a2740');
            g.addColorStop(1, '#2a3a55');
        }
        ctx.fillStyle = g;
        ctx.fillRect(0, 0, w, h);

        // Background star field (twinkling), dimmer in daytime
        const starAlpha = night ? 1 : 0.15;
        for (const st of _skyStarSeed) {
            const tw = 0.55 + 0.45 * Math.sin(t * 1.5 + st.tw);
            const size = 0.6 + st.mag * 1.6;
            ctx.fillStyle = `rgba(200,220,255,${(0.25 + st.mag * 0.6) * tw * starAlpha})`;
            ctx.beginPath();
            ctx.arc(st.x * w, st.y * h * 0.82, size, 0, Math.PI * 2);
            ctx.fill();
        }

        if (sky && sky.available) {
            // Sun (if up)
            if (sky.sun && sky.sun.up) {
                const p = _projectAltAz(sky.sun.alt, sky.sun.az, w, h);
                const sg = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, 40);
                sg.addColorStop(0, 'rgba(255,240,200,0.95)');
                sg.addColorStop(1, 'rgba(255,200,120,0)');
                ctx.fillStyle = sg;
                ctx.beginPath(); ctx.arc(p.x, p.y, 40, 0, Math.PI * 2); ctx.fill();
            }
            // Moon (if up) with phase terminator
            if (sky.moon && sky.moon.up) {
                const p = _projectAltAz(sky.moon.alt, sky.moon.az, w, h);
                _drawMoon(ctx, p.x, p.y, 22, sky.moon.illuminated_fraction, sky.moon.waxing);
            }
            // Planets (if visible)
            for (const pl of (sky.planets || [])) {
                if (!pl.visible) continue;
                const p = _projectAltAz(pl.alt, pl.az, w, h);
                ctx.fillStyle = 'rgba(255,230,180,0.95)';
                ctx.beginPath(); ctx.arc(p.x, p.y, 2.6, 0, Math.PI * 2); ctx.fill();
                ctx.fillStyle = 'rgba(255,230,180,0.5)';
                ctx.font = '10px monospace';
                ctx.fillText(pl.name, p.x + 6, p.y + 3);
            }
        }

        // Horizon line
        ctx.strokeStyle = 'rgba(120,150,190,0.25)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, h * 0.92); ctx.lineTo(w, h * 0.92); ctx.stroke();

        if (Math.floor(t) % 10 === 0) updateClock();
        dnaAnimFrame = requestAnimationFrame(frame);
    }
    _fetchSky().then(() => frame());
    // refresh positions each minute
    if (window._skyRefresh) clearInterval(window._skyRefresh);
    window._skyRefresh = setInterval(_fetchSky, 60000);
}

function _drawMoon(ctx, cx, cy, r, illum, waxing) {
    // Base disc (dark)
    ctx.fillStyle = 'rgba(40,46,66,0.95)';
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fill();
    // Illuminated portion via terminator ellipse
    const lit = Math.max(0, Math.min(1, illum == null ? 0.5 : illum));
    ctx.save();
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.clip();
    ctx.fillStyle = 'rgba(235,240,255,0.95)';
    // terminator x-offset: 0 = full, r = new
    const term = (1 - 2 * lit) * r;
    ctx.beginPath();
    if (waxing) {
        ctx.ellipse(cx, cy, Math.abs(term), r, 0, 0, Math.PI * 2);
        ctx.rect(cx, cy - r, r, 2 * r);
    } else {
        ctx.ellipse(cx, cy, Math.abs(term), r, 0, 0, Math.PI * 2);
        ctx.rect(cx - r, cy - r, r, 2 * r);
    }
    ctx.fill('evenodd');
    ctx.restore();
    // Soft glow
    const mg = ctx.createRadialGradient(cx, cy, r * 0.8, cx, cy, r * 1.8);
    mg.addColorStop(0, 'rgba(220,230,255,0.18)');
    mg.addColorStop(1, 'rgba(220,230,255,0)');
    ctx.fillStyle = mg;
    ctx.beginPath(); ctx.arc(cx, cy, r * 1.8, 0, Math.PI * 2); ctx.fill();
}

function stopCelestial() {
    if (dnaAnimFrame) cancelAnimationFrame(dnaAnimFrame);
    dnaAnimFrame = null;
    if (window._skyRefresh) { clearInterval(window._skyRefresh); window._skyRefresh = null; }
}

// Aliases: keep the screensaver lifecycle call sites unchanged.
function startDNA() { startCelestial(); }
function stopDNA() { stopCelestial(); }

// Hook up idle events
['mousemove', 'mousedown', 'keydown', 'scroll', 'touchstart'].forEach(e => {
    document.addEventListener(e, () => {
        const ss = document.getElementById('screensaver');
        if (ss && !ss.classList.contains('hidden')) wakeScreensaver();
        else resetIdleTimer();
    }, { passive: true });
});

window.addEventListener('resize', () => {
    const ss = document.getElementById('screensaver');
    if (ss && !ss.classList.contains('hidden')) {
        stopCelestial();
        startCelestial();
    }
});

// ---- Vault ----
function openVaultModal() {
    const modal = document.getElementById('vault-modal');
    const input = document.getElementById('vault-input');
    if (!modal) return;
    const current = document.getElementById('vault-value').textContent.replace(/[^0-9.-]/g, '');
    if (current && !isNaN(parseFloat(current))) input.value = parseFloat(current);
    modal.classList.remove('hidden');
    input.focus();
}

function closeVaultModal(ev) {
    if (ev && ev.target.id !== 'vault-modal' && ev.type === 'click') return;
    const modal = document.getElementById('vault-modal');
    if (modal) modal.classList.add('hidden');
}

async function submitVault(ev) {
    ev.preventDefault();
    const val = parseFloat(document.getElementById('vault-input').value);
    if (isNaN(val)) return;
    const fd = new FormData();
    fd.append('value', val);
    try {
        await fetch('/api/vault', { method: 'POST', body: fd });
        document.getElementById('vault-value').textContent = '$' + Math.round(val).toLocaleString();
        closeVaultModal();
    } catch (err) {
        alert('error: ' + err);
    }
}

// ---- Init (additive; don't clobber existing DOMContentLoaded handlers) ----
document.addEventListener('DOMContentLoaded', () => {
    showLaunchOverlay();
    resetIdleTimer();
});

// ============================================================
// v10: Backup & restore
// ============================================================

async function refreshBackupStatus() {
    const el = document.getElementById('backup-status');
    if (!el) return;
    try {
        const r = await fetch('/api/backup/status');
        const s = await r.json();
        const latest = s.latest_manual || s.latest_auto;
        const latestLabel = latest
            ? `latest: ${latest.tier}/${esc(latest.filename)} · ${latest.modified.replace('T', ' ').replace('+00:00', 'Z')}`
            : 'no backups yet';
        // v15: per-file size breakdown
        const fileBreakdown = s.db_files
            ? Object.entries(s.db_files).map(([k, v]) => `${esc(k)}=${v}KB`).join(' · ')
            : '';
        el.innerHTML = `
            <div class="backup-stat"><span class="lbl">TOTAL DB</span><b>${s.db_size_kb} KB</b></div>
            <div class="backup-stat"><span class="lbl">AUTO</span><b>${s.auto_count}</b></div>
            <div class="backup-stat"><span class="lbl">MANUAL</span><b>${s.manual_count}</b></div>
            <div class="backup-stat wide"><span class="lbl">${latestLabel}</span></div>
            ${fileBreakdown ? `<div class="backup-stat wide" style="font-size:9px;color:var(--ink-faint)"><span class="lbl">${esc(fileBreakdown)}</span></div>` : ''}
        `;
        // populate mirror path field if not already typed
        const mp = document.getElementById('mirror-path');
        if (mp && !mp.value && s.mirror_path) mp.value = s.mirror_path;
    } catch (err) {
        el.textContent = 'error loading backup status';
    }
}

async function saveMirrorPath() {
    const inp = document.getElementById('mirror-path');
    if (!inp || !inp.value.trim()) { alert('enter a path first'); return; }
    const fd = new FormData();
    fd.append('path', inp.value.trim());
    try {
        const r = await fetch('/api/backup/mirror_path', { method: 'POST', body: fd });
        const data = await r.json();
        if (data.ok) {
            const orig = inp.style.borderColor;
            inp.style.borderColor = '#6BE680';
            setTimeout(() => { inp.style.borderColor = orig; }, 800);
        } else {
            alert('save failed');
        }
    } catch (err) { alert('error: ' + err); }
}

async function mirrorNow(event) {
    const inp = document.getElementById('mirror-path');
    const path = inp ? inp.value.trim() : '';
    if (!path) {
        alert('enter your external drive path (e.g. D:\\hom3-backups), click SAVE PATH, then MIRROR TO EXTERNAL');
        return;
    }
    if (!confirm(`Mirror all manual snapshots to ${path}?\n\nMake sure the drive is plugged in. Existing snapshot folders will be skipped (idempotent).`)) return;
    const btn = event && event.target ? event.target : null;
    const orig = btn ? btn.textContent : '';
    if (btn) { btn.textContent = '...mirroring...'; btn.disabled = true; }
    const fd = new FormData();
    fd.append('path', path);
    try {
        const r = await fetch('/api/backup/mirror', { method: 'POST', body: fd });
        const data = await r.json();
        if (data.ok) {
            alert(`Mirror complete:\n\nCopied: ${data.copied} new snapshot folders\nSkipped (already there): ${data.skipped}\nTotal bytes: ${data.bytes}\n\nDestination: ${data.destination}`);
        } else {
            alert('Mirror failed: ' + (data.error || 'unknown') + '\n\nIs the drive plugged in?');
        }
    } catch (err) { alert('error: ' + err); }
    finally {
        if (btn) { btn.textContent = orig; btn.disabled = false; }
    }
}

async function backupNow(event) {
    const labelEl = document.getElementById('backup-label');
    const label = labelEl ? labelEl.value.trim() : '';
    const btn = event && event.target ? event.target : null;
    const fd = new FormData();
    fd.append('label', label);
    try {
        const r = await fetch('/api/backup/now', { method: 'POST', body: fd });
        const data = await r.json();
        if (data.ok) {
            if (labelEl) labelEl.value = '';
            await refreshBackupStatus();
            const list = document.getElementById('backup-list');
            if (list && !list.classList.contains('hidden')) await loadBackupList();
            // brief visual confirmation
            if (btn) {
                const orig = btn.textContent;
                btn.textContent = '✓ SAVED';
                setTimeout(() => { btn.textContent = orig; }, 1500);
            }
        } else {
            alert('backup failed: ' + (data.error || 'unknown'));
        }
    } catch (err) { alert('error: ' + err); }
}

async function toggleBackupList() {
    const list = document.getElementById('backup-list');
    if (!list) return;
    if (list.classList.contains('hidden')) {
        list.classList.remove('hidden');
        await loadBackupList();
    } else {
        list.classList.add('hidden');
    }
}

async function loadBackupList() {
    const list = document.getElementById('backup-list');
    if (!list) return;
    list.innerHTML = '<div class="empty">loading...</div>';
    try {
        const r = await fetch('/api/backup/list');
        const data = await r.json();
        const sections = [];
        for (const tier of ['manual', 'auto', 'pre_restore']) {
            const items = data[tier] || [];
            if (items.length === 0) continue;
            const rows = items.map(b => `
                <div class="backup-row">
                    <span class="backup-row-name">${esc(b.filename)}</span>
                    <span class="backup-row-meta">${b.size_kb} KB · ${b.modified.replace('T',' ').replace('+00:00','Z')}</span>
                    <button class="backup-row-btn restore"
                            onclick="restoreBackup('${esc(b.filename)}','${esc(b.tier)}')">↺ RESTORE</button>
                    <button class="backup-row-btn del"
                            onclick="deleteBackup('${esc(b.filename)}','${esc(b.tier)}')">✕</button>
                </div>
            `).join('');
            sections.push(`
                <div class="backup-section">
                    <div class="backup-section-head">${tier.toUpperCase()} (${items.length})</div>
                    ${rows}
                </div>
            `);
        }
        list.innerHTML = sections.join('') || '<div class="empty">no backups yet</div>';
    } catch (err) {
        list.innerHTML = '<div class="empty">error loading list</div>';
    }
}

async function restoreBackup(filename, tier) {
    const msg = `Restore the database from ${tier}/${filename}?\n\n` +
                `Your CURRENT data will be saved to pre_restore/ first, so this is reversible.\n` +
                `After restore, you must restart the app for the new data to fully load.`;
    if (!confirm(msg)) return;
    const fd = new FormData();
    fd.append('filename', filename);
    fd.append('tier', tier);
    try {
        const r = await fetch('/api/backup/restore', { method: 'POST', body: fd });
        const data = await r.json();
        if (data.ok) {
            alert('Restored from ' + filename + '\n\nIMPORTANT: stop the app (Ctrl+C in PowerShell) and run .\\scripts\\run.ps1 again to reload the database fully.');
            await refreshBackupStatus();
            await loadBackupList();
        } else {
            alert('restore failed: ' + (data.error || 'unknown'));
        }
    } catch (err) { alert('error: ' + err); }
}

async function deleteBackup(filename, tier) {
    if (!confirm(`Delete backup ${tier}/${filename}? This cannot be undone.`)) return;
    const fd = new FormData();
    fd.append('filename', filename);
    fd.append('tier', tier);
    try {
        const r = await fetch('/api/backup/delete', { method: 'POST', body: fd });
        const data = await r.json();
        if (data.ok) {
            await refreshBackupStatus();
            await loadBackupList();
        } else {
            alert('delete failed: ' + (data.error || 'unknown'));
        }
    } catch (err) { alert('error: ' + err); }
}

// Refresh status on load
document.addEventListener('DOMContentLoaded', () => {
    if (document.getElementById('backup-status')) {
        refreshBackupStatus();
        // Light polling so the status reflects new auto-snapshots from restarts
        setInterval(refreshBackupStatus, 30000);
    }
});


// ============================================================
// v22a: Safe JSON fetch helper -- shared across all pages.
// Surfaces non-JSON server errors readably instead of cryptic
// "SyntaxError: Unexpected token 'I' in 'Internal Se...'".
// Usage:
//   const data = await safeJsonFetch(url, opts);
//   if (data.ok) { ... } else { alert(data.error); }
// ============================================================
async function safeJsonFetch(url, opts) {
    let r;
    try {
        r = await fetch(url, opts);
    } catch (e) {
        return { ok: false, error: `network: ${e.message || e}` };
    }
    const text = await r.text();
    if (!r.ok) {
        // Server returned non-2xx. Try JSON; if not, surface status + excerpt.
        try {
            const parsed = JSON.parse(text);
            return { _httpError: true, status: r.status, ...parsed };
        } catch (_) {
            return {
                _httpError: true,
                status: r.status,
                ok: false,
                error: `HTTP ${r.status}: ${text.substring(0, 200)}`,
            };
        }
    }
    try {
        return JSON.parse(text);
    } catch (_) {
        return { ok: false, error: `non-JSON response: ${text.substring(0, 200)}` };
    }
}
