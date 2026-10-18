// Demo page: "show a face" to the simulated terminals and mirror what their screens display.
(() => {
  const {$$, api, toast, esc} = VG;
  const LABEL = {waiting: ['info', 'Waiting for card'], onsite: ['ok', 'Inside'], checkout: ['warn', 'Checking out']};

  function paint(d) {
    Object.entries(d.screens || {}).forEach(([key, s]) => {
      const el = document.querySelector(`[data-screen="${key}"]`); if (!el) return;
      el.className = 'device-screen' + (s.ok === true ? ' ok' : s.ok === false ? ' bad' : '');
      el.querySelector('.msg').textContent = s.msg === 'ready' ? 'Ready' : s.msg;
      el.querySelector('.at').textContent = s.at || '';
    });
    $$('[data-status]').forEach(td => {
      const v = (d.visits || {})[td.dataset.status];
      const [cls, txt] = v ? LABEL[v.status] : ['grey', 'Not inside'];
      td.innerHTML = `<span class="tag ${cls}">${esc(txt)}</span>${v && v.card ? ` <b>${esc(v.card)}</b>` : ''}`;
      const skip = document.querySelector(`[data-skip="${td.dataset.status}"]`);
      if (skip) skip.hidden = !(v && v.status === 'onsite');
    });
  }
  const load = () => api('/api/demo/state').then(paint).catch(() => {});

  document.addEventListener('click', async e => {
    const b = e.target.closest('[data-scan]');
    if (b) {
      b.disabled = true;
      try {
        await api('/api/demo/scan', {terminal: b.dataset.scan, vid: b.dataset.vid});
        await load(); setTimeout(load, 3500); setTimeout(load, 7000);
      } catch (err) { toast(err.message, 'err'); }
      b.disabled = false;
      return;
    }
    const s = e.target.closest('[data-skip]');
    if (s) {
      try { await api(`/api/demo/skip-gap/${s.dataset.skip}`, {}); toast('Done - the next desk scan is a check-out'); }
      catch (err) { toast(err.message, 'err'); }
    }
  });
  load(); setInterval(load, 3000);
})();
