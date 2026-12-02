/* Push notifications: the Push button on the menu and on each Studio's Needs you. It turns Web Push on for this
   browser (a phone's home-screen app, a desktop browser), keeps the ntfy and webhook addresses, and sends a test.
   The server does the sending (push.py); the worker (sw.js) shows what arrives with no page open. */
(function () {
  'use strict';
  const P = { root: './', open: null, toast: null, view: null, sub: null, busy: false, results: null, err: '', pop: null, btns: new Set() };
  const el = (tag, attrs, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') n.className = v; else if (k.startsWith('on')) n.addEventListener(k.slice(2), v); else if (k === 'value') n.value = v; else n.setAttribute(k, v === true ? '' : v);
    }
    for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) n.append(k);
    return n;
  };
  const webOk = () => 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window && window.isSecureContext;
  const apple = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const installed = () => (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
  const base = () => new URL(P.root, location.href).href;
  const page = () => location.href.split('#')[0];
  const say = (msg) => { if (P.toast) P.toast(msg); };

  async function call(method, path, body) {
    const res = await fetch(P.root + 'api/push' + path, { method, cache: 'no-store', credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(Object.assign({ base: base() }, body)) : undefined });
    let data = {};
    try { data = await res.json(); } catch (e) { /* not JSON: a sign-in page, say */ }
    if (!res.ok) throw new Error(data.error || ('The Studio answered ' + res.status));
    return data;
  }
  const bytes = (b64) => { const s = atob(b64.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - b64.length % 4) % 4)); return Uint8Array.from(s, (c) => c.charCodeAt(0)); };
  const same = (buf, key) => { if (!buf) return false; const a = new Uint8Array(buf); return a.length === key.length && a.every((x, i) => x === key[i]); };

  async function registration(make) {
    if (!webOk()) return null;
    const r = await navigator.serviceWorker.getRegistration(P.root);
    if (r || !make) return r || null;
    return navigator.serviceWorker.register(P.root + 'web/sw.js', { scope: P.root });
  }
  async function load() {
    if (P.loading) return;
    P.loading = true;
    try {
      const r = await registration(false);
      P.sub = r ? await r.pushManager.getSubscription() : null;
      P.view = await call('GET', P.sub ? '?endpoint=' + encodeURIComponent(P.sub.endpoint) : '');
      P.err = '';
    } catch (e) { P.err = String(e.message || e); }
    P.loading = false;
    draw();
  }
  const isOn = () => !!(P.sub && P.view && P.view.this);

  async function turnOn() {
    let allowed = Notification.permission;
    if (allowed === 'default') { try { allowed = await Notification.requestPermission(); } catch (e) { allowed = Notification.permission; } }
    if (allowed !== 'granted') throw new Error(allowed === 'denied' ? 'Blocked: allow notifications for this site in the browser' : 'Not allowed: press On, then Allow');
    const key = bytes((await call('GET', '/key')).key);
    const r = await registration(true);
    await navigator.serviceWorker.ready;
    let sub = await r.pushManager.getSubscription();
    if (sub && !same(sub.options && sub.options.applicationServerKey, key)) { await sub.unsubscribe(); sub = null; } // the server's key changed
    sub = sub || await r.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    P.view = await call('POST', '/subscribe', { subscription: sub.toJSON(), agent: navigator.userAgent });
    P.sub = sub;
  }
  async function turnOff() {
    const endpoint = P.sub ? P.sub.endpoint : '';
    if (P.sub) { try { await P.sub.unsubscribe(); } catch (e) { /* gone already */ } }
    P.sub = null;
    P.view = await call('POST', '/unsubscribe', { endpoint });
  }
  async function run(what, done) {
    if (P.busy) return;
    P.busy = true; P.err = ''; draw();
    try { await what(); if (done) say(done); } catch (e) { P.err = String(e.message || e); }
    P.busy = false; draw();
  }
  const toggle = () => run(isOn() ? turnOff : turnOn, isOn() ? 'Push off on this device' : 'Push on for this device');
  const test = () => run(async () => {
    const d = await call('POST', '/test', { endpoint: isOn() ? P.sub.endpoint : '', page: page() });
    P.results = d.results || [];
    await load();
  });
  const save = () => run(async () => {
    P.view = Object.assign({}, P.view, await call('POST', '/settings', { ntfy: P.pop.querySelector('[name=ntfy]').value, webhook: P.pop.querySelector('[name=webhook]').value }));
  }, 'Saved');

  const WAY = { web: 'Web Push', ntfy: 'ntfy', webhook: 'Webhook' };
  function draw() {
    const v = P.view || {};
    for (const b of P.btns) {
      if (!b.isConnected) { P.btns.delete(b); continue; }
      const any = isOn() || v.ntfy || v.webhook;
      b.classList.toggle('on', !!any); b.setAttribute('aria-pressed', String(!!any));
    }
    if (!P.pop) return;
    const here = !webOk() ? (apple() && !installed() ? 'Add to Home Screen, then open it from there' : 'Needs https') : null;
    const denied = webOk() && Notification.permission === 'denied';
    const others = Math.max(0, (v.subscribed || 0) - (isOn() ? 1 : 0));
    const ntfy = P.pop.querySelector('[name=ntfy]'), hook = P.pop.querySelector('[name=webhook]');
    const kids = [
      el('div', { class: 'jh' }, el('h2', { class: 'grow' }, 'Push notifications'), el('button', { class: 'btn small', type: 'button', onclick: hide }, 'Close (Esc)')),
      el('div', { class: 'jh' }, el('b', { class: 'grow' }, 'This device'),
        here ? el('span', { class: 'muted' }, here)
          : el('button', { class: 'btn small' + (isOn() ? ' on' : ''), type: 'button', 'aria-pressed': String(isOn()), disabled: P.busy || (denied && !isOn()), onclick: toggle },
            denied && !isOn() ? 'Blocked here' : isOn() ? 'On' : 'Off')),
      others ? el('div', { class: 'muted' }, others === 1 ? 'And 1 other device' : 'And ' + others + ' other devices') : null,
      el('label', { class: 'pushrow' }, el('span', {}, 'ntfy topic'), el('input', { class: 'field', name: 'ntfy', type: 'url', placeholder: 'https://ntfy.sh/your-secret-topic', value: ntfy ? ntfy.value : v.ntfy || '', autocomplete: 'off', spellcheck: 'false' })),
      el('label', { class: 'pushrow' }, el('span', {}, 'Webhook'), el('input', { class: 'field', name: 'webhook', type: 'url', placeholder: 'https://…', value: hook ? hook.value : v.webhook || '', autocomplete: 'off', spellcheck: 'false' })),
      el('div', { class: 'jh' }, el('span', { class: 'grow' }),
        el('button', { class: 'btn small', type: 'button', disabled: P.busy, onclick: save }, 'Save'),
        el('button', { class: 'btn small primary', type: 'button', disabled: P.busy, onclick: test }, P.busy ? 'Sending…' : 'Send test push')),
      P.err ? el('div', { class: 'tline bad' }, P.err) : null,
      ...(P.results || []).map((r) => el('div', { class: 'tline' + (r.ok ? '' : ' bad') }, (WAY[r.way] || r.way) + (r.to ? ' (' + r.to + ')' : '') + ': ' + (r.ok ? 'sent' : r.error || 'not sent'))),
      !P.results && v.last ? el('div', { class: 'muted' }, 'Last sent ' + new Date(v.last.at).toLocaleString() + ': ' + v.last.title) : null,
    ];
    P.pop.replaceChildren(...kids.filter(Boolean));
  }
  const key = (e) => { if (e.key === 'Escape') { hide(); e.stopPropagation(); } };
  function hide() { if (P.pop) P.pop.remove(); P.pop = null; P.results = null; document.removeEventListener('keydown', key); }
  function show() {
    if (P.pop) { hide(); return; }
    P.pop = el('div', { class: 'notepop pushpop', role: 'dialog', 'aria-label': 'Push notifications' });
    document.body.append(P.pop);
    document.addEventListener('keydown', key);
    draw(); load();
  }

  // a tap on a notification while this Studio is open: the worker hands the card's address here
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.addEventListener('message', (e) => {
      const d = e.data || {};
      if (d.studio !== 'open' || !d.url) return;
      if (P.open) { P.open(d.url); return; }
      const to = new URL(d.url, location.href);
      if (to.origin + to.pathname === location.origin + location.pathname) location.hash = to.hash; else location.href = to.href;
    });
    try { navigator.serviceWorker.startMessages(); } catch (e) { /* older browsers start them by themselves */ }
  }

  window.StudioPush = {
    // root: the page the worker's scope is (the menu on a server with several Studios); open: moves this page to a card
    setup(opts) {
      Object.assign(P, opts || {});
      if (webOk()) registration(false).then((r) => r && r.update()).catch(() => {}); // a new sw.js, when there is one
    },
    button() {
      const b = el('button', { class: 'btn small push-btn', type: 'button', onclick: show, title: 'Push notifications to this phone or PC' }, 'Push');
      P.btns.add(b);
      if (!P.view && !P.err) load(); else draw();
      return b;
    },
  };
})();
