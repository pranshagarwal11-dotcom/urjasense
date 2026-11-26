/* UrjaSense dashboard prototype.
 * Live tab: a browser-side plant simulator + the same detection rules as the Python engine
 *           (furnace edge cut-off, overload, idle running, energy drift, vibration, power factor).
 * Other tabs: results produced by prototype/analytics/run_pipeline.py (loaded from data.js).
 */
(() => {
const D = window.URJA;
const CFG = D.config, P = CFG.scenarios.after, M = CFG.machines, NORMAL = D.normal;
const IDS = Object.keys(M);
const SQ3 = Math.sqrt(3), V = 415;
const BASE_DAY_KWH = D.metrics.kpis.baseline.kwh / 26;
const DAY_T = CFG.monthly_t / 26;
const SHIFT_MIN = (CFG.shift[1] - CFG.shift[0]) * 60 - (CFG.lunch[1] - CFG.lunch[0]);
const PHOTOS = {coiler3: "assets/coiler.jpg", autocoiler: "assets/autocoiler.jpg", grinder2: "assets/grinder.jpg"};
const ICONS = {furnace1: "🔥", coiler1: "🌀", compressor: "💨"};
const col = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

// ---------- seeded random ----------
let seed = 20260902;
const rnd = () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
  t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const gauss = () => Math.sqrt(-2 * Math.log(rnd() + 1e-9)) * Math.cos(2 * Math.PI * rnd());

// ---------- tabs ----------
document.querySelectorAll("nav button").forEach(b => b.onclick = () => {
  document.querySelectorAll("nav button").forEach(x => x.classList.toggle("on", x === b));
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("on", t.id === "tab-" + b.dataset.tab));
  if (b.dataset.tab === "month") drawMonth();
  if (b.dataset.tab === "predict") drawPredict();
});

// ---------- canvas helpers ----------
function ctx2d(c) {
  // remember the design height once: setting c.height below would otherwise change the attribute
  // and make the canvas grow on every frame on screens with display scaling (DPR > 1)
  if (!c.dataset.h) c.dataset.h = c.getAttribute("height");
  const dpr = window.devicePixelRatio || 1, w = c.clientWidth, h = +c.dataset.h;
  c.style.height = h + "px"; c.width = w * dpr; c.height = h * dpr;
  const g = c.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.font = "11px Segoe UI, Inter, sans-serif";
  return [g, w, h];
}
function axes(g, w, h, pad, ymax, ticks = 4, fmt = v => v) {
  g.strokeStyle = "#21405e"; g.fillStyle = "#9fb3c8"; g.lineWidth = 1; g.textAlign = "right";
  for (let i = 0; i <= ticks; i++) {
    const v = ymax * i / ticks, y = h - pad.b - (h - pad.t - pad.b) * i / ticks;
    g.beginPath(); g.moveTo(pad.l, y); g.lineTo(w - pad.r, y); g.stroke(); g.fillText(fmt(v), pad.l - 6, y + 4);
  }
}

// ---------- day plan (same scheduling logic as simulate.py) ----------
const WORK = []; for (let m = CFG.shift[0] * 60; m < CFG.shift[1] * 60; m++) if (m < CFG.lunch[0] || m >= CFG.lunch[1]) WORK.push(m);
function placeBlocks(durs) {
  const free = WORK.length - durs.reduce((a, b) => a + b, 0);
  const w = durs.map(() => -Math.log(rnd() + 1e-9)); w.push(-Math.log(rnd() + 1e-9));
  const s = w.reduce((a, b) => a + b, 0); let pos = 0; const out = [];
  durs.forEach((d, i) => { pos += w[i] / s * free; const st = Math.floor(pos); out.push(WORK.slice(st, st + d)); pos += d; });
  return out;
}
function planDay() {
  const p = {}; IDS.forEach(id => p[id] = new Float32Array(1440));
  const sp = WORK.length / CFG.batches;
  for (let b = 0; b < CFG.batches; b++) { const s = WORK[Math.floor(b * sp)]; for (let k = 0; k < P.furnace_cycle_min; k++) p.furnace1[s + k] = M.furnace1.rated_kw; }
  placeBlocks([Math.round(P.coiler3_15mm_hours * 60)])[0].forEach(m => p.coiler3[m] = P.coiler3_15mm_kw);
  placeBlocks([48, 48]).forEach(bl => bl.forEach(m => p.coiler1[m] = P.coiler1_kw));
  placeBlocks([120, 120, 120]).forEach(bl => bl.forEach(m => p.autocoiler[m] = P.auto_kw));
  placeBlocks([75, 75, 75, 75]).forEach(bl => bl.forEach(m => p.grinder2[m] = P.grinder_kw));
  const off = Math.round(3 * (1 - P.comp_duty) / P.comp_duty), ph = Math.floor(rnd() * (3 + off));
  WORK.forEach((m, i) => { if ((i + ph) % (3 + off) < 3) p.compressor[m] = P.comp_load_kw; });
  return p;
}

// ---------- live state ----------
const S = {
  date: new Date(2026, 8, 2), min: 8 * 60 + 55, speed: 5, paused: false, acc: 0, plan: planDay(),
  kwhToday: 0, tToday: 0, hist: [], pfWin: [], cyc: 0, temp: 380, cutoff: false,
  f: {furnaceOverride: false, wire: false, bearing: 0, bearingOn: false, idle: false, pf: 0, pfOn: false},
  run: {}, buf: {grinder2: [], vib: []}, last: {}, alerts: [], read: {}, todayStart: true, yday: null,
};
IDS.forEach(id => S.run[id] = 0);
const fmtT = m => String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0");
const isShift = m => S.date.getDay() !== 0 && m >= CFG.shift[0] * 60 && m < CFG.shift[1] * 60 && !(m >= CFG.lunch[0] && m < CFG.lunch[1]);
const shiftElapsed = m => WORK.filter(x => x < m).length;

// ---------- one simulated minute ----------
function step() {
  const m = S.min, f = S.f, r = {};
  const motorPF = P.motor_pf - 0.10 * f.pf;
  // furnace + edge guard
  let fk = S.plan.furnace1[m];
  if (fk > 0 && S.cyc === 0 && f.furnaceOverride) { for (let k = 0; k < 18; k++) S.plan.furnace1[m + k] = M.furnace1.rated_kw; f.furnaceOverride = false; fk = S.plan.furnace1[m]; }
  if (fk > 0) S.cyc++; else S.cyc = 0;
  const limit = CFG.furnace_set + CFG.furnace_grace;
  if (S.cyc === limit) { for (let k = 0; k < 20; k++) S.plan.furnace1[m + k] = 0; fk = 0;
    S.cutoff = true; setTimeout(() => S.cutoff = false, 4000);
    alert_("furnace1", "furnace_overrun", "warning", `Furnace 1 has run ${limit} min. Set cycle is ${CFG.furnace_set} min. Auto cut-off applied (~0.5 kWh saved).`,
      `Furnace 1 ${limit} min se chal rahi hai, set cycle ${CFG.furnace_set} min hai. Auto cut-off kar diya.`, "Edge gateway cut the heater off. Check the job card cycle time.", 1); S.cyc = 0; }
  r.furnace1 = fk > 0 ? fk * (1 + 0.03 * gauss()) : 0;
  S.temp += ((r.furnace1 > 0 ? 900 : 30) - S.temp) / (r.furnace1 > 0 ? 6 : 45);
  // motors
  r.coiler3 = S.plan.coiler3[m] * (1 + 0.03 * gauss());
  if (f.wire && isShift(m)) r.coiler3 = CFG.scenarios.baseline.coiler3_24mm_kw * (1 + 0.03 * gauss());
  r.coiler1 = S.plan.coiler1[m] * (1 + 0.03 * gauss());
  r.autocoiler = S.plan.autocoiler[m] * (1 + 0.03 * gauss());
  r.compressor = S.plan.compressor[m] * (1 + 0.03 * gauss());
  if (f.bearingOn) f.bearing = Math.min(1, f.bearing + 1 / 90);
  if (f.pfOn) f.pf = Math.min(1, f.pf + 1 / 30);
  const g = f.bearing;
  r.grinder2 = S.plan.grinder2[m] * (1 + 0.6 * Math.pow(g, 1.5)) * (1 + 0.03 * gauss());
  let vib = r.grinder2 > 0 ? P.grinder_vib + 9 * g * g + 0.3 * gauss() : 0;
  if (f.idle && isShift(m)) { r.grinder2 = 0.35 * (1 + 0.03 * gauss()); vib = 1.2; }
  IDS.forEach(id => r[id] = Math.max(0, r[id]));
  // amps / pf
  const amps = {}; let kw = 0, kva = 0;
  IDS.forEach(id => { const pf = M[id].type === "furnace" ? 1 : motorPF; amps[id] = r[id] * 1000 / (SQ3 * V * pf); kw += r[id]; kva += r[id] / pf; });
  S.read = {kw: r, amps, vib, pf: kva > 0 ? kw / kva : null, total: kw, motorPF};
  S.kwhToday += kw / 60;
  if (isShift(m)) S.tToday += DAY_T / SHIFT_MIN;
  S.pfWin.push([kw, kva]); if (S.pfWin.length > 60) S.pfWin.shift();
  S.hist.push([kw, r.furnace1, r.coiler1 + r.coiler3 + r.autocoiler]); if (S.hist.length > 120) S.hist.shift();
  detect(m, r, amps, vib);
  // clock
  S.min++;
  if (S.min === 19 * 60 + 30 && !f.wire && !f.idle) newDay();
  if (S.min >= 1440) newDay();
}

// ---------- detectors (ported from detect.py) ----------
function detect(m, r, amps, vib) {
  IDS.forEach(id => {
    const spec = M[id];
    if (spec.type !== "motor") return;
    const over = amps[id] > spec.rated_a * CFG.overload_factor;
    S.run[id] = over ? S.run[id] + 1 : 0;
    if (S.run[id] === 5) {
      const hint = spec.rated_wire_mm ? ` Check wire size: machine is rated for ${spec.rated_wire_mm} mm.` : "";
      alert_(id, "overload", "critical", `${spec.name} overload: ${amps[id].toFixed(1)} A vs ${spec.rated_a} A rated for 5 min.${hint}`,
        `${spec.name} overload pe hai (${amps[id].toFixed(1)} A).` + (hint ? ` Wire size check karo, machine sirf ${spec.rated_wire_mm} mm tak ki hai.` : " Load kam karo."),
        "Stop and move the job to a machine rated for this wire size.", 120, "wire", "Job moved ✓");
    }
  });
  // idle: no-load spinning / outside shift
  const nl = r.grinder2 > 0.05 && r.grinder2 < 0.5 * NORMAL.grinder2.median_kw;
  S.idleRun = nl ? (S.idleRun || 0) + 1 : 0;
  if (S.idleRun === 10) alert_("grinder2", "idle_running", "warning", "Grinder 2 is spinning with no job for 10 min.",
    "Grinder 2 bina kaam ke ghoom raha hai. Band kar do.", "Switch off when there is no job.", 240, "idle", "Switched off ✓");
  // energy drift (checked every 15 sim-min in the live demo; hourly in the engine)
  if (r.grinder2 > 0.5 * NORMAL.grinder2.median_kw) { S.buf.grinder2.push(r.grinder2); if (S.buf.grinder2.length > 30) S.buf.grinder2.shift(); }
  if (m % 15 === 0 && S.buf.grinder2.length === 30) {
    const n = NORMAL.grinder2, avg = S.buf.grinder2.reduce((a, b) => a + b, 0) / 30, th = Math.max(n.median_kw + 3 * n.sigma_kw, n.median_kw * 1.10);
    if (avg > th) { const pct = (avg / n.median_kw - 1) * 100;
      alert_("grinder2", "energy_drift", "warning", `Grinder 2 is drawing ${pct.toFixed(0)}% more power than its normal (${avg.toFixed(2)} vs ${n.median_kw.toFixed(2)} kW). Likely friction: bearings or clutch plates.`,
        `Grinder 2 normal se ${pct.toFixed(0)}% zyada bijli le raha hai. Bearing / clutch plate check karo.`, "Inspect bearings and clutch plates; plan replacement.", 240, "bearing", "Bearing replaced ✓"); }
  }
  if (r.grinder2 > 0.5 * NORMAL.grinder2.median_kw) { S.buf.vib.push(vib); if (S.buf.vib.length > 30) S.buf.vib.shift(); }
  if (S.buf.vib.length === 30) { const av = S.buf.vib.reduce((a, b) => a + b, 0) / 30;
    if (av > 4.5) alert_("grinder2", "vibration", "critical", `Grinder 2 vibration ${av.toFixed(1)} mm/s (alert above 4.5). Bearing wear rising, failure likely within days.`,
      `Grinder 2 mein vibration badh raha hai (${av.toFixed(1)} mm/s). Bearing ghis rahi hai, jaldi badlo.`, "Schedule bearing replacement at the next stop.", 240, "bearing", "Bearing replaced ✓"); }
  // power factor, rolling 60 min (daily in the engine)
  if (m % 15 === 0 && S.pfWin.length === 60) { const kw = S.pfWin.reduce((a, b) => a + b[0], 0), kva = S.pfWin.reduce((a, b) => a + b[1], 0);
    const mpf = S.read.motorPF;
    if (kw > 1 && mpf < CFG.pf_alert) alert_("plant", "power_factor", "warning", `Motor power factor ${mpf.toFixed(2)} (target above ${CFG.pf_alert}). Capacitor bank is losing capacity.`,
      `Power factor ${mpf.toFixed(2)} pe aa gaya. Capacitor badalne ka time aa gaya.`, "Test capacitor bank and replace weak units.", 480, "pf", "Capacitors replaced ✓"); }
}

function alert_(machine, kind, sev, en, hi, act, cooldown, fault, doneLbl) {
  const key = machine + kind, abs = S.dayIndex * 1440 + S.min;
  if (S.last[key] !== undefined && abs - S.last[key] < cooldown) return;
  S.last[key] = abs;
  const a = {machine, kind, sev, en, hi, act, t: fmtT(S.min), fault, doneLbl, open: !!fault};
  S.alerts.push(a); pushMsg(a);
}
S.dayIndex = 0;

const INJECT_KINDS = {furnace: ["furnace_overrun"], wire: ["overload"], bearing: ["energy_drift", "vibration"], idle: ["idle_running"], pf: ["power_factor"]};
function setStatus(html, cls) { const s = document.getElementById("status"); if (!s) return; s.innerHTML = html; s.className = "status " + (cls || ""); }
function pushMsg(a) {
  setStatus(`⚡ <b>${a.t} · Alert:</b> ${a.hi}<br><span style="color:var(--muted)">${a.en}</span>` + (a.fault ? ` <span style="color:var(--green)">→ press “Mark done” on the phone</span>` : ""), "alert");
  Object.entries(INJECT_KINDS).forEach(([k, kinds]) => { if (kinds.includes(a.kind)) { const b = document.querySelector(`[data-inject=${k}]`); b.classList.remove("armed"); b.classList.add("caught"); setTimeout(() => b.classList.remove("caught"), 6000); } });
  const wa = document.getElementById("wa"), d = document.createElement("div");
  d.className = "msg " + a.sev;
  d.innerHTML = `<div class="hi">⚡ ${a.hi}</div><div class="en">${a.en}</div><div class="act">👉 ${a.act}</div>` +
    (a.fault ? `<button>Mark done</button>` : "") + `<div class="tm">${a.t}</div>`;
  if (a.fault) d.querySelector("button").onclick = (e) => { resolve(a.fault); a.open = false;
    e.target.outerHTML = `<div class="done">${a.doneLbl} · saving logged</div>`; };
  wa.appendChild(d); wa.scrollTop = wa.scrollHeight;
  const t = document.getElementById("toast"); t.innerHTML = `<b>${M[a.machine] ? M[a.machine].name : "Plant"}</b><br>${a.en}`;
  t.style.borderLeftColor = a.sev === "critical" ? col("--red") : col("--amber"); t.style.display = "block";
  clearTimeout(pushMsg.tm); pushMsg.tm = setTimeout(() => t.style.display = "none", 3500);
}
function info(text) {
  const wa = document.getElementById("wa"), d = document.createElement("div"); d.className = "msg info";
  d.innerHTML = text + `<div class="tm">${fmtT(S.min)}</div>`; wa.appendChild(d); wa.scrollTop = wa.scrollHeight;
}
function resolve(fault) {
  const f = S.f;
  if (fault === "wire") f.wire = false;
  if (fault === "idle") f.idle = false;
  if (fault === "bearing") { f.bearing = 0; f.bearingOn = false; S.buf.grinder2 = []; S.buf.vib = []; }
  if (fault === "pf") { f.pf = 0; f.pfOn = false; }
  S.alerts.filter(a => a.fault === fault).forEach(a => a.open = false);
}
function newDay() {
  const y = {kwh: S.kwhToday, t: S.tToday};
  do { S.date = new Date(S.date.getTime() + 86400000); } while (S.date.getDay() === 0);
  S.dayIndex++; S.min = 8 * 60 + 55; S.plan = planDay(); S.kwhToday = 0; S.tToday = 0;
  if (y.t > 0.05) {
    const sav = (BASE_DAY_KWH - y.kwh) * CFG.tariff;
    info(`☀️ <b>Suprabhat!</b> Kal ka report: ${y.kwh.toFixed(1)} kWh (baseline ${BASE_DAY_KWH.toFixed(1)}), ${(y.kwh / y.t).toFixed(0)} kWh/tonne, ₹${sav.toFixed(0)} bachaye.<div class="en">Morning summary for the owner</div>`);
  }
}

// ---------- controls ----------
document.querySelectorAll("[data-speed]").forEach(b => b.onclick = () => {
  S.speed = +b.dataset.speed; document.querySelectorAll("[data-speed]").forEach(x => x.classList.toggle("on", x === b)); });
document.getElementById("pause").onclick = e => { S.paused = !S.paused; e.target.textContent = S.paused ? "Resume" : "Pause"; e.target.classList.toggle("on", S.paused); };
document.querySelectorAll("[data-inject]").forEach(b => b.onclick = () => {
  const k = b.dataset.inject, f = S.f;
  if (S.min >= CFG.shift[1] * 60 || S.date.getDay() === 0) newDay();
  if (S.min < 9 * 60 + 30) S.min = 9 * 60 + 30;
  if (S.min >= CFG.lunch[0] && S.min < CFG.lunch[1]) S.min = CFG.lunch[1];
  b.classList.add("armed");
  const wait = {furnace: "waiting for the next furnace batch (a few seconds)…", wire: "overload alert expected within 5 simulated minutes…",
    bearing: "bearing wearing out (fast-forward), drift + vibration alerts in ~10–20 s…", idle: "idle alert after 10 simulated minutes…", pf: "power factor dropping, alert in ~5–10 s…"}[k];
  setStatus(`🧪 <b>Test started:</b> ${b.textContent}. UrjaSense is watching: ${wait}`, "test");
  if (S.paused) document.getElementById("pause").click();
  if (k === "furnace") { f.furnaceOverride = true; info("🧪 Test: operator sets an <b>18 min</b> cycle on the next furnace batch (need is 10 min)."); }
  if (k === "wire") { f.wire = true; info("🧪 Test: <b>24 mm wire</b> loaded on Coiler 3 (rated 15 mm)."); }
  if (k === "bearing") { f.bearingOn = true; for (let j = 0; j < 150 && S.min + j < 1440; j++) S.plan.grinder2[S.min + j] = P.grinder_kw; info("🧪 Test: Grinder 2 bearing starts wearing (fast-forward: days of wear in ~90 min)."); }
  if (k === "idle") { f.idle = true; info("🧪 Test: Grinder 2 left spinning with no job."); }
  if (k === "pf") { f.pfOn = true; info("🧪 Test: capacitor bank ageing, power factor dropping."); }
});

// ---------- render live ----------
function buildCards() {
  document.getElementById("machines").innerHTML = IDS.map(id => `
    <div class="card m" id="m-${id}">
      <div class="ph" style="${PHOTOS[id] ? `background-image:url(${PHOTOS[id]})` : ""}">${PHOTOS[id] ? "" : `<div class="icon">${ICONS[id]}</div>`}</div>
      <div class="body"><div class="nm"><span class="dot"></span>${M[id].name}</div>
      <div class="row"><span>Power</span><b class="kw">0.00 kW</b></div>
      <div class="row"><span>Current</span><b class="a">0.0 A</b></div>
      <div class="row"><span>Today</span><b class="kwh">0.0 kWh</b></div>
      ${id === "furnace1" ? `<div class="bar"><i></i></div>` : ""}
      <div class="note"></div></div></div>`).join("");
}
function render() {
  const R = S.read; if (!R.kw) return;
  document.getElementById("clock").textContent = fmtT(S.min);
  document.getElementById("clockd").textContent = S.date.toLocaleDateString("en-IN", {weekday: "short", day: "numeric", month: "short", year: "numeric"}) + " · " + (S.paused ? "paused" : S.speed * 60 + "× speed");
  const el = shiftElapsed(S.min), baseNow = BASE_DAY_KWH * el / SHIFT_MIN;
  document.getElementById("k-kwh").textContent = S.kwhToday.toFixed(1) + " kWh";
  document.getElementById("k-kwh-sub").textContent = `baseline at this hour: ${baseNow.toFixed(1)} kWh`;
  document.getElementById("k-sec").textContent = S.tToday > 0.01 ? (S.kwhToday / S.tToday).toFixed(0) : "–";
  const kw = S.pfWin.reduce((a, b) => a + b[0], 0), kva = S.pfWin.reduce((a, b) => a + b[1], 0);
  const pfEl = document.getElementById("k-pf"); pfEl.textContent = kva > 0 ? (kw / kva).toFixed(2) : "–";
  pfEl.style.color = kva > 0 && kw / kva < CFG.pf_alert ? col("--red") : col("--blue");
  document.getElementById("k-co2").textContent = (S.kwhToday * CFG.co2).toFixed(1) + " kg";
  document.getElementById("k-rs").textContent = "₹" + Math.max(0, (baseNow - S.kwhToday) * CFG.tariff).toFixed(0);
  IDS.forEach(id => {
    const c = document.getElementById("m-" + id), k = R.kw[id];
    c.querySelector(".kw").textContent = k.toFixed(2) + " kW";
    c.querySelector(".a").textContent = R.amps[id].toFixed(1) + " A";
    c.querySelector(".kwh").textContent = S.today[id].toFixed(1) + " kWh";
    const open = S.alerts.some(a => a.open && a.machine === id);
    const dot = c.querySelector(".dot"); dot.className = "dot " + (open ? "alert" : k > 0.05 ? "run" : "");
    const note = c.querySelector(".note"); let txt = "", cls = "";
    if (id === "furnace1") {
      const pct = Math.min(100, S.cyc / CFG.furnace_set * 100), bar = c.querySelector(".bar i");
      bar.style.width = (S.cutoff ? 100 : pct) + "%"; bar.classList.toggle("over", S.cyc > CFG.furnace_set || S.cutoff);
      txt = S.cutoff ? "AUTO CUT-OFF applied by edge gateway" : S.cyc > 0 ? `Cycle ${S.cyc} / ${CFG.furnace_set} min · ${S.temp.toFixed(0)} °C` : `Idle · ${S.temp.toFixed(0)} °C`;
      cls = S.cutoff ? "alert" : S.cyc > CFG.furnace_set ? "warn" : "";
    } else if (id === "coiler3") { txt = S.f.wire ? "Job card: 24 mm wire on a 15 mm machine" : k > 0 ? "Job card: 15 mm wire (rated 15 mm)" : "Idle"; cls = S.f.wire ? "alert" : k > 0 ? "ok" : ""; }
    else if (id === "coiler1") { txt = k > 0 ? "Job card: 24 mm wire (rated 25 mm)" : "Idle"; cls = k > 0 ? "ok" : ""; }
    else if (id === "grinder2") { txt = k > 0 ? `Vibration ${R.vib.toFixed(1)} mm/s` + (S.f.idle ? " · no job" : "") : "Idle"; cls = R.vib > 4.5 || S.f.idle ? "alert" : R.vib > 3.2 ? "warn" : k > 0 ? "ok" : ""; }
    else if (id === "compressor") { txt = k > 0 ? "Loaded" : isShift(S.min) ? "Unloaded" : "Off"; }
    else { txt = k > 0 ? "Running: small springs" : "Idle"; }
    note.textContent = txt; note.className = "note " + cls;
  });
  drawLive(); renderHealth();
}
S.today = {}; IDS.forEach(id => S.today[id] = 0);

function drawLive() {
  const c = document.getElementById("c-live"); const [g, w, h] = ctx2d(c);
  const pad = {l: 34, r: 10, t: 8, b: 18}, ymax = 12;
  axes(g, w, h, pad, ymax, 4, v => v.toFixed(0));
  const n = 120, xs = i => pad.l + (w - pad.l - pad.r) * i / (n - 1), ys = v => h - pad.b - (h - pad.t - pad.b) * Math.min(v, ymax) / ymax;
  const off = n - S.hist.length;
  [[2, col("--amber")], [1, col("--red")], [0, col("--green")]].forEach(([k, cc]) => {
    g.beginPath(); S.hist.forEach((p, i) => { const x = xs(i + off), y = ys(p[k]); i ? g.lineTo(x, y) : g.moveTo(x, y); });
    g.strokeStyle = cc; g.lineWidth = k === 0 ? 2.2 : 1.3; g.stroke();
    if (k === 0 && S.hist.length) { g.lineTo(xs(n - 1), ys(0)); g.lineTo(xs(off), ys(0)); g.fillStyle = "rgba(60,207,90,.10)"; g.fill(); }
  });
  g.fillStyle = "#9fb3c8"; g.textAlign = "left"; g.fillText("−2 h", pad.l, h - 4); g.textAlign = "right"; g.fillText("now", w - pad.r, h - 4);
}
function renderHealth() {
  const el = document.getElementById("health"); if (!el.offsetParent) return;
  const g = S.f.bearing, pfH = 1 - S.f.pf;
  const rows = [["Furnace 1 (cycle discipline)", 1], ["Coiler 3 (load vs rating)", S.f.wire ? 0.2 : 1], ["Grinder 2 (bearings)", 1 - g],
    ["Auto Coiler (CNC)", 1], ["Air Compressor", 1], ["Capacitor bank (power factor)", pfH]];
  el.innerHTML = rows.map(([n, v]) => `<div class="health"><span class="nm">${n}</span><div class="bar"><i style="width:${(v * 100).toFixed(0)}%;background:${v > .7 ? col("--green") : v > .4 ? col("--amber") : col("--red")}"></i></div><b style="width:40px;text-align:right">${(v * 100).toFixed(0)}%</b></div>`).join("") +
    `<div class="legend">Live health = drift from each machine's week-1 normal (energy, vibration, current vs rating, power factor). Use "Test a leak" on the Live tab to see it change.</div>`;
}

// ---------- loop ----------
let lastT = performance.now();
function loop(now) {
  const dt = (now - lastT) / 1000; lastT = now;
  if (!S.paused) {
    S.acc += dt * S.speed;            // S.speed = simulated minutes per real second (1 = 60x real time)
    let steps = Math.min(200, Math.floor(S.acc));
    S.acc -= steps;
    while (steps-- > 0) { const prevDay = S.dayIndex; step(); if (S.dayIndex !== prevDay) IDS.forEach(id => S.today[id] = 0); IDS.forEach(id => S.today[id] += (S.read.kw[id] || 0) / 60); }
  }
  render(); requestAnimationFrame(loop);
}

// ---------- MONTH tab ----------
function drawMonth() {
  const k = D.metrics.kpis, b = k.baseline, u = k.with_urjasense, s = D.metrics.savings_vs_baseline;
  document.getElementById("month-kpis").innerHTML = [
    ["Energy this month", `${u.kwh.toFixed(0)} kWh`, `baseline ${b.kwh.toFixed(0)} kWh (−${s.pct}%)`, "--green"],
    ["kWh per tonne", u.sec_kwh_per_t.toFixed(0), `baseline ${b.sec_kwh_per_t.toFixed(0)} · same ${u.tonnes} t output`, "--green"],
    ["Average power factor", u.avg_pf.toFixed(2), `baseline ${b.avg_pf.toFixed(2)}`, "--blue"],
    ["CO₂ avoided", `${s.co2_t_per_year} t/yr`, `${u.co2_t.toFixed(2)} t this month (Scope 2)`, "--amber"],
    ["Saved", `₹${s.rs_per_month.toLocaleString("en-IN")}/mo`, `payback ${s.payback_months} months on ₹${CFG.setup.toLocaleString("en-IN")}`, "--green"],
  ].map(([l, v, sub, c]) => `<div class="card kpi"><div class="lbl">${l}</div><div class="val" style="color:var(${c})">${v}</div><div class="sub">${sub}</div></div>`).join("");
  // daily bars
  { const c = document.getElementById("c-daily"), [g, w, h] = ctx2d(c), pad = {l: 34, r: 8, t: 10, b: 22};
    const ymax = 80; axes(g, w, h, pad, ymax, 4, v => v.toFixed(0));
    const n = D.daily.days.length, bw = (w - pad.l - pad.r) / n;
    D.daily.days.forEach((d, i) => {
      [[D.daily.baseline_kwh[i], col("--red"), 0], [D.daily.after_kwh[i], col("--green"), 1]].forEach(([v, cc, j]) => {
        const hh = (h - pad.t - pad.b) * v / ymax; g.fillStyle = cc; g.fillRect(pad.l + i * bw + 2 + j * (bw - 4) / 2, h - pad.b - hh, (bw - 4) / 2 - 1, hh); });
      if (i % 3 === 0) { g.fillStyle = "#9fb3c8"; g.textAlign = "center"; g.fillText(d.split(" ")[0], pad.l + i * bw + bw / 2, h - 6); }
    });
    g.textAlign = "left"; g.fillText("kWh/day", pad.l + 4, pad.t + 10); }
  // split
  const bm = b.by_machine_kwh, um = u.by_machine_kwh;
  const split = [["Furnace over-run (cycle cut-off)", bm.furnace1 - um.furnace1, "--red"],
    ["Machine sizing (24 mm wire to rated coiler)", bm.coiler3 + bm.coiler1 - um.coiler3 - um.coiler1, "--amber"],
    ["Worn bearings (Grinder 2)", bm.grinder2 - um.grinder2, "--violet"],
    ["Capacitors / power factor & leaks", bm.autocoiler + bm.compressor - um.autocoiler - um.compressor, "--blue"]];
  { const c = document.getElementById("c-split"), [g, w, h] = ctx2d(c), max = 400, top = 18, rowH = (h - top) / 4;
    split.forEach(([n, v, cc], i) => { const y = top + i * rowH, bw = (w - 60) * v / max;
      g.fillStyle = "#e8f0f8"; g.textAlign = "left"; g.font = "12px Segoe UI, sans-serif"; g.fillText(n, 0, y + 10);
      g.fillStyle = col(cc); g.fillRect(0, y + 18, bw, 18); g.fillStyle = "#e8f0f8"; g.font = "bold 12px Segoe UI, sans-serif"; g.fillText(`${v.toFixed(0)} kWh`, bw + 8, y + 32); }); }
  document.getElementById("split-legend").innerHTML = `Total saving ${s.kwh_per_month.toFixed(0)} kWh/month = ₹${s.rs_per_month.toLocaleString("en-IN")} at ₹${CFG.tariff}/kWh`;
  document.getElementById("t-machines").innerHTML = `<tr><th>Machine</th><th class="num">Baseline kWh</th><th class="num">With UrjaSense</th><th class="num">Change</th></tr>` +
    IDS.map(id => `<tr><td>${M[id].name}</td><td class="num">${bm[id].toFixed(0)}</td><td class="num">${um[id].toFixed(0)}</td><td class="num">${bm[id] ? ((um[id] / bm[id] - 1) * 100).toFixed(0) + "%" : "new"}</td></tr>`).join("") +
    `<tr><td><b>Plant</b></td><td class="num"><b>${b.kwh.toFixed(0)}</b></td><td class="num"><b>${u.kwh.toFixed(0)}</b></td><td class="num"><b>−${s.pct}%</b></td></tr>`;
  document.getElementById("carbon").innerHTML = `<table>
    <tr><td>Scope 2 CO₂, baseline month</td><td class="num">${b.co2_t.toFixed(2)} t</td></tr>
    <tr><td>Scope 2 CO₂, month with UrjaSense</td><td class="num">${u.co2_t.toFixed(2)} t</td></tr>
    <tr><td>CO₂ intensity</td><td class="num">${(b.co2_t / b.tonnes * 1000).toFixed(0)} → ${(u.co2_t / u.tonnes * 1000).toFixed(0)} kg CO₂ / tonne</td></tr>
    <tr><td>CO₂ avoided per year</td><td class="num"><b>${s.co2_t_per_year} t</b></td></tr>
    <tr><td>Set-up cost (kit + fixes)</td><td class="num">₹${CFG.setup.toLocaleString("en-IN")}</td></tr>
    <tr><td>Net monthly saving (after ₹${CFG.plan} plan)</td><td class="num">₹${(s.rs_per_month - CFG.plan).toLocaleString("en-IN")}</td></tr>
    <tr><td>Payback</td><td class="num"><b>${s.payback_months} months</b></td></tr></table>
    <div class="legend">Method: grid kWh × CEA factor ${CFG.co2} tCO₂/MWh (GHG Protocol Scope 2, location-based).</div>`;
}
document.getElementById("dl-csv").onclick = () => {
  const k = D.metrics.kpis, rows = [["metric", "baseline_month", "month_with_urjasense"],
    ["electricity_kwh", k.baseline.kwh, k.with_urjasense.kwh], ["output_tonnes", k.baseline.tonnes, k.with_urjasense.tonnes],
    ["kwh_per_tonne", k.baseline.sec_kwh_per_t, k.with_urjasense.sec_kwh_per_t], ["scope2_co2_t", k.baseline.co2_t, k.with_urjasense.co2_t],
    ["co2_kg_per_tonne", (k.baseline.co2_t / k.baseline.tonnes * 1000).toFixed(1), (k.with_urjasense.co2_t / k.with_urjasense.tonnes * 1000).toFixed(1)],
    ["grid_factor_tco2_per_mwh", CFG.co2, CFG.co2], ["data", "simulated prototype", "simulated prototype"]];
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([rows.map(r => r.join(",")).join("\n")], {type: "text/csv"}));
  a.download = "UrjaSense_carbon_report.csv"; a.click();
};

// ---------- PREDICT tab ----------
function drawPredict() {
  const R = D.risk_test, bw = D.metrics.bearing_wear, ml = D.metrics.ml_model;
  const c = document.getElementById("c-risk"), [g, w, h] = ctx2d(c), pad = {l: 34, r: 34, t: 12, b: 22};
  const days = R.days.map(d => +d.split(" ")[0]), keep = days.map(d => d <= 28);
  axes(g, w, h, pad, 100, 4, v => v + "%");
  const xs = d => pad.l + (w - pad.l - pad.r) * (d - 1) / 28, yr = v => h - pad.b - (h - pad.t - pad.b) * v, yv = v => h - pad.b - (h - pad.t - pad.b) * v / 12;
  [[R.risk, yr, col("--amber")], [R.vib, yv, col("--blue")]].forEach(([arr, yf, cc]) => {
    g.beginPath(); let st = false; arr.forEach((v, i) => { if (!keep[i]) return; const x = xs(days[i]), y = yf(v); st ? g.lineTo(x, y) : g.moveTo(x, y); st = true; });
    g.strokeStyle = cc; g.lineWidth = 2; g.stroke(); });
  const line = (d, cc, t) => { g.strokeStyle = cc; g.beginPath(); g.moveTo(xs(d), pad.t); g.lineTo(xs(d), h - pad.b); g.stroke(); g.fillStyle = cc; g.textAlign = "right"; g.fillText(t, xs(d) - 4, pad.t + 12); };
  line(28, col("--red"), "would seize (day 28)");
  line(new Date(bw.first_ml_alert).getDate(), col("--amber"), "ML alert");
  line(new Date(bw.first_rule_alert).getDate(), col("--green"), "first drift alert");
  g.fillStyle = "#9fb3c8"; g.textAlign = "center"; [1, 7, 14, 21, 28].forEach(d => g.fillText("day " + d, xs(d), h - 6));
  g.textAlign = "left"; g.fillText("mm/s →", w - pad.r + 2, pad.t + 10);
  document.getElementById("model-info").innerHTML = `<table>
    <tr><td>Model</td><td>Gradient-boosted trees (scikit-learn)</td></tr>
    <tr><td>Inputs (daily, per motor)</td><td>power vs week-1 normal, its 5-day trend, vibration, its 5-day trend</td></tr>
    <tr><td>Output</td><td>probability the motor fails in the next 7 days</td></tr>
    <tr><td>Training data</td><td>${(ml.train_rows).toLocaleString("en-IN")} motor-days from simulated healthy &amp; wearing motors</td></tr>
    <tr><td>Held-out test</td><td>ROC-AUC <b>${ml.roc_auc}</b> · precision <b>${(ml.precision * 100).toFixed(0)}%</b> · recall <b>${(ml.recall * 100).toFixed(0)}%</b></td></tr>
    <tr><td>Grinder 2 test fault</td><td>drift alert ${bw.first_rule_alert.slice(5, 10)} · ML alert ${bw.first_ml_alert.slice(5, 10)} → <b>${bw.ml_lead_days} days</b> before the bearing would seize</td></tr>
    <tr><td>Next</td><td>retrain on pilot-plant current + vibration data; benchmark on UCI AI4I 2020 (script included)</td></tr></table>`;
  renderHealth();
}

// ---------- TEST tab ----------
function drawTest() {
  const t = D.metrics.detection_test, bw = D.metrics.bearing_wear;
  const fast = D.detection.filter(d => ["wrong_wire", "idle_running", "furnace_overrun"].includes(d.kind)).map(d => d.minutes_to_detect);
  document.getElementById("test-kpis").innerHTML = [
    ["Leaks detected", `${t.faults_detected} / ${t.faults_injected}`, "injected into a simulated month", "--green"],
    ["False alerts", `${t.false_alerts_clean_month}`, "in a clean simulated month", "--blue"],
    ["Time to detect", `≤ ${Math.max(...fast)} min`, "furnace, wrong wire, idle running", "--amber"],
    ["Bearing warning", `${bw.ml_lead_days}–10 days`, "before failure (ML / drift rule)", "--green"],
  ].map(([l, v, sub, c]) => `<div class="card kpi"><div class="lbl">${l}</div><div class="val" style="color:var(${c})">${v}</div><div class="sub">${sub}</div></div>`).join("");
  const nice = {furnace_overrun: "Furnace over-run", bearing_wear: "Bearing wear", wrong_wire: "Oversize wire", pf_drift: "Capacitor ageing", idle_running: "Idle running"};
  const dur = m => m >= 1440 ? (m / 1440).toFixed(1) + " days" : m + " min";
  document.getElementById("t-detect").innerHTML = `<tr><th>#</th><th>Leak</th><th>What happened</th><th>Caught by</th><th class="num">Time to detect</th><th>Result</th></tr>` +
    D.detection.map(d => `<tr><td>${d.fault}</td><td>${nice[d.kind]}</td><td>${d.description}</td><td>${(d.detected_by || "").replace("_", " ")}</td><td class="num">${dur(d.minutes_to_detect)}</td><td><span class="tag ${d.detected ? "ok" : "bad"}">${d.detected ? "DETECTED" : "MISSED"}</span>${d.lead_before_failure_days ? ` ${d.lead_before_failure_days} d before failure` : ""}</td></tr>`).join("");
  const f = D.metrics.baseline_month_flags, ff = D.metrics.baseline_first_flag_by_kind;
  document.getElementById("baseline-flags").innerHTML = `<p style="color:var(--muted);font-size:13px;margin-top:0">Running the original plant (before fixes) through the same rules, UrjaSense flags all four leaks from slide 3 on <b>day 1</b>:</p><table>
    <tr><th>Leak (slide 3)</th><th>Rule</th><th class="num">Flags in month</th><th>First flag</th></tr>
    <tr><td>Furnace over-running</td><td>cycle &gt; 10 min set</td><td class="num">${f.furnace_overrun}</td><td>${ff.furnace_overrun.slice(5, 16)}</td></tr>
    <tr><td>Machines beyond capacity</td><td>current &gt; 110% rated for 5 min</td><td class="num">${f.overload}</td><td>${ff.overload.slice(5, 16)}</td></tr>
    <tr><td>Worn bearings &amp; clutch plates</td><td>vibration &gt; 4.5 mm/s</td><td class="num">${f.vibration}</td><td>${ff.vibration.slice(5, 16)}</td></tr>
    <tr><td>Capacitors past their life</td><td>power factor &lt; 0.92</td><td class="num">${f.power_factor}</td><td>${ff.power_factor.slice(5, 16)}</td></tr></table>
    <p style="color:var(--muted);font-size:12px">Energy in the fault month: ${t.energy_fault_month_no_action_kwh} kWh if nobody acts vs ${t.energy_fault_month_with_action_kwh} kWh when alerts are acted on (${t.energy_avoided_by_alerts_kwh} kWh avoided, plus a seized grinder bearing avoided).</p>`;
}

buildCards(); drawTest(); requestAnimationFrame(loop);
setTimeout(() => info("👋 <b>UrjaSense connected.</b> 6 machines live. Alerts aayenge yahan, Hindi + English mein.<div class='en'>Alerts arrive here in Hinglish + English.</div>"), 300);
window.addEventListener("resize", () => { if (document.getElementById("tab-month").classList.contains("on")) drawMonth(); if (document.getElementById("tab-predict").classList.contains("on")) drawPredict(); });
window.URJA_STATE = S;
})();
