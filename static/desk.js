// Live security desk / control room. Renders every panel whose container exists on the page.
(() => {
  const {$, $$, esc, hm, api, toast, beep, img} = VG;
  const IS_ADMIN = document.body.dataset.admin === '1';
  let CONFIRM = 'button';
  let first = true;
  const seenCheckin = new Set(), seenCheckout = new Set(), seenNotes = new Set();

  // desktop notifications: ask once, on the first click (browsers require a user gesture)
  document.addEventListener('click', () => {
    if ('Notification' in window && Notification.permission === 'default') Notification.requestPermission();
  }, {once: true});
  const desktopNote = msg => {
    try { if ('Notification' in window && Notification.permission === 'granted') new Notification('Vendor Gate', {body: msg}); }
    catch (e) {}
  };
  const typing = () => document.activeElement && ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName);
  const set = (id, v) => { const el = $('#' + id); if (el) el.textContent = v; };

  function outcomeTag(o) {
    const s = String(o || '');
    const cls = s.startsWith('CHECK-IN') ? 'ok' : s.startsWith('CHECK-OUT') ? 'info' : /DENIED|WITHOUT|unknown/i.test(s) ? 'bad'
              : s.startsWith('gate entry') ? 'teal' : 'grey';
    return `<span class="tag ${cls}">${esc(s || '-')}</span>`;
  }

  // ---------------------------------------------------------------- panels
  function renderTerminals(d) {
    const el = $('#terms'); if (!el) return;
    el.innerHTML = d.terminals.map(t => `<div title="${esc(t.error)}"><i class="dot ${t.online === true ? 'on' : t.online === false ? 'off' : ''}"></i>
      <b>${esc(t.name)}</b> <span class="${t.online === false ? '' : 'muted'}" style="${t.online === false ? 'color:var(--bad);font-weight:600' : ''}">
      ${t.online === true ? 'online' : t.online === false ? 'OFFLINE' : 'connecting…'}</span></div>`).join('') || '<span class="muted">No terminals configured</span>';
  }

  function renderNotes(d) {
    const n = d.notifications;
    set('bell-n', n.length);
    const cnt = $('#bell-n'); if (cnt) cnt.style.display = n.length ? '' : 'none';
    const box = $('#notes');
    if (box) box.innerHTML = n.length ? n.map(x => `<div class="n"><span class="tag ${x.kind === 'overstay' ? 'bad' : 'warn'}">${esc(x.kind.replace('_', ' '))}</span>
        <div class="grow">${esc(x.message)}<div class="muted small">${esc(x.created_at.slice(11, 16))}</div></div>
        <button class="btn ghost sm" data-ack="${x.id}">OK</button></div>`).join('') : '<div class="n muted">No new notifications</div>';
    n.forEach(x => {
      if (!seenNotes.has(x.id)) {
        seenNotes.add(x.id);
        if (!first) { toast(x.message, x.kind === 'overstay' ? 'err' : 'warn'); beep(520, 400); desktopNote(x.message); }
      }
    });
  }

  const sub = v => [v.company, v.phone, v.nid && 'NID ' + v.nid].filter(Boolean).map(esc).join(' · ');
  const loc = v => v.location ? `<div class="locline">${esc(v.location)}${v.floors ? ' · ' + esc(v.floors) : ''}</div>` : '';
  const brought = v => v.resp_name ? `<div class="small muted">Brought by ${esc(v.resp_name)} ${esc(v.resp_phone || '')}${v.resp_company ? ' (' + esc(v.resp_company) + ')' : ''}</div>` : '';
  const call = v => v.phone ? `<a class="tel" href="tel:${esc(v.phone)}">📞 ${esc(v.phone)}</a>`
    : v.resp_phone ? `<a class="tel" href="tel:${esc(v.resp_phone)}">📞 ${esc(v.resp_phone)}</a><div class="muted small">${esc(v.resp_name)} (responsible)</div>`
    : '<span class="muted">no number</span>';

  function checkoutCard(v) {
    const el = document.createElement('div');
    el.className = 'vcard out'; el.dataset.id = v.id;
    el.innerHTML = `${img(v, '')}
      <div>
        <div class="nm">${esc(v.name)} <span class="vid">${esc(v.vid)}</span></div>
        <div class="muted">${sub(v)}</div>${loc(v)}
        <div class="small" style="margin-top:4px"><span class="tag info">Face check-out ${hm(v.checkout_scan_at)}</span>
          ${v.overstay ? '<span class="tag bad">Overstayed</span>' : ''}</div>
        <div class="row"><span class="muted small">Collect card</span> <span class="cardno">${esc(v.card_no)}</span></div>
        ${CONFIRM === 'button'
          ? `<div class="row"><button class="btn green xl" data-return="${v.id}">Card received ✓</button>`
          : `<form class="row" data-retform="${v.id}" autocomplete="off"><input placeholder="Type card no. + Enter" maxlength="20" style="max-width:220px">
               <button class="btn green">Confirm return</button>`}
          <button type="button" class="btn ghost sm" data-stay="${v.id}" data-name="${esc(v.name)}">Not leaving</button>
        ${CONFIRM === 'button' ? '</div>' : '</form>'}
      </div>`;
    return el;
  }

  function waitCard(v) {
    const el = document.createElement('div');
    el.className = 'vcard'; el.dataset.id = v.id;
    el.innerHTML = `${img(v, '')}
      <div>
        <div class="nm">${esc(v.name)} <span class="vid">${esc(v.vid)}</span></div>
        <div class="muted">${sub(v)}</div>${loc(v)}
        <div class="small" style="margin-top:4px">
          <span class="tag ${v.checkin_method === 'face' ? 'ok' : 'info'}">${v.checkin_method === 'face' ? 'Face OK' : 'Manual'}</span>
          <span class="muted">at ${hm(v.checkin_at)} · hours ${esc(v.time_from)}-${esc(v.time_to)} · valid to ${esc(v.valid_to)}</span></div>
        <div class="small muted">GP: ${esc(v.gp_emp_name)} ${esc(v.gp_emp_phone)}</div>${brought(v)}
        ${v.owes && v.owes.length ? `<div class="blocked">⚠ Did not return card ${esc(v.owes.join(', '))} — collect it first</div>` : ''}
        <div class="blocked" ${v.blocked ? '' : 'hidden'}>⛔ ${esc(v.blocked || '')} — no card can be issued</div>
        <form class="row" autocomplete="off">
          <input placeholder="Card no." required maxlength="20" ${v.blocked ? 'disabled' : ''}>
          <button class="btn" ${v.blocked ? 'disabled' : ''}>Issue card</button>
          <button type="button" class="btn red sm" data-cancel>Cancel</button>
        </form>
      </div>`;
    $('form', el).onsubmit = async e => {
      e.preventDefault();
      const card = $('input', el).value.trim();
      try {
        const r = await api(`/api/visits/${v.id}/issue`, {card_no: card});
        toast(r.message, r.warning ? 'warn' : '');
        if (r.warning) setTimeout(() => toast(r.warning, 'err'), 3900);
        load();
      } catch (err) { toast(err.message, 'err'); }
    };
    $('[data-cancel]', el).onclick = async () => {
      if (!confirm(`Cancel check-in for ${v.name}? (no card issued)`)) return;
      await api(`/api/visits/${v.id}/cancel`, {}); load();
    };
    return el;
  }

  // keep existing cards (so typing is never interrupted), add new, remove gone; update blocked state
  function syncCards(box, items, make, empty, update) {
    if (!box) return [];
    const ids = new Set(items.map(v => String(v.id)));
    $$('.vcard', box).forEach(n => { if (!ids.has(n.dataset.id)) n.remove(); });
    box.querySelector('.empty')?.remove();
    const fresh = [];
    items.forEach(v => {
      const cur = box.querySelector(`.vcard[data-id="${v.id}"]`);
      if (!cur) { const n = make(v); box.appendChild(n); fresh.push([v, n]); }
      else if (update) update(cur, v);
    });
    if (!items.length) box.innerHTML = `<div class="empty">${empty}</div>`;
    return fresh;
  }

  function updateBlocked(el, v) {
    const b = $$('.blocked', el).at(-1); b.hidden = !v.blocked; b.textContent = v.blocked ? `⛔ ${v.blocked} — no card can be issued` : '';
    $$('input, button:not([data-cancel])', $('form', el)).forEach(x => x.disabled = !!v.blocked);
  }

  function renderOnsite(d) {
    const tb = $('#onsite'); if (!tb) return;
    tb.innerHTML = d.onsite.map(v => `
      <tr class="${v.overstay ? 'over' : ''}">
        <td><b style="font-size:17px">${esc(v.card_no)}</b></td>
        <td><div class="who-cell">${img(v)}<div><b>${esc(v.name)}</b> <span class="vid">${esc(v.vid)}</span>
          <div class="muted small">${esc(v.company)}</div>${loc(v)}</div></div></td>
        <td class="small">${esc(v.time_from)}-${esc(v.time_to)}</td>
        <td class="small">${v.overnight ? esc(v.visit_date) + ' ' : ''}${hm(v.card_issued_at)}<div class="muted">${esc(v.card_issued_by || '')}</div></td>
        <td class="small">${v.gate === 'open' ? '<span class="tag ok" title="Gate opens for this card">open</span>'
            : v.gate === 'failed' ? '<span class="tag bad" title="Gate not updated - retrying every minute">not updated</span>'
            : v.gate === 'pending' ? '<span class="tag warn">updating…</span>' : ''}
          ${v.gate_entry_at ? '<div class="muted">in ' + hm(v.gate_entry_at) + '</div>' : ''}</td>
        <td>${v.status === 'checkout' ? '<span class="tag info">Checking out</span>' : ''}
            ${v.overstay ? `<span class="tag bad">Overstay ${v.over_min} min</span>` : (v.status === 'onsite' ? '<span class="tag ok">Inside</span>' : '')}</td>
        <td style="white-space:nowrap"><button class="btn ghost sm" data-missing="${v.id}" data-name="${esc(v.name)}" data-card="${esc(v.card_no)}" title="Vendor already left with the card">Left with card</button>
          ${IS_ADMIN ? `<button class="btn red sm" data-force="${v.id}" data-name="${esc(v.name)}">Force check-out</button>` : ''}</td>
      </tr>`).join('');
    const empty = $('#onsiteEmpty'); if (empty) empty.style.display = d.onsite.length ? 'none' : '';
  }

  function renderOverstay(d) {
    const box = $('#overstay'); if (!box) return;
    const panel = box.closest('.panel');
    panel.classList.toggle('alert', d.overstay.length > 0);
    set('overCount', d.overstay.length);
    box.innerHTML = d.overstay.length ? `<table><thead><tr><th>Vendor</th><th>Call vendor</th><th>GP employee</th><th>Card</th><th>Over by</th><th></th></tr></thead>
      ${d.overstay.map(v => `<tr class="over">
        <td><b>${esc(v.name)}</b> <span class="vid">${esc(v.vid)}</span><div class="small">${esc(v.company)}</div></td>
        <td>${call(v)}</td>
        <td class="small">${esc(v.gp_emp_name)}<br><a href="tel:${esc(v.gp_emp_phone)}">${esc(v.gp_emp_phone)}</a></td>
        <td><b>${esc(v.card_no)}</b></td>
        <td><b>${v.overnight ? 'since ' + esc(v.visit_date) : v.over_min + ' min'}</b><div class="muted small">hours ended ${esc(v.time_to)}</div></td>
        <td><button class="btn ghost sm" data-missing="${v.id}" data-name="${esc(v.name)}" data-card="${esc(v.card_no)}">Left with card</button></td>
      </tr>`).join('')}</table>` : '<div class="muted small">Nobody is overstaying.</div>';
  }

  function renderUnreturned(d) {
    const box = $('#unreturned'); if (!box) return;
    set('unretCount', d.unreturned.length);
    box.closest('.panel').classList.toggle('alert', d.unreturned.length > 0);
    box.innerHTML = d.unreturned.length ? `<table><thead><tr><th>Card</th><th>Vendor</th><th>Call</th><th>Date</th><th></th></tr></thead>
      ${d.unreturned.map(v => `<tr>
        <td><b style="font-size:16px">${esc(v.card_no)}</b></td>
        <td><b>${esc(v.name)}</b> <span class="vid">${esc(v.vid)}</span><div class="small">${esc(v.company)} · GP: ${esc(v.gp_emp_name)}</div></td>
        <td>${call(v)}</td>
        <td class="small">${esc(v.visit_date)}</td>
        <td><button class="btn green sm" data-recovered="${v.id}" data-card="${esc(v.card_no)}">Card recovered</button></td>
      </tr>`).join('')}</table>` : '<div class="muted small">All cards returned.</div>';
  }

  function renderCompanies(d) {
    const tb = $('#companies'); if (!tb) return;
    const pct = (n, l) => l ? Math.min(100, Math.round(n / l * 100)) : 0;
    tb.innerHTML = d.companies.length ? d.companies.map(c => `<tr>
      <td><b>${esc(c.name)}</b> ${c.full ? '<span class="tag bad">LIMIT REACHED</span>' : ''}</td>
      <td class="num">${c.today} / ${c.daily_limit || '∞'}</td>
      <td><div class="meter"><i class="${c.daily_limit && c.today >= c.daily_limit ? 'full' : ''}" style="width:${pct(c.today, c.daily_limit)}%"></i></div></td>
      <td class="num">${c.month} / ${c.monthly_limit || '∞'}</td>
      <td><div class="meter"><i class="${c.monthly_limit && c.month >= c.monthly_limit ? 'full' : ''}" style="width:${pct(c.month, c.monthly_limit)}%"></i></div></td>
      </tr>`).join('') : '<tr><td colspan="5" class="muted">No company limits set</td></tr>';
  }

  function renderFeed(d) {
    const el = $('#feed'); if (!el) return;
    el.innerHTML = d.feed.length ? d.feed.map(e => `<li><time>${hm(e.event_time)}</time>
      <span class="muted small">${esc(e.terminal_name)}</span>
      <span>${e.vname ? '<b>' + esc(e.vname) + '</b> ' : ''}${outcomeTag(e.outcome)}</span></li>`).join('')
      : '<li class="muted">No scans yet.</li>';
  }

  // ---------------------------------------------------------------- main render
  function render(d) {
    CONFIRM = d.checkout_confirm || 'button';
    set('s-checkins', d.stats.checkins); set('s-inside', d.stats.inside); set('s-overstay', d.stats.overstay);
    set('s-returned', d.stats.returned); set('clock', d.server_time);
    const so = $('#s-overstay'); if (so) so.closest('.stat').classList.toggle('red', d.stats.overstay > 0);
    set('waitCount', d.waiting.length); set('outCount', d.checkout.length); set('insideCount', d.onsite.length);
    renderTerminals(d); renderNotes(d); renderOnsite(d); renderOverstay(d); renderCompanies(d); renderFeed(d); renderUnreturned(d);

    const co = syncCards($('#checkout'), d.checkout, checkoutCard,
      'No one checking out.');
    co.forEach(([v, n]) => {
      if (!seenCheckout.has(v.id)) { seenCheckout.add(v.id); if (!first) beep(660, 250); }
      if (!first && !typing()) $('[data-retform] input', n)?.focus();
    });
    const wa = syncCards($('#waiting'), d.waiting, waitCard,
      'Nobody waiting.', updateBlocked);
    wa.forEach(([v, n]) => {
      if (!seenCheckin.has(v.id)) { seenCheckin.add(v.id); if (!first) beep(); }
      if (!first && !typing() && !v.blocked) $('input', n).focus();
    });
    first = false;
  }

  async function load() {
    try { render(await api('/api/desk')); }
    catch (e) { set('clock', 'offline'); }
  }

  // ---------------------------------------------------------------- actions
  document.addEventListener('click', async e => {
    const r = e.target.closest('[data-return]');
    if (r) {
      try { const x = await api(`/api/visits/${r.dataset.return}/return`, {}); toast(x.message); load(); }
      catch (err) { toast(err.message, 'err'); }
    }
    const st = e.target.closest('[data-stay]');
    if (st && confirm(`${st.dataset.name} is NOT leaving? The card and gate stay active.`)) {
      try { const x = await api(`/api/visits/${st.dataset.stay}/not-leaving`, {}); toast(x.message); load(); }
      catch (err) { toast(err.message, 'err'); }
    }
    const f = e.target.closest('[data-force]');
    if (f) {
      const reason = prompt(`FORCE check-out for ${f.dataset.name} without face scan.\nReason (recorded):`);
      if (reason) {
        try { const x = await api(`/api/visits/${f.dataset.force}/force-checkout`, {reason}); toast(x.message); load(); }
        catch (err) { toast(err.message, 'err'); }
      }
    }
    const m = e.target.closest('[data-missing]');
    if (m) {
      const note = prompt(`${m.dataset.name} has LEFT without returning card ${m.dataset.card}?\nNote (e.g. called vendor, will return tomorrow):`);
      if (note) {
        try { const x = await api(`/api/visits/${m.dataset.missing}/card-missing`, {note}); toast(x.message, 'warn'); load(); }
        catch (err) { toast(err.message, 'err'); }
      }
    }
    const rc = e.target.closest('[data-recovered]');
    if (rc && confirm(`Card ${rc.dataset.card} is back at the desk?`)) {
      try { const x = await api(`/api/visits/${rc.dataset.recovered}/card-recovered`, {how: 'returned at desk'}); toast(x.message); load(); }
      catch (err) { toast(err.message, 'err'); }
    }
    const a = e.target.closest('[data-ack]');
    if (a) { await api(`/api/notifications/${a.dataset.ack}/ack`, {}); load(); }
    const bell = e.target.closest('#bell');
    if (bell) $('#notes').classList.toggle('show');
    else if (!e.target.closest('#notes')) $('#notes')?.classList.remove('show');
  });

  document.addEventListener('submit', async e => {
    const f = e.target.closest('[data-retform]'); if (!f) return;
    e.preventDefault();
    const card = $('input', f).value.trim();
    if (!card) { toast('Type the card number written on the returned card', 'err'); return; }
    try { const x = await api(`/api/visits/${f.dataset.retform}/return`, {card_no: card}); toast(x.message); load(); }
    catch (err) { toast(err.message, 'err'); $('input', f).select(); }
  });

  const rf = $('#returnForm');
  if (rf) rf.onsubmit = async e => {
    e.preventDefault();
    const card = $('#returnCard').value.trim(); if (!card) return;
    try { const r = await api('/api/return-card', {card_no: card}); toast(r.message); $('#returnCard').value = ''; load(); }
    catch (err) { toast(err.message, 'err'); }
  };
  const mq = $('#mq');
  if (mq) VG.search(mq, $('#mresults'), {onCheckin: load});

  load(); setInterval(load, 3000);
})();
