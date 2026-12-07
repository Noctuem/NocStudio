/* Spoken notes: record, stop, play, record again, delete, and the words written into the note. One recorder for the
   whole page; each note that can be spoken has a control of its own (StudioVoice.control), and whoever makes it says
   where the recording is kept and how its words are had. The page keeps the recording first; the words come after. */
(function () {
  'use strict';
  const el = (tag, attrs, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') n.className = v; else if (k === 'html') n.innerHTML = v; else if (k.startsWith('on')) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v === true ? '' : v);
    }
    for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) n.append(k);
    return n;
  };
  // what a browser records in, best first: Opus in WebM on Chromium and Firefox, AAC in MP4 on Safari (iPhone)
  const TYPES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4;codecs=mp4a.40.2', 'audio/mp4', 'audio/ogg;codecs=opus', 'audio/aac'];
  const extOf = (mime) => { const m = String(mime || '').toLowerCase(); return m.includes('webm') ? 'weba' : m.includes('mp4') ? 'm4a' : m.includes('aac') ? 'aac' : m.includes('ogg') ? 'ogg' : 'weba'; };
  const pick = () => { try { return TYPES.find((t) => MediaRecorder.isTypeSupported(t)) || ''; } catch (e) { return ''; } };
  const can = () => !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  const clock = (s) => { s = Math.max(0, Math.round(s || 0)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
  const ICON_PLAY = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M3 1.5l7 4.5-7 4.5z"/></svg>';
  const ICON_STOP = '<svg viewBox="0 0 12 12" aria-hidden="true"><rect x="2.5" y="2.5" width="7" height="7"/></svg>';

  const V = { now: null, subs: new Set(), toast: null, player: null, playing: null };
  const tell = () => V.subs.forEach((fn) => { try { fn(); } catch (e) { /* a control that is gone */ } });
  const say = (msg) => { if (V.toast) V.toast(msg); };

  // start the microphone: resolves once it records. The one recording is V.now: { owner, seconds(), stop() -> { blob, ext, seconds } }
  async function begin(owner) {
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } }); }
    catch (e) { throw new Error(e && (e.name === 'NotAllowedError' || e.name === 'SecurityError') ? 'Microphone blocked' : 'No microphone'); }
    const type = pick(), chunks = [];
    let rec;
    try { rec = new MediaRecorder(stream, type ? { mimeType: type, audioBitsPerSecond: 64000 } : undefined); }
    catch (e) { stream.getTracks().forEach((t) => t.stop()); throw new Error('This browser cannot record'); }
    rec.addEventListener('dataavailable', (e) => { if (e.data && e.data.size) chunks.push(e.data); });
    const t0 = performance.now();
    const done = new Promise((ok) => rec.addEventListener('stop', () => {
      stream.getTracks().forEach((t) => t.stop());
      const mime = rec.mimeType || type || (chunks[0] && chunks[0].type) || 'audio/webm';
      ok({ blob: new Blob(chunks, { type: mime.split(';')[0] }), ext: extOf(mime), seconds: Math.round((performance.now() - t0) / 100) / 10 });
    }));
    rec.start();
    const timer = setInterval(tell, 250);
    V.now = { owner, seconds: () => (performance.now() - t0) / 1000,
      stop() { clearInterval(timer); if (V.now === this) V.now = null; try { if (rec.state !== 'inactive') rec.stop(); } catch (e) { /* stopped already */ } tell(); return done; } };
    tell();
  }
  function play(url, owner) {
    if (!V.player) { V.player = new Audio(); V.player.addEventListener('ended', () => { V.playing = null; tell(); }); V.player.addEventListener('pause', () => { V.playing = null; tell(); }); }
    if (V.playing === owner) { V.player.pause(); return; }
    V.player.pause(); V.player.src = url; V.playing = owner; tell();
    V.player.play().catch(() => { V.playing = null; tell(); say('The browser would not play it'); });
  }

  // One note's control. o: get() -> the kept recording { file | url, seconds, text } or null; can() -> it may be changed;
  // save(blob, ext, seconds) -> the recording as kept; set(v | null) puts it on the note's record; src(v) -> where it plays
  // from; words(v) -> its words; text(words, v) writes them into the note; drop() takes the kept recording away;
  // before() is told a recording is about to start (false refuses it); label: the words on the Record button, none for a dot
  function control(o) {
    const me = { state: '', err: '' };  // state: '', 'saving', 'words', 'failed'
    const rec = el('button', { class: 'btn small rec', type: 'button', onclick: (e) => { e.currentTarget.blur(); toggle(); } });
    const playBtn = el('button', { class: 'play', type: 'button', onclick: () => { const v = o.get(); if (v) play(o.src(v), me); } });
    const len = el('span', { class: 'vt' }), said = el('span', { class: 'vt' });
    const again = el('button', { class: 'btn small', type: 'button', onclick: () => words() }, 'Retry');
    const del = el('button', { class: 'btn small', type: 'button', title: 'Delete the recording', 'aria-label': 'Delete the recording', onclick: () => drop() }, '×');
    const box = el('span', { class: 'voice' }, rec, playBtn, len, said, again, del);
    const mine = () => !!V.now && V.now.owner === me;

    function draw() {
      V.subs.add(sub);  // a control drawn again is on the page again
      const v = o.get(), on = mine(), may = o.can() && can();
      box.hidden = !v && !may;
      rec.hidden = !may; rec.classList.toggle('on', on); rec.setAttribute('aria-pressed', String(on));
      rec.disabled = (!!V.now && !on) || me.state === 'saving';
      const name = on ? 'Stop' : v ? 'Record again' : 'Record';
      rec.title = name; rec.setAttribute('aria-label', name);
      rec.replaceChildren(el('span', { class: 'dot', 'aria-hidden': 'true' }), on ? 'Stop ' + clock(V.now.seconds()) : (o.label || ''));
      const shown = !!v && !on;
      playBtn.hidden = len.hidden = !shown; del.hidden = !shown || !o.can();
      if (shown) {
        const going = V.playing === me;
        playBtn.innerHTML = going ? ICON_STOP : ICON_PLAY; playBtn.classList.toggle('on', going);
        playBtn.title = going ? 'Stop' : 'Play'; playBtn.setAttribute('aria-label', playBtn.title);
        len.textContent = clock(v.seconds);
      }
      said.hidden = !me.state || on; said.classList.toggle('bad', me.state === 'failed');
      said.textContent = me.state === 'saving' ? 'Saving…' : me.state === 'words' ? 'Transcribing…' : me.state === 'failed' ? (me.err || 'Not transcribed') : '';
      again.hidden = me.state !== 'failed' || on || !o.can() || !v;
    }
    async function words() {
      const v = o.get();
      if (!v) return;
      me.state = 'words'; me.err = ''; draw();
      try {
        const text = String(await o.words(v) || '').trim();
        if (o.get() !== v) return;  // recorded again, or taken away, meanwhile
        if (!text) { me.state = 'failed'; me.err = 'No words heard'; draw(); return; }
        me.state = ''; o.text(text, v);
      } catch (e) { if (o.get() === v) { me.state = 'failed'; me.err = String(e.message || e).slice(0, 80); } }
      draw();
    }
    async function finish() {
      const got = await V.now.stop();
      if (!got.blob.size || got.seconds < 0.3) { me.state = ''; draw(); return; }
      me.state = 'saving'; draw();
      let v;
      try { v = await o.save(got.blob, got.ext, got.seconds); }
      catch (e) { me.state = ''; draw(); say('The recording was not saved: ' + (e.message || e)); return; }
      o.set(v);
      await words();
    }
    async function toggle() {
      if (mine()) return finish();
      if (V.now || !o.can() || !can() || me.state === 'saving') return;
      if (o.before && o.before() === false) return;
      if (V.player) V.player.pause();
      try { await begin(me); } catch (e) { say(e.message); }
      draw();
    }
    async function drop() {
      if (!o.can() || !o.get()) return;
      if (V.playing === me) V.player.pause();
      try { await o.drop(); } catch (e) { say(String(e.message || e)); return; }
      me.state = ''; o.set(null); draw();
    }
    // a control that has left the page stops listening, unless it is still at work; drawing it again brings it back
    const sub = () => {
      if (box.isConnected) { me.seen = true; draw(); }
      else if (mine() || me.state === 'saving' || me.state === 'words') draw();
      else if (me.seen) V.subs.delete(sub);
    };
    me.el = box; me.draw = draw; me.toggle = toggle;
    me.gone = () => { V.subs.delete(sub); if (mine()) V.now.stop(); if (V.playing === me) V.player.pause(); };
    draw();
    return me;
  }

  window.StudioVoice = {
    can,
    control,
    setup(opts) { Object.assign(V, opts || {}); },
    // whether something is being recorded now, how long it has been, and the control it belongs to
    active: () => !!V.now,
    seconds: () => (V.now ? V.now.seconds() : 0),
    // stop what is being recorded and keep it, as its own Stop button would
    stop() { if (V.now) V.now.owner.toggle(); },
    on(fn) { V.subs.add(fn); return () => V.subs.delete(fn); },
    clock,
    // for the self-test and a page that wants to know: what this browser would record in
    type: () => (can() ? pick() : ''),
    extOf,
  };
})();
