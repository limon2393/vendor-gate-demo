// Vendor Gate - shared helpers (no inline scripts: the Content-Security-Policy forbids them)
window.VG = (() => {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const hm = s => s ? String(s).slice(11, 16) : '';
  const csrf = () => document.querySelector('meta[name=csrf-token]').content;

  async function api(url, body) {
    const r = await fetch(url, {
      method: body !== undefined ? 'POST' : 'GET',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf()},
      body: body !== undefined ? JSON.stringify(body) : undefined, credentials: 'same-origin'});
    if (r.status === 401) { location.href = '/login?next=' + encodeURIComponent(location.pathname); throw new Error('Logged out'); }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || ('Error ' + r.status));
    return j;
  }

  function toast(msg, kind) {
    let t = $('#toast');
    if (!t) { t = document.createElement('div'); t.id = 'toast'; t.className = 'toast'; document.body.appendChild(t); }
    t.textContent = msg; t.className = 'toast show' + (kind ? ' ' + kind : '');
    clearTimeout(t._h); t._h = setTimeout(() => t.className = 'toast', kind === 'err' ? 6000 : 3800);
  }

  function beep(freq = 880, ms = 180) {
    try {
      const a = new (window.AudioContext || window.webkitAudioContext)(), o = a.createOscillator(), g = a.createGain();
      o.frequency.value = freq; o.connect(g); g.connect(a.destination); g.gain.value = .08; o.start(); o.stop(a.currentTime + ms / 1000);
    } catch (e) {}
  }

  function img(v, cls) {
    return v.photo ? `<img class="${cls || 'thumb'}" src="${esc(v.photo)}" alt="">`
                   : `<div class="noimg ${cls || ''}">${esc((v.name || '?')[0])}</div>`;
  }

  async function manualCheckin(id, name) {
    const reason = prompt(`Manual check-in for ${name}.\nReason (e.g. face not recognised, terminal offline):`, 'Face not recognised');
    if (reason === null) return false;
    try { const r = await api(`/api/vendors/${id}/checkin`, {reason}); toast(r.message); return true; }
    catch (e) { toast(e.message, 'err'); return false; }
  }

  // Vendor search by contact number / name / ID, used on the desk and the register page
  function search(input, box, opts = {}) {
    let timer;
    const run = async () => {
      const q = input.value.trim();
      if (q.length < 2) { box.innerHTML = ''; return; }
      const d = await api('/api/vendors/search?q=' + encodeURIComponent(q));
      const list = d.exact ? [d.exact, ...d.results.filter(r => r.id !== d.exact.id)] : d.results;
      let html = list.map(v => `
        <div class="result">${img(v)}
          <div class="grow"><span class="vid">${esc(v.vid)}</span> <b>${esc(v.name)}</b>
            <span class="muted small">${[v.company, v.phone, v.nid && 'NID ' + v.nid].filter(Boolean).map(esc).join(' · ')}</span>
            <div class="small">${v.problem ? `<span class="tag bad">${esc(v.problem)}</span>`
              : `<span class="tag ok">Valid to ${esc(v.valid_to)}, ${esc(v.time_from)}-${esc(v.time_to)}</span>`}
              ${v.location ? `<span class="tag grey">${esc(v.location)}</span>` : ''}
              ${v.photo ? '' : '<span class="tag warn">No photo</span>'}</div></div>
          ${!v.problem && v.photo ? `<button type="button" class="btn sm" data-ci="${Number(v.id)}" data-name="${esc(v.name)}">Check in</button>` : ''}
          <a class="btn ghost sm" href="${esc(v.edit)}">${v.problem ? 'Renew access' : 'Retake photo / edit'}</a>
        </div>`).join('');
      if (!d.exact && d.phone) {
        html = `<div class="result"><div class="grow"><b>${esc(d.phone)}</b> is not registered.</div>
                <a class="btn green" href="${esc(d.new_url)}">Register new vendor</a></div>` + html;
      } else if (!list.length) {
        html = `<div class="result"><div class="grow muted">No vendor found.</div><a class="btn green sm" href="${esc(d.new_url)}">Register new vendor</a></div>`;
      }
      box.innerHTML = html;
      $$('[data-ci]', box).forEach(b => b.onclick = async () => {
        if (await manualCheckin(+b.dataset.ci, b.dataset.name)) { input.value = ''; box.innerHTML = ''; opts.onCheckin && opts.onCheckin(); }
      });
    };
    input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => run().catch(e => toast(e.message, 'err')), 250); });
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); clearTimeout(timer); run(); } });
    if (input.value) run();
  }

  // forms with data-confirm ask first
  document.addEventListener('submit', e => {
    const f = e.target;
    if (f.dataset.confirm && !confirm(f.dataset.confirm)) e.preventDefault();
  });
  // buttons with data-checkin (vendor page)
  document.addEventListener('click', async e => {
    const b = e.target.closest('[data-checkin]');
    if (b && await manualCheckin(+b.dataset.checkin, b.dataset.name)) location.href = '/desk';
  });

  return {$, $$, esc, hm, api, toast, beep, img, search, manualCheckin};
})();
