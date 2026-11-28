/* Elegir el motivo con clics (SAM 2.1): clic = conservar, clic derecho o Mayús+clic = quitar.
   La silueta se guarda en el servidor y el bajorrelieve la usa con «Quitar el fondo: elegido con clics».
   Usa $, api, toast y current de app.js. */
const Seleccion = (() => {
  const dlg = document.createElement("div");
  dlg.id = "selDlg";
  dlg.hidden = true;
  dlg.setAttribute("role", "dialog");
  dlg.setAttribute("aria-modal", "true");
  dlg.setAttribute("aria-label", "Elegir el motivo con clics");
  dlg.innerHTML = `
    <div class="selbar">
      <b>Elegir el motivo</b>
      <span class="hint">Clic: <i class="dot si"></i> conservar · Clic derecho o Mayús+clic: <i class="dot no"></i> quitar</span>
      <span class="spacer"></span>
      <span id="selInfo" class="hint"></span>
      <button id="selUndo" class="btn small" type="button">Deshacer</button>
      <button id="selClear" class="btn small" type="button">Borrar</button>
      <button id="selDone" class="btn small primary" type="button">Listo</button>
    </div>
    <div class="selstage"><div class="selwrap"><img id="selImg" alt=""><canvas id="selCanvas"></canvas></div></div>`;
  document.body.append(dlg);

  const img = $("#selImg"), cv = $("#selCanvas");
  let points = [], mask = null, busy = false, pending = false, id = null;

  function draw() {
    const w = img.clientWidth, h = img.clientHeight;
    if (!w || !h) return;
    cv.width = w * devicePixelRatio; cv.height = h * devicePixelRatio;
    cv.style.width = `${w}px`; cv.style.height = `${h}px`;
    const g = cv.getContext("2d");
    g.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
    g.clearRect(0, 0, w, h);
    if (mask) {
      const off = document.createElement("canvas");
      off.width = Math.round(w); off.height = Math.round(h);
      const o = off.getContext("2d");
      o.drawImage(mask, 0, 0, off.width, off.height);
      const d = o.getImageData(0, 0, off.width, off.height), px = d.data;
      for (let i = 0; i < px.length; i += 4) {
        const keep = px[i] >= 128;
        px[i] = 8; px[i + 1] = 8; px[i + 2] = 12; px[i + 3] = keep ? 0 : 215;   // lo que se quita, oscurecido
      }
      o.putImageData(d, 0, 0);
      g.drawImage(off, 0, 0, w, h);
    }
    for (const [x, y, s] of points) {
      g.beginPath();
      g.arc(x * w, y * h, 6, 0, 2 * Math.PI);
      g.fillStyle = s ? "#22c55e" : "#ef4444";
      g.fill();
      g.lineWidth = 2; g.strokeStyle = "#fff"; g.stroke();
    }
    $("#selUndo").disabled = !points.length;
    $("#selClear").disabled = !points.length;
  }

  function loadMask(url) {
    if (!url) { mask = null; draw(); return; }
    const m = new Image();
    m.onload = () => { mask = m; draw(); };
    m.src = url;
  }

  async function update() {
    if (busy) { pending = true; return; }
    if (!points.length) {
      mask = null; draw();
      try { await api("DELETE", `/api/siluetas/${id}`); } catch { /* nada que borrar */ }
      $("#selInfo").textContent = "";
      return;
    }
    busy = true;
    $("#selInfo").textContent = "Calculando…";
    try {
      const r = await (await api("POST", `/api/siluetas/${id}`, { puntos: points })).json();
      loadMask(r.png);
      $("#selInfo").textContent = `${Math.round(r.cobertura * 100)} % de la foto · ${r.segundos} s en ${r.dispositivo}`;
    } catch (e) { $("#selInfo").textContent = ""; toast(e.message, "err"); }
    finally {
      busy = false;
      if (pending) { pending = false; update(); }
    }
  }

  function click(e, keep) {
    e.preventDefault();
    const r = cv.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
    if (x < 0 || y < 0 || x > 1 || y > 1) return;
    points.push([Math.round(x * 10000) / 10000, Math.round(y * 10000) / 10000, keep && !e.shiftKey ? 1 : 0]);
    draw();
    update();
  }

  async function open() {
    if (!current) { toast("Abre antes una foto.", "err"); return; }
    id = current.id;
    points = []; mask = null;
    $("#selInfo").textContent = "";
    dlg.hidden = false;
    img.onload = draw;
    img.src = `/api/imagenes/${id}/archivo`;
    try {
      const s = await (await api("GET", `/api/siluetas/${id}`)).json();
      points = s.puntos || [];
      loadMask(s.png);
      if (!points.length) $("#selInfo").textContent = "Haz clic en lo que quieres conservar. La primera vez tarda unos segundos.";
    } catch { /* sin silueta todavía */ }
  }

  function close() {
    dlg.hidden = true;
    if (points.length) {
      const sel = $("#r_fondo");
      sel.value = "silueta";
      sel.dispatchEvent(new Event("input", { bubbles: true }));
      toast("Silueta guardada: el bajorrelieve quitará el fondo con tu selección.", "ok");
    }
  }

  cv.addEventListener("click", (e) => click(e, true));
  cv.addEventListener("contextmenu", (e) => click(e, false));
  $("#selUndo").addEventListener("click", () => { points.pop(); draw(); update(); });
  $("#selClear").addEventListener("click", () => { points = []; update(); });
  $("#selDone").addEventListener("click", close);
  addEventListener("keydown", (e) => { if (!dlg.hidden && e.key === "Escape") close(); });
  addEventListener("resize", () => { if (!dlg.hidden) draw(); });
  $("#r_pick").addEventListener("click", open);
  return { open };
})();
window.Seleccion = Seleccion;
