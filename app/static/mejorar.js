/* «Mejorar foto»: copia ampliada, limpia y con las caras recuperadas, con IA local. Sirve para todos los modos
   (litofanía, bajorrelieve, collage, imanes...) porque el resultado es una imagen más de la lista.
   Usa $, $$, api, toast, store, current, loadImages y select de app.js. */
const Mejorar = (() => {
  const box = document.createElement("div");
  box.className = "fields mejorar";
  box.hidden = true;
  box.innerHTML = `
    <p class="hint">Crea una copia mejorada de la foto abierta; la original no se toca. Útil con fotos pequeñas, borrosas, antiguas o de WhatsApp.</p>
    <label class="fsel" title="Ampliar también limpia el ruido y los bloques de JPEG"><span>Ampliar</span>
      <select id="m_escala" aria-label="Ampliar o limpiar">
        <option value="2">×2 y limpiar</option>
        <option value="4">×4 y limpiar</option>
        <option value="1">Solo limpiar</option>
        <option value="0">Solo caras</option>
      </select></label>
    <label class="check"><input id="m_caras" type="checkbox" checked> Recuperar caras</label>
    <label class="slider" data-m-fuerza><span>Fuerza en caras</span><output data-for="m_fuerza"></output>
      <input id="m_fuerza" type="range" min="0.1" max="1" step="0.05" value="0.7"></label>
    <p class="hint" data-m-fuerza>Menos fuerza conserva más el parecido; más fuerza da más nitidez.</p>
    <div class="maskbox" id="m_modelos"></div>
    <button id="m_go" class="btn primary" type="button">Crear copia mejorada</button>
    <p class="hint" id="m_info"></p>`;
  const head = document.createElement("button");
  head.type = "button";
  head.className = "btn small";
  head.id = "btnMejorar";
  head.title = "Ampliar, limpiar y recuperar caras con IA local";
  head.setAttribute("aria-pressed", "false");
  head.textContent = "✨ Mejorar";
  $("#images").after(box);
  $("#images").previousElementSibling.append(head);

  let modelos = null, poll = null, busy = false;
  const FIELDS = ["m_escala", "m_caras", "m_fuerza"];
  const saved = store.get("mejorar") || {};
  for (const id of FIELDS) if (id in saved) { const e = $(`#${id}`); if (e.type === "checkbox") e.checked = !!saved[id]; else e.value = saved[id]; }
  const params = () => ({ escala: Number($("#m_escala").value), caras: $("#m_caras").checked, fuerza: Number($("#m_fuerza").value) });
  const needed = () => { const p = params(); return [...(p.escala ? ["esrgan"] : []), ...(p.caras ? ["yunet", "gfpgan"] : [])]; };

  function refresh() {
    const p = params();
    $$("[data-m-fuerza]").forEach((e) => (e.hidden = !p.caras));
    $("output[data-for='m_fuerza']").textContent = p.fuerza.toFixed(2);
    store.set("mejorar", { m_escala: $("#m_escala").value, m_caras: p.caras, m_fuerza: p.fuerza });
    drawModels();
  }

  async function loadModels() {
    try { modelos = await (await api("GET", "/api/mejorar/modelos")).json(); } catch { return; }
    drawModels();
    clearTimeout(poll);
    if (modelos.modelos.some((m) => m.descargando)) poll = setTimeout(loadModels, 1500);
  }

  function drawModels() {
    const mb = $("#m_modelos");
    const go = $("#m_go");
    if (!modelos) { go.disabled = true; return; }
    mb.innerHTML = "";
    if (!modelos.ort) { mb.innerHTML = '<p class="hint">Falta onnxruntime: cierra la app y ábrela otra vez con iniciar.bat.</p>'; go.disabled = true; return; }
    const need = needed();
    for (const m of modelos.modelos.filter((m) => need.includes(m.clave))) {
      const row = document.createElement("div");
      row.className = "modelrow";
      const label = document.createElement("span");
      label.textContent = `${m.nombre} · ${m.mb} MB`;
      row.append(label);
      if (m.instalado) { const ok = document.createElement("b"); ok.textContent = "✓ instalado"; row.append(ok); }
      else if (m.descargando) { const b = document.createElement("b"); b.textContent = `descargando ${m.total ? Math.round((100 * m.hecho) / m.total) : 0} %`; row.append(b); }
      else {
        const b = document.createElement("button");
        b.type = "button"; b.className = "btn small"; b.textContent = "Descargar"; b.title = `Licencia: ${m.licencia}`;
        b.addEventListener("click", async () => { try { await api("POST", `/api/modelos/${m.clave}/instalar`); loadModels(); } catch (e) { toast(e.message, "err"); } });
        row.append(b);
        if (m.error) { const er = document.createElement("small"); er.textContent = m.error; row.append(er); }
      }
      mb.append(row);
    }
    const ready = need.length > 0 && need.every((k) => modelos.modelos.find((m) => m.clave === k)?.instalado);
    go.disabled = busy || !current || !ready;
    go.title = !current ? "Abre antes una foto" : ready ? "" : "Descarga antes los modelos de arriba (una sola vez, sin internet después)";
  }

  async function run() {
    if (!current || busy) return;
    busy = true;
    drawModels();
    const go = $("#m_go"), txt = go.textContent;
    go.textContent = "Mejorando…";
    $("#m_info").textContent = "Con la gráfica tarda unos segundos; con el procesador, hasta un par de minutos.";
    try {
      const r = await (await api("POST", `/api/imagenes/${current.id}/mejorar`, params())).json();
      await loadImages();
      select(r);
      const info = `${r.mejora.join(", ")} · ${r.ancho} × ${r.alto} px · ${r.segundos} s en ${r.dispositivo}`;
      $("#m_info").textContent = info;
      toast(`Lista «${r.nombre}»: ${info}.`, "ok");
    } catch (e) { $("#m_info").textContent = ""; toast(e.message, "err"); }
    finally { busy = false; go.textContent = txt; drawModels(); }
  }

  head.addEventListener("click", () => {
    box.hidden = !box.hidden;
    head.setAttribute("aria-pressed", String(!box.hidden));
    if (!box.hidden) loadModels();
  });
  FIELDS.forEach((id) => $(`#${id}`).addEventListener("input", refresh));
  $("#m_go").addEventListener("click", run);
  refresh();
  return { onSelect: drawModels };
})();
window.Mejorar = Mejorar;
