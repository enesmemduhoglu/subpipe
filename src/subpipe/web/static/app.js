"use strict";

// ---------------------------------------------------------------- yardımcılar
const $ = (id) => document.getElementById(id);
let ME = { chunk_bytes: 16 * 1024 * 1024 };

class ApiError extends Error {
  constructor(status, detail) {
    const msg = typeof detail === "string" ? detail : (detail && detail.message) || `HTTP ${status}`;
    super(msg);
    this.status = status;
    this.detail = detail;
  }
}

async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(path, { credentials: "same-origin", ...opts });
  } catch (e) {
    throw new ApiError(0, "Sunucuya ulaşılamadı. Bağlantını kontrol et.");
  }
  // Access oturumu düştüyse Cloudflare giriş sayfasına yönlendirir
  if (res.redirected || (res.headers.get("content-type") || "").includes("text/html")) {
    throw new ApiError(401, "Oturumun sona ermiş. Sayfayı yenileyip tekrar giriş yap.");
  }
  let body = null;
  try { body = await res.json(); } catch (_) { /* boş gövde */ }
  if (!res.ok) throw new ApiError(res.status, body && body.detail !== undefined ? body.detail : body);
  return body;
}

const json = (method, data) => ({
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
});

function mb(n) { return (n / (1024 * 1024)).toFixed(n > 100 * 1024 * 1024 ? 0 : 1) + " MB"; }
function tc(s) {
  const m = Math.floor(s / 60), r = s - m * 60;
  return `${m}:${r.toFixed(1).padStart(4, "0")}`;
}
function ago(ts) {
  const d = (Date.now() / 1000 - ts);
  if (d < 60) return "az önce";
  if (d < 3600) return `${Math.floor(d / 60)} dk önce`;
  if (d < 86400) return `${Math.floor(d / 3600)} sa önce`;
  return new Date(ts * 1000).toLocaleDateString("tr-TR", { day: "numeric", month: "short" });
}

const STAGES = {
  audio: "Ses çıkarılıyor",
  transcribe: "Konuşma yazıya dökülüyor",
  segment: "Altyazılara bölünüyor",
  translate: "Türkçeye çevriliyor",
  caption: "Hazırlanıyor",
  ass: "Altyazı dosyaları hazırlanıyor",
  qa: "Kalite kontrolü",
  render: "Video oluşturuluyor",
};
const HINTS = {
  transcribe: "Bir dakika kadar sürebilir.",
  translate: "Claude cümleleri bağlamıyla çeviriyor.",
  render: "Uzun videolarda birkaç dakika sürebilir. Bu sayfayı kapatabilirsin.",
};

function statusLabel(j) {
  switch (j.status) {
    case "uploading": return "Yükleme bekliyor";
    case "queued": return j.position > 1 ? `Sırada (${j.position}.)` : "Sırada";
    case "running": return j.phase === "render" ? "Video oluşturuluyor" : "İşleniyor";
    case "review": return "Kontrol bekliyor";
    case "done": return "Hazır";
    case "error": return "Hata";
  }
  return j.status;
}

// ---------------------------------------------------------------- yönlendirme
function route() {
  const m = location.hash.match(/^#job=([a-f0-9]+)$/);
  stopPolling();
  if (m) { $("home").hidden = true; $("detail").hidden = false; openJob(m[1]); }
  else { $("detail").hidden = true; $("home").hidden = false; loadJobs(); }
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);

// ---------------------------------------------------------------- liste
async function loadJobs() {
  const ul = $("jobs");
  try {
    const jobs = await api("/api/jobs");
    ul.innerHTML = "";
    if (!jobs.length) { ul.innerHTML = '<li class="muted">Henüz iş yok. İlk videonu yukarıdan yükle.</li>'; return; }
    for (const j of jobs) {
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.href = `#job=${j.id}`;
      const name = document.createElement("span"); name.className = "j-name"; name.textContent = j.filename;
      const time = document.createElement("span"); time.className = "j-time"; time.textContent = ago(j.created);
      const badge = document.createElement("span"); badge.className = `badge ${j.status}`; badge.textContent = statusLabel(j);
      a.append(name, time, badge);
      li.append(a);
      ul.append(li);
    }
    if (jobs.some((j) => j.status === "queued" || j.status === "running")) {
      pollTimer = setTimeout(loadJobs, 4000);
    }
  } catch (e) {
    ul.innerHTML = "";
    const li = document.createElement("li"); li.className = "error"; li.textContent = e.message; ul.append(li);
  }
}

// ---------------------------------------------------------------- yükleme
const fileInput = $("file");
const drop = $("drop");
function showFile() {
  const f = fileInput.files[0];
  $("drop-label").textContent = f ? f.name : "Video seç ya da buraya sürükle";
  $("drop-sub").textContent = f ? mb(f.size) : "mp4, mov, mkv, webm";
}
fileInput.addEventListener("change", showFile);
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => {
  if (e.dataTransfer.files.length) { fileInput.files = e.dataTransfer.files; showFile(); }
});

const resumeKey = (f) => `subpipe:${f.name}:${f.size}:${f.lastModified}`;

$("upload").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = fileInput.files[0];
  if (!f) return;
  const err = $("form-error");
  err.hidden = true;
  $("go").disabled = true;
  $("progress").hidden = false;
  try {
    let job = null;
    const saved = localStorage.getItem(resumeKey(f));
    if (saved) {
      try { job = await api(`/api/jobs/${saved}`); } catch (_) { job = null; }
      if (job && job.status !== "uploading") job = null;
    }
    if (!job) {
      job = await api("/api/jobs", json("POST", {
        filename: f.name, size: f.size, names: $("names").value, skip_review: $("skip").checked,
      }));
      localStorage.setItem(resumeKey(f), job.id);
    }
    await sendChunks(f, job);
    localStorage.removeItem(resumeKey(f));
    location.hash = `#job=${job.id}`;
    $("upload").reset(); showFile();
  } catch (ex) {
    err.textContent = ex.message;
    err.hidden = false;
  } finally {
    $("go").disabled = false;
    $("progress").hidden = true;
    $("fill").style.width = "0";
  }
});

async function sendChunks(f, job) {
  let offset = job.received || 0;
  const size = ME.chunk_bytes;
  const t0 = performance.now(), start = offset;
  let failures = 0;
  while (offset < f.size) {
    const chunk = f.slice(offset, Math.min(offset + size, f.size));
    try {
      const res = await api(`/api/jobs/${job.id}/upload?offset=${offset}`, {
        method: "PUT", headers: { "Content-Type": "application/octet-stream" }, body: chunk,
      });
      offset = res.received;
      failures = 0;
    } catch (ex) {
      if (ex.status === 409 && ex.detail && typeof ex.detail.received === "number") {
        offset = ex.detail.received;  // sunucu nerede kaldığımızı söyledi
        if (offset >= f.size) break;
        continue;
      }
      if ((ex.status === 0 || ex.status >= 500) && ++failures <= 6) {
        $("ptext").textContent = `Bağlantı koptu, yeniden deneniyor (${failures}/6)…`;
        await new Promise((r) => setTimeout(r, 1500 * failures));
        try { offset = (await api(`/api/jobs/${job.id}`)).received; } catch (_) { /* tekrar dene */ }
        continue;
      }
      throw ex;
    }
    const pct = (offset / f.size) * 100;
    const secs = (performance.now() - t0) / 1000;
    const rate = (offset - start) / Math.max(secs, 0.001);
    const left = rate > 0 ? (f.size - offset) / rate : 0;
    $("fill").style.width = pct.toFixed(1) + "%";
    $("ptext").textContent = `${mb(offset)} / ${mb(f.size)} · ${mb(rate)}/sn` +
      (offset < f.size ? ` · ~${Math.ceil(left)} sn kaldı` : " · tamamlandı");
  }
}

// ---------------------------------------------------------------- detay
let pollTimer = null;
let current = null;       // son gelen iş
let dirty = false;

function stopPolling() { if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; } }

async function openJob(id) {
  current = null; dirty = false;
  $("cues").innerHTML = "";
  $("review").hidden = true;
  await refresh(id);
}

async function refresh(id) {
  let j;
  try { j = await api(`/api/jobs/${id}`); }
  catch (e) {
    $("d-name").textContent = "İş açılamadı";
    $("d-meta").textContent = e.message;
    return;
  }
  render(j);
  if (j.status === "queued" || j.status === "running") {
    pollTimer = setTimeout(() => refresh(id), 2000);
  }
}

function render(j) {
  const prev = current;
  current = j;
  $("d-name").textContent = j.filename;
  const bits = [ago(j.created)];
  if (j.duration) bits.push(`${Math.round(j.duration)} sn`);
  if (j.width) bits.push(`${j.width}×${j.height}`);
  $("d-meta").textContent = bits.join(" · ");
  const badge = $("d-status");
  badge.className = `badge ${j.status}`;
  badge.textContent = statusLabel(j);

  const busy = j.status === "queued" || j.status === "running";
  $("d-running").hidden = !busy;
  if (busy) {
    $("d-stage").textContent = j.status === "queued"
      ? (j.position > 1 ? `Sırada bekliyor (önünde ${j.position - 1} iş var)` : "Birazdan başlıyor")
      : (STAGES[j.stage] || "İşleniyor");
    $("d-hint").textContent = j.status === "queued" ? "Videolar sırayla işleniyor." : (HINTS[j.stage] || "");
  }

  $("d-error").hidden = j.status !== "error";
  if (j.status === "error") {
    $("d-error-text").textContent = j.error || "Bilinmeyen hata";
    $("d-retry").hidden = !(j.received >= j.size);
  }
  if (j.status === "uploading") {
    $("d-running").hidden = false;
    $("d-stage").textContent = `Yükleme yarım kaldı (${mb(j.received)} / ${mb(j.size)})`;
    $("d-hint").textContent = "Aynı dosyayı ana sayfadan tekrar seçersen kaldığı yerden devam eder.";
  }

  const done = j.status === "done" && j.files.mp4;
  $("d-done").hidden = !done;
  if (done) {
    $("dl-mp4").href = `/api/jobs/${j.id}/files/mp4`;
    $("dl-tr").href = `/api/jobs/${j.id}/files/tr.srt`;
    $("dl-en").href = `/api/jobs/${j.id}/files/en.srt`;
  }

  $("d-log-text").textContent = (j.log || []).join("\n");

  const editable = j.status === "review" || j.status === "done";
  $("review").hidden = !editable || !j.cues;
  if (editable && j.cues) {
    $("r-title").textContent = j.status === "done" ? "Altyazıyı düzelt ve yeniden oluştur" : "Altyazıları kontrol et";
    $("r-render").textContent = j.status === "done" ? "Yeniden oluştur" : "Videoyu oluştur";
    // Kullanıcı yazarken tabloyu ezme
    if (!dirty || !prev || prev.id !== j.id) fillCues(j.cues);
    summarize(j.cues);
  }
}

function summarize(cues) {
  const n = cues.filter((c) => c.issues.length).length;
  const el = $("r-summary");
  el.className = "summary " + (n ? "warn" : "ok");
  el.textContent = n ? `${n} satırda uyarı var` : "Kural ihlali yok";
}

function fillCues(cues) {
  const tb = $("cues");
  tb.innerHTML = "";
  cues.forEach((c, i) => {
    const tr = document.createElement("tr");
    if (c.issues.length) tr.classList.add("flag");
    const n = document.createElement("td"); n.className = "c-n"; n.textContent = i + 1;
    const t = document.createElement("td"); t.className = "c-t"; t.textContent = `${tc(c.start)}–${tc(c.end)}`;
    const en = document.createElement("td"); en.className = "en";
    const trc = document.createElement("td"); trc.className = "tr";
    for (const [cell, key] of [[en, "en"], [trc, "tr"]]) {
      const ta = document.createElement("textarea");
      ta.value = c[key]; ta.dataset.key = key; ta.dataset.orig = c[key];
      ta.setAttribute("aria-label", `${i + 1}. satır ${key === "en" ? "İngilizce" : "Türkçe"}`);
      ta.rows = 2;
      ta.addEventListener("input", () => {
        tr.classList.toggle("changed", [...tr.querySelectorAll("textarea")].some((x) => x.value !== x.dataset.orig));
        setDirty(true);
      });
      cell.append(ta);
    }
    if (c.issues.length) {
      const chips = document.createElement("div"); chips.className = "chips";
      for (const is of c.issues) { const s = document.createElement("span"); s.className = "chip"; s.textContent = is; chips.append(s); }
      trc.append(chips);
    }
    tr.append(n, t, en, trc);
    tb.append(tr);
  });
  setDirty(false);
}

function setDirty(v) {
  dirty = v;
  $("r-dirty").textContent = v ? "Kaydedilmemiş değişiklik var" : "";
}

function collect() {
  return [...$("cues").querySelectorAll("tr")].map((tr) => ({
    en: tr.querySelector('textarea[data-key="en"]').value,
    tr: tr.querySelector('textarea[data-key="tr"]').value,
  }));
}

async function save() {
  const j = await api(`/api/jobs/${current.id}/cues`, json("PUT", { cues: collect() }));
  dirty = false;
  render(j);
  fillCues(j.cues);
  return j;
}

$("r-save").addEventListener("click", async () => {
  const b = $("r-save"); b.disabled = true;
  try { await save(); } catch (e) { alert(e.message); } finally { b.disabled = false; }
});

$("r-render").addEventListener("click", async () => {
  const b = $("r-render"); b.disabled = true;
  try {
    if (dirty) await save();
    const j = await api(`/api/jobs/${current.id}/render`, { method: "POST" });
    render(j);
    stopPolling();
    pollTimer = setTimeout(() => refresh(j.id), 1500);
  } catch (e) { alert(e.message); } finally { b.disabled = false; }
});

$("d-retry").addEventListener("click", async () => {
  try {
    const j = await api(`/api/jobs/${current.id}/retry`, { method: "POST" });
    render(j);
    stopPolling();
    pollTimer = setTimeout(() => refresh(j.id), 1500);
  } catch (e) { alert(e.message); }
});

window.addEventListener("beforeunload", (e) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });

// ---------------------------------------------------------------- başlat
(async () => {
  try {
    ME = await api("/api/me");
    $("who").textContent = ME.user === "local" ? "bu bilgisayar" : ME.user;
  } catch (e) {
    $("who").textContent = "";
    $("form-error").textContent = e.message;
    $("form-error").hidden = false;
  }
  route();
})();
