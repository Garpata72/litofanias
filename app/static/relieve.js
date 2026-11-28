/* Bajorrelieves: moneda o medallón a partir de la foto abierta. Usa $, $$, api, toast, store, current y crop de app.js. */
const Relieve = (() => {
  const FIELDS = ["r_metodo", "r_fondo", "r_forma", "r_ancho", "r_alto", "r_base", "r_relieve", "r_aro", "r_campo", "r_compresion", "r_textura", "r_nitidez", "r_volumen",
    "r_zoom", "r_cx", "r_cy", "r_colgar", "r_colgar_ancho", "r_colgar_agujero", "r_resolucion"];
  let on = false, models = null, poll = null;

  const read = (id) => { const e = $(`#${id}`); return e.type === "checkbox" ? e.checked : e.type === "range" || e.type === "number" ? Number(e.value) : e.value; };
  const save = () => store.set("relieve3", Object.fromEntries(FIELDS.map((id) => [id, read(id)])));
  function restore() {
    const saved = store.get("relieve3") || {};
    for (const id of FIELDS) if (id in saved) { const e = $(`#${id}`); if (e.type === "checkbox") e.checked = !!saved[id]; else e.value = saved[id]; }
  }

  function refresh() {
    $("[data-r-alto]").hidden = $("#r_forma").value === "circulo";
    $$("[data-r-hang]").forEach((e) => (e.hidden = !$("#r_colgar").checked));
    $$("output[data-for^='r_']").forEach((o) => (o.textContent = Number($(`#${o.dataset.for}`).value).toFixed(2)));
  }

  /* ───────── Encuadre ─────────
     La vista «Encuadre» muestra la pieza con su forma y la foto colocada como la recorta el servidor
     (relief.frame: giro, recorte y luego crop_window; con zoom < 1 la foto queda entera dentro de la pieza y el
     resto es campo liso).
     Se arrastra para mover la foto, la rueda o los botones − + acercan y el doble clic la centra. */
  const FRAME_MAX = 560, ZMIN = 0.25, ZMAX = 6;
  const aspect = () => (read("r_forma") === "circulo" ? 1 : Math.max(1, read("r_ancho")) / Math.max(1, read("r_alto")));
  function window_() {   // trozo de la foto (en píxeles de src) que ocupa la pieza, como relief.frame
    const W = src.width, H = src.height, a = aspect(), z = Math.max(ZMIN, read("r_zoom"));
    const fit = (c, n, size) => (size <= n ? Math.min(Math.max(c, 0), n - size) : Math.min(Math.max(c, n - size), 0));
    let w, h;
    if (W / H > a) { h = H / z; w = h * a; } else { w = W / z; h = w / a; }
    return { x: fit(read("r_cx") * W - w / 2, W, w), y: fit(read("r_cy") * H - h / 2, H, h), w, h };
  }
  function shieldMask(rows, cols) {   // como medal.shield_mask
    const m = new Uint8Array(rows * cols), k = 1.5;
    for (let i = 0; i < rows; i++) {
      const v = 1 - (2 * i) / (rows - 1), t = Math.min(1, Math.max(0, (0.15 - v) / 1.15)), half = (1 - t ** k) ** (1 / k);
      for (let j = 0; j < cols; j++) {
        const u = (2 * j) / (cols - 1) - 1;
        m[i * cols + j] = Math.abs(u) <= half && v <= 1 - 0.06 * Math.abs(u) ** 3 ? 1 : 0;
      }
    }
    return m;
  }
  let overlayKey = "", overlay = null;
  function shapeOverlay(w, h) {   // forma de la pieza: fuera oscuro, contorno ámbar y el reborde marcado
    const forma = read("r_forma"), aro = read("r_aro");
    const key = [forma, w, h, aro, read("r_ancho")].join("|");
    if (key === overlayKey) return overlay;
    const mask = forma === "escudo" ? shieldMask(h, w) : contourMask(h, w, { contorno: forma });
    const pxmm = w / Math.max(1, read("r_ancho"));
    const edge = erode(mask, h, w, 2);
    const rim = aro > 0 ? erode(mask, h, w, Math.max(1, Math.round(aro * pxmm))) : edge;
    const img = new ImageData(w, h);
    for (let j = 0; j < mask.length; j++) {
      const i = 4 * j;
      if (!mask[j]) { img.data[i] = 14; img.data[i + 1] = 17; img.data[i + 2] = 22; img.data[i + 3] = 215; }
      else if (!edge[j]) { img.data[i] = 251; img.data[i + 1] = 191; img.data[i + 2] = 36; img.data[i + 3] = 255; }
      else if (!rim[j]) { img.data[i] = 251; img.data[i + 1] = 191; img.data[i + 2] = 36; img.data[i + 3] = 110; }
    }
    const c = document.createElement("canvas");
    c.width = w; c.height = h;
    c.getContext("2d").putImageData(img, 0, 0);
    overlayKey = key; overlay = c;
    return c;
  }
  let geom = { w: 1, total: 1 };
  function drawFrame() {
    if (!on || !src.width) return false;
    const win = window_(), a = aspect();
    const w = a >= 1 ? FRAME_MAX : Math.round(FRAME_MAX * a), h = a >= 1 ? Math.round(FRAME_MAX / a) : FRAME_MAX;
    const M = Math.round(0.2 * Math.max(w, h));
    const cv = $("#cvFrame");
    cv.classList.add("movable");
    $("#capFrame").textContent = "Encuadre";
    cv.title = "Arrastra la foto para moverla, rueda del ratón para el zoom, doble clic para centrarla";
    cv.width = w + 2 * M;
    cv.height = h + 2 * M;
    geom = { w, total: w + 2 * M };
    const ctx = cv.getContext("2d");
    ctx.fillStyle = "#0e1116";
    ctx.fillRect(0, 0, cv.width, cv.height);
    ctx.fillStyle = "#3a3f47";                       // campo liso, donde no llega la foto (zoom < 100 %)
    ctx.fillRect(M, M, w, h);
    const k = w / win.w;
    ctx.drawImage(src, M - win.x * k, M - win.y * k, src.width * k, src.height * k);
    ctx.fillStyle = "rgba(14, 17, 22, 0.7)";       // la foto que se queda fuera, atenuada
    ctx.fillRect(0, 0, cv.width, M);
    ctx.fillRect(0, M + h, cv.width, M);
    ctx.fillRect(0, M, M, h);
    ctx.fillRect(M + w, M, M, h);
    ctx.drawImage(shapeOverlay(w, h), M, M);
    if (read("r_colgar")) {                          // la pestaña para colgar, encima de la pieza
      const pxmm = w / Math.max(1, read("r_ancho")), R = (read("r_colgar_ancho") / 2) * pxmm, r = (read("r_colgar_agujero") / 2) * pxmm;
      ctx.strokeStyle = "rgba(251, 191, 36, 0.8)";
      ctx.setLineDash([6, 4]);
      ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.arc(M + w / 2, M - R, R, 0, 2 * Math.PI); ctx.stroke();
      ctx.beginPath(); ctx.arc(M + w / 2, M - R, r, 0, 2 * Math.PI); ctx.stroke();
      ctx.setLineDash([]);
    }
    $("#rZoomLabel").textContent = `${Math.round(read("r_zoom") * 100)} %`;
    return true;
  }
  function setFrame(f, persist = true) {   // cambia zoom y centro, ajustando el centro para que la foto cubra la pieza
    const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
    if ("zoom" in f) $("#r_zoom").value = clamp(f.zoom, ZMIN, ZMAX);
    if ("cx" in f) $("#r_cx").value = f.cx;
    if ("cy" in f) $("#r_cy").value = f.cy;
    if (src.width) {
      const win = window_();
      $("#r_cx").value = clamp((win.x + win.w / 2) / src.width, 0, 1);
      $("#r_cy").value = clamp((win.y + win.h / 2) / src.height, 0, 1);
    }
    refresh();
    if (persist) save();
    queueDraw();
  }
  let drag = null;
  const cv = $("#cvFrame");
  cv.addEventListener("pointerdown", (e) => {
    if (!on || !current || cropMode) return;
    drag = { x: e.clientX, y: e.clientY, cx: read("r_cx"), cy: read("r_cy") };
    cv.setPointerCapture(e.pointerId);
  });
  cv.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const k = window_().w / (cv.clientWidth * geom.w / geom.total);   // píxeles de foto por píxel de pantalla
    setFrame({ cx: drag.cx - ((e.clientX - drag.x) * k) / src.width, cy: drag.cy - ((e.clientY - drag.y) * k) / src.height }, false);
  });
  const endDrag = () => { if (drag) { drag = null; save(); } };
  cv.addEventListener("pointerup", endDrag);
  cv.addEventListener("pointercancel", endDrag);
  cv.addEventListener("wheel", (e) => {
    if (!on || !current || cropMode) return;
    e.preventDefault();
    setFrame({ zoom: read("r_zoom") * Math.exp(-e.deltaY * 0.0015) });
  }, { passive: false });
  $("#rZoomIn").addEventListener("click", () => current && setFrame({ zoom: read("r_zoom") * 1.15 }));
  $("#rZoomOut").addEventListener("click", () => current && setFrame({ zoom: read("r_zoom") / 1.15 }));

  function setMode(relief) {
    on = relief;
    document.body.classList.toggle("modo-relieve", on);
    $("#modeLito").setAttribute("aria-pressed", String(!on));
    $("#modeRelieve").setAttribute("aria-pressed", String(on));
    $("#btnStl").hidden = on;
    $("#btnRelieve").hidden = !on;
    $("#btnRelieve").disabled = !current;
    store.set("modo", on ? "relieve" : "lito");
    if (on) loadModels();
    if (typeof queueDraw === "function") queueDraw();
  }

  /* ───────── Modelos de IA ───────── */
  const mb = (n) => (n / 1048576).toLocaleString("es-ES", { maximumFractionDigits: 0 });
  async function loadModels() {
    try { models = await (await api("GET", "/api/modelos")).json(); } catch (e) { return; }
    drawModels();
    clearTimeout(poll);
    if (models.modelos.some((m) => m.descargando)) poll = setTimeout(loadModels, 1500);
  }
  function drawModels() {
    const box = $("#modelBox");
    if (!models.ort) { box.innerHTML = '<p class="hint">Falta onnxruntime: cierra la app y vuelve a abrirla con iniciar.bat para instalarlo. Mientras, solo funciona «Sin IA».</p>'; return; }
    box.innerHTML = "";
    const mg = document.createElement("div");
    mg.className = "modelrow";
    mg.innerHTML = `<span>Marigold · 2,6 GB (necesita PyTorch)</span>${models.marigold ? "<b>✓ instalado</b>" : "<small>Ejecuta instalar_marigold.bat una vez</small>"}`;
    box.append(mg);
    for (const m of models.modelos) {
      const row = document.createElement("div");
      row.className = "modelrow";
      const label = document.createElement("span");
      label.textContent = `${m.nombre} · ${m.mb} MB`;
      row.append(label);
      if (m.instalado) { const ok = document.createElement("b"); ok.textContent = "✓ instalado"; row.append(ok); }
      else if (m.descargando) { const pc = m.total ? Math.round((100 * m.hecho) / m.total) : 0; const b = document.createElement("b"); b.textContent = `descargando ${pc} % (${mb(m.hecho)} MB)`; row.append(b); }
      else {
        const b = document.createElement("button");
        b.type = "button"; b.className = "btn small"; b.textContent = "Descargar";
        b.title = m.licencia;
        b.addEventListener("click", async () => {
          try { await api("POST", `/api/modelos/${m.clave}/instalar`); loadModels(); } catch (e) { toast(e.message, "err"); }
        });
        row.append(b);
        if (m.error) { const er = document.createElement("small"); er.textContent = m.error; row.append(er); }
      }
      box.append(row);
    }
    const hint = document.createElement("p");
    hint.className = "hint";
    hint.textContent = "Se descargan una sola vez; después todo funciona sin internet. El grande es para uso personal (CC-BY-NC).";
    box.append(hint);
    const sel = $("#r_metodo");
    const have = (k) => (k === "marigold" ? models.marigold : models.modelos.find((m) => m.clave === k)?.instalado);
    if (!store.get("relieve3")?.r_metodo) sel.value = models.predeterminado;
    else if (models.marigold && !store.get("relieve3").marigold_visto) { sel.value = "marigold"; store.set("relieve3", { ...store.get("relieve3"), r_metodo: "marigold", marigold_visto: true }); }
    if (sel.value !== "sin-ia" && !have(sel.value)) sel.title = "Este modelo aún no está descargado";
    else sel.title = "";
  }

  /* ───────── Generar ───────── */
  async function generate() {
    if (!current) return;
    const btn = $("#btnRelieve");
    btn.disabled = true; btn.classList.add("busy");
    const label = btn.lastChild.textContent;
    btn.lastChild.textContent = " Calculando relieve…";
    const circle = read("r_forma") === "circulo";
    try {
      const info = await (await api("POST", "/api/bajorrelieves", {
        imagen_id: current.id, metodo: read("r_metodo"), fondo: read("r_fondo"), forma: read("r_forma"),
        ancho: read("r_ancho"), alto: circle ? read("r_ancho") : read("r_alto"), base: read("r_base"), relieve: read("r_relieve"),
        aro: read("r_aro"), campo: read("r_campo"), compresion: read("r_compresion"), textura: read("r_textura"), nitidez: read("r_nitidez"), volumen: read("r_volumen"),
        girar: crop.rot, recorte: fullCrop() ? null : [crop.x, crop.y, crop.w, crop.h], zoom: read("r_zoom"), centro_x: read("r_cx"), centro_y: read("r_cy"),
        colgar: read("r_colgar"), colgar_ancho: read("r_colgar_ancho"), colgar_agujero: read("r_colgar_agujero"), resolucion: read("r_resolucion"),
      })).json();
      $("#imgLuz").src = info.luz;
      $("#imgProf").src = info.profundidad;
      const [w, h, d] = info.medidas_mm.map((n) => n.toLocaleString("es-ES", { maximumFractionDigits: 1 }));
      $("#summary").textContent = [info.nota, `${info.dispositivo}, ${info.segundos} s`].filter(Boolean).join(" · ");
      window.Visor.open({
        url: info.vista, name: current.nombre, mode: "relief",
        details: `${w} × ${h} × ${d} mm · ${info.triangulos.toLocaleString("es-ES")} triángulos · unos ${info.gramos} g de PLA`,
        download: info.stl, download3mf: info.tresmf, settings: info.ajustes, tMax: info.medidas_mm[2],
      });
    } catch (e) { toast(e.message, "err"); }
    finally { btn.lastChild.textContent = label; btn.classList.remove("busy"); btn.disabled = !current; }
  }

  function init() {
    restore();
    refresh();
    for (const id of FIELDS) $(`#${id}`).addEventListener("input", () => { refresh(); save(); queueDraw(); });
    $("#modeLito").addEventListener("click", () => setMode(false));
    $("#modeRelieve").addEventListener("click", () => setMode(true));
    $("#btnRelieve").addEventListener("click", generate);
    setMode(store.get("modo") === "relieve");
  }
  init();

  return { on: () => on, drawFrame, resetFrame: () => setFrame({ zoom: 1, cx: 0.5, cy: 0.5 }), onSelect() { $("#btnRelieve").disabled = !current; $("#imgLuz").removeAttribute("src"); $("#imgProf").removeAttribute("src"); } };
})();
window.Relieve = Relieve;
