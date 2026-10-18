// Vendor form: location -> floor chips, "at least 2 of 4" vendor details, responsible vendor rules.
(() => {
  const form = document.getElementById('vform'); if (!form) return;
  const locSel = document.getElementById('locsel'), chips = document.getElementById('floorchips');
  const floorField = document.getElementById('floorfield');
  const floorsBy = JSON.parse(locSel.dataset.floors || '{}');
  const ALL = 'All Floors';
  let selected = new Set((chips.dataset.selected || '').split('|').filter(Boolean));

  function renderFloors() {
    const list = floorsBy[locSel.value] || [];
    floorField.style.display = list.length ? '' : 'none';
    const all = selected.has(ALL);
    chips.innerHTML = `<label class="chip chip-all"><input type="checkbox" name="floors" value="${ALL}" ${all ? 'checked' : ''}><span>${ALL}</span></label>`
      + list.map(f => `<label class="chip${all ? ' covered' : ''}"><input type="checkbox" name="floors" value="${VG.esc(f)}" ${!all && selected.has(f) ? 'checked' : ''} ${all ? 'disabled' : ''}><span>${VG.esc(f)}</span></label>`).join('');
  }
  chips.addEventListener('change', e => {
    const i = e.target; if (i.name !== 'floors') return;
    if (i.value === ALL) { selected = i.checked ? new Set([ALL]) : new Set(); renderFloors(); return; }
    i.checked ? selected.add(i.value) : selected.delete(i.value);
  });
  locSel.addEventListener('change', renderFloors);
  renderFloors();

  // vendor details: at least two of name, company, contact, NID
  const min2 = [...form.querySelectorAll('[data-min2]')], min2Msg = document.getElementById('min2');
  const filled = () => min2.filter(i => i.value.trim()).length;
  const showMin2 = () => { min2Msg.classList.toggle('bad', filled() < 2); min2Msg.textContent = `${filled()} of 4 · at least 2`; };
  min2.forEach(i => i.addEventListener('input', showMin2)); min2.forEach(i => i.addEventListener('change', showMin2));
  showMin2();

  // responsible vendor: required when the vendor has no company, all-or-nothing otherwise
  const company = form.company_id, resp = [form.resp_name, form.resp_phone, form.resp_company_id];
  const note = document.getElementById('respnote');
  function respRules() {
    const need = !company.value || resp.some(i => i.value.trim());
    resp.forEach(i => i.required = need);
    note.textContent = !company.value ? 'required - no company above' : (need ? 'name, contact and company' : 'if brought by another vendor');
    document.getElementById('respfs').classList.toggle('need', !company.value);
  }
  company.addEventListener('change', respRules); resp.forEach(i => i.addEventListener('input', respRules));
  resp.forEach(i => i.addEventListener('change', respRules));
  respRules();

  // validity: nothing before today; 'Valid to' never before 'Valid from'
  const vf = form.valid_from, vt = form.valid_to, today = vf.dataset.today;
  vf.addEventListener('change', () => {
    vt.min = vf.value && vf.value > today ? vf.value : today;
    if (vt.value && vt.value < vt.min) vt.value = vt.min;
  });

  form.nid.addEventListener('blur', () => { form.nid.value = form.nid.value.replace(/[^0-9]/g, ''); });

  form.addEventListener('submit', e => {
    if (filled() < 2) {
      e.preventDefault(); showMin2(); min2[0].focus();
      VG.toast('Vendor details: fill at least two of Name, Company, Contact number and NID', 'err'); return;
    }
    if (floorField.style.display !== 'none' && !chips.querySelector('input:checked')) {
      e.preventDefault(); floorField.scrollIntoView({block: 'center'});
      VG.toast('Choose at least one floor', 'err');
    }
  }, true);
})();
