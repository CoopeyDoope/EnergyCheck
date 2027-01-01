// Storage, encryption, GitHub sync and push alerts.
// Your data lives on this device first. With a passphrase and a GitHub token it is also
// encrypted here (AES-GCM) and saved to the repo's "data" branch, where the daily job reads it.
window.EC = (() => {
  const LS = 'energycheck-v1', API = 'https://api.github.com', enc = new TextEncoder(), dec = new TextDecoder();
  const read = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d } catch (e) { return d } };
  let map = read(LS, {}), cfg = null, key = null, token = '', timer = 0, busy = null, edits = 0;
  const subs = new Set(), views = new Set();
  const EC = { market: read('energycheck-market', null), usage: null, status: read('energycheck-status', null), sync: 'off', lock: 'none' };
  const tell = () => views.forEach(f => f());

  /* small key-value store for secrets: the key is kept non-extractable */
  const idb = () => new Promise((ok, no) => { const r = indexedDB.open('energycheck', 1); r.onupgradeneeded = () => r.result.createObjectStore('kv'); r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error) });
  const kv = async (mode, fn) => { const d = await idb(); return new Promise((ok, no) => { const r = fn(d.transaction('kv', mode).objectStore('kv')); r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error) }) };
  const kget = k => kv('readonly', s => s.get(k)), kset = (k, v) => kv('readwrite', s => v == null ? s.delete(k) : s.put(v, k));

  /* crypto, matching jobs/vault.py */
  const b64 = u => { let s = ''; for (let i = 0; i < u.length; i += 8192) s += String.fromCharCode(...u.subarray(i, i + 8192)); return btoa(s) };
  const un64 = s => Uint8Array.from(atob(s.replace(/\s/g, '')), c => c.charCodeAt(0));
  const pipe = async (u, S) => new Uint8Array(await new Response(new Blob([u]).stream().pipeThrough(S)).arrayBuffer());
  const derive = async p => crypto.subtle.deriveKey({ name: 'PBKDF2', hash: 'SHA-256', salt: un64(cfg.salt), iterations: cfg.iterations }, await crypto.subtle.importKey('raw', enc.encode(p.trim().normalize('NFC')), 'PBKDF2', false, ['deriveKey']), { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
  const seal = async o => { const iv = crypto.getRandomValues(new Uint8Array(12)); return JSON.stringify({ v: 1, iv: b64(iv), ct: b64(new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, await pipe(enc.encode(JSON.stringify(o)), new CompressionStream('gzip'))))) }) };
  const open = async (s, k = key) => { const j = JSON.parse(s), p = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: un64(j.iv) }, k, un64(j.ct)); return JSON.parse(dec.decode(await pipe(new Uint8Array(p), new DecompressionStream('gzip')))) };

  /* same small interface the app already used */
  const snap = (id, v) => ({ id, exists: v != null, data: () => v });
  const persist = () => localStorage.setItem(LS, JSON.stringify(map));
  const fire = () => subs.forEach(f => f());
  const write = (p, v) => { const old = map[p]; map[p] = { v, t: Math.max(Date.now(), (old?.t || 0) + 1) }; try { persist() } catch (e) { old ? map[p] = old : delete map[p]; throw e } edits++; fire(); later() };
  const watch = g => { subs.add(g); setTimeout(g); return () => subs.delete(g) };
  EC.db = {
    doc: p => ({ onSnapshot: f => watch(() => f(snap(p.split('/')[1], map[p]?.v))), set: async v => write(p, JSON.parse(JSON.stringify(v))), delete: async () => write(p, null) }),
    collection: c => ({ onSnapshot: f => watch(() => f({ docs: Object.keys(map).filter(k => k.startsWith(c + '/') && map[k].v).map(k => snap(k.slice(c.length + 1), map[k].v)) })) })
  };

  /* GitHub */
  const raw = async f => { const r = await fetch(`https://raw.githubusercontent.com/${cfg.owner}/${cfg.repo}/${cfg.branch}/${f}?t=${Math.floor(Date.now() / 6e5)}`); if (r.status === 404) return null; if (!r.ok) throw Error('raw ' + r.status); return r.text() };
  const gh = (f, o = {}) => fetch(`${API}/repos/${cfg.owner}/${cfg.repo}/contents/${f}${o.method ? '' : '?ref=' + cfg.branch}`, { cache: 'no-store', ...o, headers: { Accept: 'application/vnd.github+json', Authorization: 'Bearer ' + token } });
  const merge = r => { let mine = false; for (const p in r) if (!map[p] || r[p].t > map[p].t) map[p] = r[p]; for (const p in map) if (!r[p] || map[p].t > r[p].t) mine = true; return mine };
  const later = () => { if (!key || !token) return; clearTimeout(timer); EC.sync = 'saving'; tell(); timer = setTimeout(sync, 1500) };
  async function once() {
    for (let i = 0; i < 4; i++) {
      const r = await gh('state.json');
      if (r.status === 401 || r.status === 403) throw Error('token');
      let sha, mine = true;
      if (r.ok) { const j = await r.json(); sha = j.sha; let s; try { s = await open(dec.decode(un64(j.content))) } catch (e) { throw Error('pass') } mine = merge(s); persist(); fire() }
      else if (r.status !== 404) throw Error('net');
      if (!mine) return;
      const w = await gh('state.json', { method: 'PUT', body: JSON.stringify({ message: 'Sync', branch: cfg.branch, sha, content: b64(enc.encode(await seal(map))) }) });
      if (w.ok) return;
      if (w.status === 401 || w.status === 403 || w.status === 404) throw Error('token');
      if (w.status !== 409 && w.status !== 422) throw Error('net');
    }
    throw Error('net');
  }
  function sync() {
    if (!key || !token) return Promise.resolve();
    if (busy) return busy.then(sync);
    const at = edits;
    return busy = once().then(() => { EC.sync = 'ok' }, e => { EC.sync = ['token', 'pass'].includes(e.message) ? e.message : 'net' }).then(() => { busy = null; tell(); if (EC.sync === 'ok' && edits !== at) later() });
  }
  async function pull() {
    try { const m = await raw('market.json'); if (m) { EC.market = JSON.parse(m); localStorage.setItem('energycheck-market', m) } } catch (e) {}
    try { const s = await raw('status.json'); if (s) { EC.status = JSON.parse(s); localStorage.setItem('energycheck-status', s) } } catch (e) {}
    try { const u = await raw('usage.json'); if (u) { try { localStorage.setItem('energycheck-usage', u) } catch (e) {} } } catch (e) {}
    await usage(); tell();
  }
  async function usage() {
    if (!key) return;
    const u = localStorage.getItem('energycheck-usage'); if (!u) { EC.lock = 'set'; return }
    try { EC.usage = await open(u); EC.lock = 'ok' } catch (e) { EC.usage = null; EC.lock = 'wrong' }
  }

  Object.assign(EC, {
    onChange: f => views.add(f), hasToken: () => !!token, hasKey: () => !!key,
    async unlock(p) {
      const k = await derive(p), u = await raw('usage.json').catch(() => null);
      if (u) try { await open(u, k) } catch (e) { return false }
      key = k; await kset('key', k); await pull(); sync(); return true;
    },
    async setToken(t) { token = t.trim(); await kset('token', token || null); await sync(); if (!token) EC.sync = 'off'; tell(); return EC.sync },
    async forget() { key = null; token = ''; EC.usage = null; EC.sync = 'off'; EC.lock = 'none'; await kset('key', null); await kset('token', null); localStorage.removeItem('energycheck-usage'); tell() },
    sync,
    backup: () => JSON.stringify(Object.fromEntries(Object.entries(map).filter(([p, x]) => x.v && !p.startsWith('push/')).map(([p, x]) => [p, x.v])), null, 1),
    restore(s) {
      const o = JSON.parse(s), ok = /^(app|devices|readings|offers|deals|bills)\/[\w-]{1,40}$/, ps = Object.keys(o).filter(p => ok.test(p) && typeof o[p] === 'object' && (o[p] || map[p]?.v));
      if (!ps.length) throw Error('empty'); const t = Date.now(); // null removes an item; settings are merged so nothing already entered is lost
      for (const p of ps) map[p] = { v: p === 'app/settings' && o[p] ? { ...map[p]?.v, ...o[p] } : o[p], t: Math.max(t, (map[p]?.t || 0) + 1) }; persist(); fire(); later(); return ps.length;
    },
    async alerts() {
      if (!('serviceWorker' in navigator) || !window.PushManager || !window.Notification) return 'unsupported';
      if (await Notification.requestPermission() !== 'granted') return 'denied';
      const reg = await navigator.serviceWorker.ready, id = (await kget('device')) || b64(crypto.getRandomValues(new Uint8Array(9))).replace(/\W/g, 'x');
      const kp = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']), pub = new Uint8Array(await crypto.subtle.exportKey('raw', kp.publicKey)), priv = (await crypto.subtle.exportKey('jwk', kp.privateKey)).d;
      await (await reg.pushManager.getSubscription())?.unsubscribe();
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: pub });
      await kset('device', id); await kset('push', true); write('push/' + id, { sub: sub.toJSON(), priv });
      await reg.showNotification('Alerts are on', { body: 'This is how EnergyCheck will reach you.', icon: 'icon-192.png' });
      return 'ok';
    },
    alertsOn: async () => !!(await kget('push').catch(() => 0)) && window.Notification?.permission === 'granted'
  });

  EC.ready = (async () => {
    try { cfg = await (await fetch('config.json')).json(); key = await kget('key') || null; token = await kget('token') || '' } catch (e) {}
    if (cfg) { await usage().catch(() => {}); tell(); pull(); sync() }
  })();
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
  document.addEventListener('visibilitychange', () => { if (!document.hidden && cfg) { pull(); sync() } });
  return EC;
})();
