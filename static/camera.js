// Registration form: device camera capture (+ file upload for admins), quick validity buttons.
(() => {
  const {$, toast} = VG;
  const form = $('#vform'); if (!form) return;
  const video = $('#video'), preview = $('#preview'), hint = $('#camhint'), guide = $('#guide'),
        snap = $('#snap'), retake = $('#retake'), start = $('#startCam'), data = $('#photo_data'),
        sel = $('#camSelect'), file = $('#file');
  let stream = null;

  const show = (el, on) => { if (el) el.style.display = on ? '' : 'none'; };

  async function startCamera(deviceId) {
    if (!navigator.mediaDevices?.getUserMedia) {
      toast('The browser blocks the camera here. Open the app with https:// (see the setup guide).', 'err');
      return;
    }
    stopCamera();
    try {
      stream = await navigator.mediaDevices.getUserMedia({video: deviceId ? {deviceId: {exact: deviceId}}
        : {width: {ideal: 1280}, height: {ideal: 720}, facingMode: 'user'}, audio: false});
      video.srcObject = stream;
      show(video, true); show(guide, true); show(preview, false); show(hint, false);
      show(snap, true); show(retake, false); show(start, false);
      const cams = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput');
      if (sel && cams.length > 1 && !sel.options.length) {
        sel.innerHTML = cams.map((c, i) => `<option value="${c.deviceId}">${VG.esc(c.label || 'Camera ' + (i + 1))}</option>`).join('');
        show(sel, true);
      }
    } catch (e) {
      toast('Could not start the camera: ' + e.message + '. Allow camera access in the browser.', 'err');
      show(start, true);
    }
  }
  function stopCamera() { if (stream) stream.getTracks().forEach(t => t.stop()); stream = null; }

  if (start) start.onclick = () => startCamera();
  const tc = $('#termCap');
  if (tc) tc.onclick = async () => {
    const label = tc.textContent;
    tc.disabled = true; stopCamera();
    tc.textContent = 'Look at the terminal now…';
    show(video, false); show(guide, false); show(snap, false); show(retake, false); show(preview, false);
    if (hint) { hint.textContent = 'Ask the vendor to look straight at the terminal'; show(hint, true); }
    try {
      const r = await VG.api('/api/capture-face', {});
      data.value = r.photo; preview.src = r.photo; show(preview, true); show(hint, false);
      if (file) file.value = '';
      toast('Photo taken on ' + r.terminal);
    } catch (e) {
      toast(e.message, 'err');
      if (hint) hint.textContent = 'No photo - try again';
      if (preview.getAttribute('src')) show(preview, true);
    } finally { tc.disabled = false; tc.textContent = label; }
  };
  if (sel) sel.onchange = () => startCamera(sel.value);
  if (snap) snap.onclick = () => {
    const w = video.videoWidth, h = video.videoHeight;
    if (!w) return;
    const cw = Math.min(w, Math.round(h * 3 / 4));
    const c = document.createElement('canvas'); c.width = cw; c.height = h;
    c.getContext('2d').drawImage(video, (w - cw) / 2, 0, cw, h, 0, 0, cw, h);
    data.value = c.toDataURL('image/jpeg', .92);
    preview.src = data.value; show(preview, true); show(video, false); show(guide, false);
    show(snap, false); show(retake, true);
    stopCamera();
    if (file) file.value = '';
  };
  if (retake) retake.onclick = () => startCamera(sel?.value);
  if (file) file.onchange = e => {
    const f = e.target.files[0]; if (!f) return;
    data.value = ''; stopCamera();
    preview.src = URL.createObjectURL(f); show(preview, true); show(video, false); show(guide, false); show(hint, false);
    show(snap, false); show(start, true);
  };

  document.querySelectorAll('[data-m]').forEach(a => a.onclick = e => {
    e.preventDefault();
    const today = form.valid_from.dataset.today || new Date().toISOString().slice(0, 10);
    const from = form.valid_from.value && form.valid_from.value > today ? form.valid_from.value : today;
    const d = new Date(from + 'T00:00:00');
    if (a.dataset.m === '0') d.setDate(d.getDate());
    else { d.setMonth(d.getMonth() + +a.dataset.m); d.setDate(d.getDate() - 1); }
    const p = n => String(n).padStart(2, '0');
    form.valid_to.value = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  });

  form.addEventListener('submit', e => {
    if (form.dataset.needPhoto === '1' && !data.value && !(file && file.files.length)) {
      e.preventDefault(); toast('Take the vendor\'s photo with the camera first.', 'err');
    }
  });

  if (form.dataset.autostart === '1') startCamera();
})();
