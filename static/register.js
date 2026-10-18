// Register / renew page: contact number and "Vendor name / NID" searched together.
// Typing a contact number lists the names/NIDs registered on it under the name field, and vice versa.
(() => {
  const phone = VG.$('#lphone'), who = VG.$('#lwho'); if (!phone || !who) return;
  const phoneList = VG.$('#lphone-list'), whoList = VG.$('#lwho-list'), box = VG.$('#lresults');
  const {esc, img, api, toast, $$} = VG;
  let timer, seq = 0, last = null;

  function openList(list, input, items, render, pick) {
    if (!items.length) { closeList(list, input); return; }
    list.innerHTML = `<div class="ac-head">${list === whoList ? 'Registered on this contact number' : 'Contact numbers for this name / NID'}</div>`
      + items.map((it, i) => `<div class="ac-item" role="option" data-i="${i}">${render(it)}</div>`).join('');
    list.classList.add('show'); input.setAttribute('aria-expanded', 'true');
    $$('.ac-item', list).forEach(el => el.onmousedown = e => { e.preventDefault(); pick(items[+el.dataset.i]); });
  }
  function closeList(list, input) { list.classList.remove('show'); list.innerHTML = ''; input.setAttribute('aria-expanded', 'false'); }

  function renderResults(d) {
    const p = phone.value.trim(), w = who.value.trim();
    if (!p && !w) { box.innerHTML = ''; return; }
    let html = d.results.map(v => `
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
    const label = [p, w].filter(Boolean).join(' / ');
    html += `<div class="result newrow"><div class="grow">${d.results.length ? 'Not the right person?' : `<b>${esc(label)}</b> is not registered.`}</div>
      <a class="btn green" href="${esc(d.new_url)}">Register new vendor</a></div>`;
    box.innerHTML = html;
    $$('[data-ci]', box).forEach(b => b.onclick = async () => {
      if (await VG.manualCheckin(+b.dataset.ci, b.dataset.name)) location.href = '/desk';
    });
  }

  async function run(source) {
    const my = ++seq;
    const d = await api(`/api/vendors/lookup?phone=${encodeURIComponent(phone.value.trim())}&who=${encodeURIComponent(who.value.trim())}`);
    if (my !== seq) return;
    last = d;
    renderResults(d);
    // dropdown under the OTHER field, only while that field does not already hold one of the options
    if (source === 'phone') {
      const opts = d.name_options.filter(o => o.value && o.value !== who.value.trim());
      openList(whoList, who, opts,
        o => `<b>${esc(o.name || 'NID ' + o.nid)}</b> <span class="muted small">${[o.name && o.nid && 'NID ' + o.nid, o.company, 'ID ' + o.vid].filter(Boolean).map(esc).join(' · ')}</span>`,
        o => { who.value = o.value; closeList(whoList, who); run('pick'); });
      closeList(phoneList, phone);
    } else if (source === 'who') {
      const opts = d.phone_options.filter(o => o.value !== phone.value.trim());
      openList(phoneList, phone, opts,
        o => `<b>${esc(o.value)}</b> <span class="muted small">${[o.label, o.company, 'ID ' + o.vid].filter(Boolean).map(esc).join(' · ')}</span>`,
        o => { phone.value = o.value; closeList(phoneList, phone); run('pick'); });
      closeList(whoList, who);
    }
  }
  const later = src => { clearTimeout(timer); timer = setTimeout(() => run(src).catch(e => toast(e.message, 'err')), 250); };
  phone.addEventListener('input', () => later('phone'));
  who.addEventListener('input', () => later('who'));
  [[phone, phoneList], [who, whoList]].forEach(([inp, list]) => {
    inp.addEventListener('blur', () => setTimeout(() => closeList(list, inp), 150));
    inp.addEventListener('keydown', e => {
      const items = $$('.ac-item', list);
      const cur = items.findIndex(x => x.classList.contains('on'));
      if (e.key === 'Escape') closeList(list, inp);
      else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && items.length) {
        e.preventDefault();
        const n = (cur + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items.forEach(x => x.classList.remove('on')); items[n].classList.add('on');
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (cur >= 0) items[cur].dispatchEvent(new MouseEvent('mousedown'));
        else { clearTimeout(timer); run('enter'); }
      }
    });
  });
  // arrow keys in one field move through the dropdown shown under the other one
  phone.addEventListener('keydown', e => {
    if (whoList.classList.contains('show') && (e.key === 'ArrowDown')) { e.preventDefault(); who.focus(); }
  });
  who.addEventListener('keydown', e => {
    if (phoneList.classList.contains('show') && (e.key === 'ArrowDown')) { e.preventDefault(); phone.focus(); }
  });
  who.addEventListener('focus', () => { if (last && phone.value.trim() && !who.value.trim()) run('phone'); });
  phone.addEventListener('focus', () => { if (last && who.value.trim() && !phone.value.trim()) run('who'); });
  phone.focus();
})();
