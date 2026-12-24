/* Portafoglio – PWA in sola lettura. Decifra data.enc (AES-GCM, chiave PBKDF2) e calcola i KPI sul dispositivo. */
"use strict";

const HZ = ["1D", "1W", "1M", "3M", "6M", "YTD", "1Y", "2Y"];
const HZ_LBL = { "1D": "1G", "1W": "1S", "1Y": "1A", "2Y": "2A" };      // etichette come nell'app sul PC
const TABS = [["andamento", "Andamento", "M3 17l6-6 4 4 8-9M15 6h6v6"], ["titoli", "Titoli", "M5 20V11M12 20V4M19 20v-6"],
  ["settori", "Settori", "M12 3a9 9 0 1 0 9 9h-9zM16 3.5A9 9 0 0 1 20.5 8H16z"], ["rischio", "Rischio", "M4 18a9 9 0 1 1 16 0M12 14l4-5"],
  ["portafoglio", "Portafoglio", "M3 8h18v12H3zM8 8V5h8v3M3 13h18"]];
// stati: colori di stato riservati, sempre con etichetta testuale accanto
const REGIME_STYLE = { "calma": ["#53c556", "Calma"], "normale": ["#9aa3af", "Normale"],
  "agitata": ["#fbb315", "Agitata"], "molto agitata": ["#e5484d", "Molto agitata"] };
// colore per settore: posizione fissa (segue l'entità, non la classifica)
const SECTOR_ORDER = ["Tech/Growth", "Energy", "Difesa", "Banche", "Utility", "Oro/Commodities", "Pharma",
  "Beni di consumo", "Assicurazioni", "Industriali", "Telecom", "Altro"];
const KEY_PW = "pf.pw", KEY_UI = "pf.ui", KEY_WAIT = "pf.wait";
const WAIT_MS = 10 * 60e3;          // dopo «Ricalcola» la PWA controlla i dati nuovi per 10 minuti

const S = { data: null, hz: "1M", tab: "andamento", unit: "pct", sort: "pct", sortSect: "pct", showClosed: false,
  hidden: new Set(), loadedAt: 0 };

const $ = (id) => document.getElementById(id);
const store = {
  get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage non disponibile */ } },
  del(k) { try { localStorage.removeItem(k); } catch (e) { /* */ } },
};

// ------------------------------------------------------------------ formattazione
// separatore delle migliaia anche a 4 cifre (Intl it-IT non lo mette: minimumGroupingDigits = 2)
const nf0 = { format: (x) => (x < 0 ? "-" : "") + Math.round(Math.abs(x)).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".") };
const nf2 = new Intl.NumberFormat("it-IT", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const eur = (x) => (x == null || isNaN(x)) ? "–" : nf0.format(x) + " €";
const seur = (x) => (x == null || isNaN(x)) ? "–" : (x > 0 ? "+" : x < 0 ? "−" : "") + nf0.format(Math.abs(x)) + " €";
const spct = (x) => (x == null || isNaN(x)) ? "–" : (x > 0 ? "+" : x < 0 ? "−" : "") + nf2.format(Math.abs(x * 100)) + "%";
const pct = (x) => (x == null || isNaN(x)) ? "–" : nf2.format(x * 100) + "%";
const cls = (x) => x > 0 ? "up" : x < 0 ? "down" : "";
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const shortT = (t) => t.replace(/\.(MI|AS|DE|PA|L|SW|MC|BR|CO)$/, "");

// ------------------------------------------------------------------ cifratura
const b64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
async function decryptEnvelope(text, pw) {
  const e = JSON.parse(text);
  const base = await crypto.subtle.importKey("raw", new TextEncoder().encode(pw), "PBKDF2", false, ["deriveKey"]);
  const key = await crypto.subtle.deriveKey({ name: "PBKDF2", salt: b64(e.salt), iterations: e.it, hash: "SHA-256" },
    base, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
  const raw = await crypto.subtle.decrypt({ name: "AES-GCM", iv: b64(e.iv) }, key, b64(e.ct));
  const stream = new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"));
  return JSON.parse(await new Response(stream).text());
}

async function load(pw) {
  let resp = null;
  try { resp = await fetch("data.enc?ts=" + Date.now(), { cache: "no-store" }); if (!resp.ok) resp = null; }
  catch (e) { resp = null; }
  if (!resp && "caches" in window) resp = await caches.match("data.enc", { ignoreSearch: true });
  if (!resp) throw new Error("Dati non raggiungibili e nessuna copia offline.");
  const data = await decryptEnvelope(await resp.text(), pw);
  S.data = prepare(data);
  S.loadedAt = Date.now();
}

// ------------------------------------------------------------------ calcoli
function prepare(d) {
  d.n = d.date.length;
  d.tick = Object.keys(d.titoli);
  const sect = [...new Set(d.tick.map((t) => d.titoli[t].settore))];
  d.sectors = sect.sort((a, b) => rankSect(a) - rankSect(b) || a.localeCompare(b));
  d.dateIdx = Object.fromEntries(d.date.map((x, i) => [x, i]));
  return d;
}
const rankSect = (s) => { const i = SECTOR_ORDER.indexOf(s); return i < 0 ? 99 : i; };
function sectColor(s) {
  const i = rankSect(s);                     // 8 colori categoriali, oltre: grigio
  return i < 8 ? `var(--s${i + 1})` : "var(--other)";
}

function agg(tickers, field, i) { let s = 0; for (const t of tickers) s += S.data.titoli[t][field][i] || 0; return s; }

/* Serie giornaliera cumulata dall'inizio dell'orizzonte: P&L € e rendimento time-weighted. */
function dailySeries(tickers, hz) {
  const d = S.data, s = d.orizzonti[hz] ?? 0, out = { x: [], eur: [], pct: [] };
  let c = 0, g = 1;
  for (let i = s; i < d.n; i++) {
    if (i > s) {
      const p = agg(tickers, "pnl", i), b = agg(tickers, "base", i);
      c += p; g *= 1 + (b > 0 ? p / b : 0);
    }
    out.x.push(d.date[i]); out.eur.push(c); out.pct.push(g - 1);
  }
  return out;
}

/* Serie intraday (15 min) per 1D e 1W; base = chiusura giornaliera precedente, flussi del giorno sottratti. */
function intradaySeries(tickers, hz) {
  const d = S.data, I = d.intraday;
  if (!I || !I.t || I.t.length < 2) return null;
  const days = [...new Set(I.giorno)];
  const want = hz === "1D" ? days.slice(-1) : days;
  const firstDay = want[0];
  let bi = d.dateIdx[firstDay];
  bi = bi == null ? d.date.filter((x) => x < firstDay).length - 1 : bi - 1;
  if (bi < 0) return null;
  const V0 = agg(tickers, "v", bi);
  const flowsUpTo = {}, buysUpTo = {};
  let cf = 0, cb = 0;
  for (const g of days) {
    const i = d.dateIdx[g];
    if (i != null && i > bi && want.includes(g)) {
      cf += agg(tickers, "f", i);
      for (const t of tickers) { const f = d.titoli[t].f[i] || 0; if (f > 0) cb += f; }
    }
    flowsUpTo[g] = cf; buysUpTo[g] = cb;
  }
  const out = { x: [], eur: [], pct: [], intraday: true };
  for (let k = 0; k < I.t.length; k++) {
    if (!want.includes(I.giorno[k])) continue;
    let v = 0; for (const t of tickers) v += (I.v[t] ? I.v[t][k] : 0) || 0;
    const pnl = v - V0 - flowsUpTo[I.giorno[k]];
    const den = V0 + buysUpTo[I.giorno[k]];
    out.x.push(I.t[k] * 1000); out.eur.push(pnl); out.pct.push(den > 0 ? pnl / den : 0);
  }
  if (out.x.length < 2) return null;
  out.x.unshift(out.x[0] - 15 * 60 * 1000); out.eur.unshift(0); out.pct.unshift(0);
  return out;
}

function series(tickers, hz) {
  return (hz === "1D" || hz === "1W") ? (intradaySeries(tickers, hz) || dailySeries(tickers, hz)) : dailySeries(tickers, hz);
}

/* KPI di periodo per un insieme di titoli (usati da tabelle e intestazione). */
function periodStats(tickers, hz) {
  const d = S.data, s = d.orizzonti[hz] ?? 0;
  let c = 0, g = 1;
  for (let i = s + 1; i < d.n; i++) {
    const p = agg(tickers, "pnl", i), b = agg(tickers, "base", i);
    c += p; g *= 1 + (b > 0 ? p / b : 0);
  }
  return { eur: c, pct: g - 1, v: agg(tickers, "v", d.n - 1), v0: agg(tickers, "v", s) };
}

// ------------------------------------------------------------------ grafico SVG
const SVGNS = "http://www.w3.org/2000/svg";
function el(tag, attrs, parent) {
  const e = document.createElementNS(SVGNS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function niceTicks(lo, hi, n) {
  if (lo === hi) { lo -= 1; hi += 1; }
  const span = hi - lo, step0 = span / n, mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || 10 * mag;
  const t = []; for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-12; v += step) t.push(+v.toFixed(12));
  return t;
}
function fmtX(x, hz, isTime) {
  const dte = isTime ? new Date(x) : new Date(x + "T12:00:00");
  if (hz === "1D") return dte.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit" });
  if (hz === "1W") return dte.toLocaleDateString("it-IT", { weekday: "short", day: "numeric" });
  if (["1Y", "2Y"].includes(hz)) return dte.toLocaleDateString("it-IT", { month: "short", year: "2-digit" });
  return dte.toLocaleDateString("it-IT", { day: "numeric", month: "short" });
}
function fmtTip(x, isTime) {
  const dte = isTime ? new Date(x) : new Date(x + "T12:00:00");
  return isTime ? dte.toLocaleString("it-IT", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
    : dte.toLocaleDateString("it-IT", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
}

/**
 * lines: [{name, color, y:[], width}] tutte sulla stessa x.
 * Un solo asse y; linea dello zero marcata; crosshair + tooltip al tocco.
 */
function lineChart(host, x, lines, opt) {
  host.innerHTML = "";
  const W = host.clientWidth || 600, H = host.clientHeight || 300;
  const m = { l: 8, r: 58, t: 10, b: 26 };
  const isTime = typeof x[0] === "number";
  const ys = lines.flatMap((l) => l.y).filter((v) => v != null && isFinite(v));
  let lo = Math.min(0, ...ys), hi = Math.max(0, ...ys);
  const pad = (hi - lo) * 0.06 || 1; lo -= pad; hi += pad;
  const ticks = niceTicks(lo, hi, 5); lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]);
  // x: tempo reale per l'intraday (le notti non vengono compresse: si usa l'indice per evitare buchi)
  const n = x.length, X = (i) => m.l + (W - m.l - m.r) * (n <= 1 ? 0 : i / (n - 1));
  const Y = (v) => m.t + (H - m.t - m.b) * (1 - (v - lo) / (hi - lo));
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opt.label || "grafico" }, host);
  for (const t of ticks) {
    el("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), stroke: t === 0 ? "var(--axis)" : "var(--grid)",
      "stroke-width": t === 0 ? 1.5 : 1 }, svg);
    const tx = el("text", { x: W - m.r + 6, y: Y(t) + 4, fill: "var(--ink2)", "font-size": 12,
      style: "font-variant-numeric: tabular-nums" }, svg);
    tx.textContent = opt.fmtY(t, true);
  }
  // etichette x: ~5, senza sovrapposizioni
  const nx = Math.max(2, Math.min(6, Math.floor((W - m.l - m.r) / 90)));
  let lastLbl = null;
  for (let k = 0; k < nx; k++) {
    const i = Math.round(k * (n - 1) / (nx - 1));
    const lbl = fmtX(x[i], opt.hz, isTime);
    if (lbl === lastLbl) continue; lastLbl = lbl;
    const tx = el("text", { x: X(i), y: H - 6, fill: "var(--ink2)", "font-size": 12,
      "text-anchor": k === 0 ? "start" : k === nx - 1 ? "end" : "middle" }, svg);
    tx.textContent = lbl;
  }
  if (lines.length === 1 && n > 1 && lines[0].y.every((v) => v != null && isFinite(v))) {
    const y0 = Y(0), pts = lines[0].y.map((v, i) => X(i).toFixed(1) + " " + Y(v).toFixed(1)).join("L");
    el("path", { d: `M${X(0)} ${y0}L${pts}L${X(n - 1)} ${y0}Z`, fill: lines[0].color, "fill-opacity": .14 }, svg);
  }
  for (const l of lines) {
    let dstr = "", pen = false;
    l.y.forEach((v, i) => {
      if (v == null || !isFinite(v)) { pen = false; return; }
      dstr += (pen ? "L" : "M") + X(i).toFixed(1) + " " + Y(v).toFixed(1); pen = true;
    });
    el("path", { d: dstr, fill: "none", stroke: l.color, "stroke-width": l.width || (lines.length === 1 ? 2.4 : 2), "stroke-linejoin": "round",
      "stroke-linecap": "round" }, svg);
  }
  // valore finale etichettato (solo con una serie)
  if (lines.length === 1 && n > 1) {
    const v = lines[0].y[n - 1];
    el("circle", { cx: X(n - 1), cy: Y(v), r: 4, fill: lines[0].color, stroke: "var(--surface)", "stroke-width": 2 }, svg);
  }
  // crosshair + tooltip
  const cross = el("line", { y1: m.t, y2: H - m.b, stroke: "var(--axis)", "stroke-width": 1, visibility: "hidden" }, svg);
  const dots = lines.map((l) => el("circle", { r: 4, fill: l.color, stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" }, svg));
  const tip = document.createElement("div"); tip.className = "tip"; host.appendChild(tip);
  const hit = el("rect", { x: m.l, y: 0, width: W - m.l - m.r, height: H, fill: "transparent" }, svg);
  const move = (ev) => {
    const r = svg.getBoundingClientRect();
    const px = (ev.touches ? ev.touches[0].clientX : ev.clientX) - r.left;
    const i = Math.max(0, Math.min(n - 1, Math.round((px - m.l) / (W - m.l - m.r) * (n - 1))));
    cross.setAttribute("x1", X(i)); cross.setAttribute("x2", X(i)); cross.setAttribute("visibility", "visible");
    lines.forEach((l, k) => {
      const v = l.y[i]; if (v == null) { dots[k].setAttribute("visibility", "hidden"); return; }
      dots[k].setAttribute("cx", X(i)); dots[k].setAttribute("cy", Y(v)); dots[k].setAttribute("visibility", "visible");
    });
    const rows = lines.map((l) => ({ l, v: l.y[i] })).filter((o) => o.v != null).sort((a, b) => b.v - a.v);
    tip.innerHTML = `<div class="small">${esc(fmtTip(x[i], isTime))}</div>` + rows.map((o) =>
      `<div class="row"><span>${lines.length > 1 ? `<span class="sw" style="background:${o.l.color}"></span>${esc(o.l.name)}` : ""}</span><b class="${cls(o.v)}">${opt.fmtY(o.v)}</b></div>`
      + (opt.extra ? opt.extra(i, o.l) : "")).join("");
    tip.style.display = "block";
    const tw = tip.offsetWidth, left = X(i) + 12 + tw > W ? X(i) - 12 - tw : X(i) + 12;
    tip.style.left = Math.max(0, left) + "px"; tip.style.top = "6px";
  };
  const hide = () => { tip.style.display = "none"; cross.setAttribute("visibility", "hidden"); dots.forEach((d) => d.setAttribute("visibility", "hidden")); };
  hit.addEventListener("pointermove", move); hit.addEventListener("pointerdown", move);
  hit.addEventListener("pointerleave", hide); hit.addEventListener("pointercancel", hide);
}

// ------------------------------------------------------------------ viste
const openTickers = () => S.data.tick.filter((t) => S.data.titoli[t].aperto);
const activeTickers = (hz) => {               // titoli presenti in qualche momento del periodo
  const d = S.data, s = d.orizzonti[hz] ?? 0;
  return d.tick.filter((t) => { const T = d.titoli[t]; for (let i = s; i < d.n; i++) if (T.v[i] || T.pnl[i]) return true; return false; });
};
const hzLabel = (hz) => ({ "1D": "oggi", "1W": "1 settimana", "1M": "1 mese", "3M": "3 mesi", "6M": "6 mesi", "YTD": "da inizio anno", "1Y": "1 anno", "2Y": "2 anni" }[hz]);

function renderHeader() {
  const d = S.data, all = d.tick;
  const st = periodStats(all, S.hz), open = openTickers();
  const cost = open.reduce((s, t) => s + (d.titoli[t].costo_eur || 0), 0), pl = agg(open, "v", d.n - 1) - cost;
  $("total").textContent = eur(st.v);
  const now = new Date(), iso = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map((x) => String(x).padStart(2, "0")).join("-");
  const kpi = (l, e, p) => `<div><span class="lbl">${l}</span><b class="${cls(e)}">${seur(e)} · ${spct(p)}</b></div>`;
  const day = periodStats(all, "1D");
  $("kpis").innerHTML = kpi(d.date[d.n - 1] === iso ? "Oggi" : "Ultima seduta", day.eur, day.pct)
    + (S.hz === "1D" ? "" : kpi(hzLabel(S.hz)[0].toUpperCase() + hzLabel(S.hz).slice(1), st.eur, st.pct))
    + kpi("Rispetto al costo", pl, cost ? pl / cost : null);
  const gen = new Date(d.generato);
  const age = (Date.now() - gen) / 3600e3;
  $("stamp").innerHTML = `Prezzi aggiornati ${gen.toLocaleString("it-IT", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}`
    + ` · ultima seduta ${new Date(d.date[d.n - 1] + "T12:00:00").toLocaleDateString("it-IT")}`;
  const w = [];
  const wd = new Date().getDay();
  if (age > 26 && wd >= 2 && wd <= 6) w.push(`Dati vecchi di ${Math.round(age)} ore: controlla che l'aggiornamento automatico su GitHub sia attivo.`);
  const hr = new Date().getHours();
  if (age > 0.75 && age <= 26 && wd >= 1 && wd <= 5 && hr >= 9 && hr < 22)
    w.push(`🕒 Prezzi di ${age < 2 ? Math.round(age * 60) + " minuti" : Math.round(age) + " ore"} fa: l'aggiornamento automatico è in ritardo. Premi Ricalcola per averli aggiornati.`);
  if (d.mancanti && d.mancanti.length) w.push(`⚠️ <b>Totale incompleto</b>: Yahoo non ha dato i prezzi di ${esc(d.mancanti.join(", "))}. Premi Ricalcola tra qualche minuto.`);
  if (d.non_aggiornati && d.non_aggiornati.length) w.push(`🕒 Prezzo non aggiornato, uso l'ultimo valido: ${esc(d.non_aggiornati.map((x) => x.t + (x.data ? " (" + x.data.slice(8) + "/" + x.data.slice(5, 7) + ")" : "")).join(", "))}.`);
  if (d.provvisori && d.provvisori.length) w.push(`⏳ Importi provvisori: ${esc(d.provvisori.join(", ").replace(/(\d{4})-(\d\d)-(\d\d)/g, "$3/$2/$1"))}.`);
  $("warns").innerHTML = w.map((x) => `<div class="warn">${x}</div>`).join("");
  document.querySelectorAll(".hzlbl").forEach((e) => e.textContent = hzLabel(S.hz));
}

function renderPortChart() {
  const d = S.data, sr = series(d.tick, S.hz);
  const y = S.unit === "pct" ? sr.pct : sr.eur;
  $("t-chart").textContent = `Andamento · ${hzLabel(S.hz)}`;
  lineChart($("c-port"), sr.x, [{ name: "Portafoglio", color: "var(--line)", y }], {
    hz: S.hz, label: "Andamento del portafoglio",
    fmtY: (v, axis) => S.unit === "pct" ? (axis ? nf2.format(v * 100).replace(/,00$/, "") + "%" : spct(v)) : (axis ? compactEur(v) : seur(v)),
    extra: (i) => `<div class="row small"><span></span><span>${S.unit === "pct" ? seur(sr.eur[i]) : spct(sr.pct[i])}</span></div>`,
  });
  $("c-port-note").textContent = (sr.intraday ? "Dati ogni 15 minuti, " : "Chiusure giornaliere, ")
    + (S.unit === "pct" ? "rendimento time-weighted (esclude l'effetto di acquisti e vendite)." : "P&L cumulato in € (esclude il denaro versato o prelevato).")
    + " Dividendi lordi inclusi.";
}
/* Titoli che hanno contribuito di più (in €) nel periodo, compresi quelli venduti; composizione per settore. */
function renderMovers() {
  const d = S.data;
  const r = activeTickers(S.hz).map((t) => ({ t, e: periodStats([t], S.hz).eur })).sort((a, b) => b.e - a.e);
  const top = r.filter((x) => x.e > 0).slice(0, 4), bot = r.filter((x) => x.e < 0).slice(-4);
  const mx = Math.max(...top.concat(bot).map((x) => Math.abs(x.e)), 1);
  const row = (x) => `<div class="mv"><b>${esc(shortT(x.t))}</b><div class="track"><i style="width:${Math.abs(x.e) / mx * 100}%;background:${x.e > 0 ? "var(--up)" : "var(--down)"}"></i></div><span class="${cls(x.e)}">${seur(x.e)}</span></div>`;
  $("movers").innerHTML = top.concat(bot).map(row).join("") || `<div class="small">Nessuna variazione nel periodo.</div>`;
  const tot = agg(d.tick, "v", d.n - 1);
  const c = d.sectors.map((s) => ({ s, v: agg(openTickers().filter((t) => d.titoli[t].settore === s), "v", d.n - 1) })).filter((x) => x.v > 0).sort((a, b) => b.v - a.v);
  $("comp").innerHTML = `<div class="comp">` + c.map((x) => `<i style="flex:${x.v / tot} 0 0;background:${sectColor(x.s)}"></i>`).join("") + `</div>`
    + c.map((x) => `<div class="cl"><span><span class="sw" style="background:${sectColor(x.s)}"></span>${esc(x.s)}</span><b>${pct(x.v / tot)}</b></div>`).join("");
}
const compactEur = (v) => Math.abs(v) >= 1e6 ? nf2.format(v / 1e6) + " M" : Math.abs(v) >= 1e3 ? nf0.format(v / 1e3) + "k" : nf0.format(v);

function diverBar(x, maxAbs) {
  const w = maxAbs > 0 ? Math.min(50, Math.abs(x) / maxAbs * 50) : 0;
  const left = x >= 0 ? 50 : 50 - w;
  return `<div class="bc"><div class="z"></div><div class="b" style="left:${left}%;width:${w}%;background:${x >= 0 ? "var(--up)" : "var(--down)"}"></div></div>`;
}

function renderTitoli() {
  const d = S.data;
  const tick = S.showClosed ? activeTickers(S.hz) : openTickers();
  const rows = tick.map((t) => ({ t, T: d.titoli[t], ...periodStats([t], S.hz) }));
  const key = S.sort;
  rows.sort((a, b) => b[key] - a[key]);
  const maxAbs = Math.max(...rows.map((r) => Math.abs(r[key])), 1e-9);
  const thS = (k, l) => `<th class="sort ${S.sort === k ? "on" : ""}" data-s="${k}">${l}${S.sort === k ? " ▾" : ""}</th>`;
  const tot = periodStats(tick, S.hz);
  $("t-titoli").innerHTML = `<thead><tr><th>Titolo</th>${thS("eur", "P&amp;L €")}${thS("pct", "P&amp;L %")}<th class="barcell"></th><th>Valore</th></tr></thead><tbody>`
    + rows.map((r) => `<tr class="${r.T.aperto ? "" : "closed"}"><td><b>${esc(shortT(r.t))}</b><span class="sub">${esc(r.T.settore)}${r.T.aperto ? "" : " · venduto"}</span></td>`
      + `<td class="${cls(r.eur)}">${seur(r.eur)}</td><td class="${cls(r.pct)}">${spct(r.pct)}</td>`
      + `<td class="barcell">${diverBar(r[key], maxAbs)}</td><td>${eur(r.v)}</td></tr>`).join("")
    + `</tbody><tfoot><tr><td><b>Totale</b></td><td class="${cls(tot.eur)}"><b>${seur(tot.eur)}</b></td><td class="${cls(tot.pct)}"><b>${spct(tot.pct)}</b></td><td></td><td><b>${eur(tot.v)}</b></td></tr></tfoot>`;
  $("t-titoli").querySelectorAll("th.sort").forEach((th) => th.onclick = () => { S.sort = th.dataset.s; syncToggles(); renderTitoli(); saveUI(); });
}

function sectorTickers(s, hz) { return activeTickers(hz).filter((t) => S.data.titoli[t].settore === s); }

function renderSettori() {
  const d = S.data, hz = S.hz;
  const sects = d.sectors.filter((s) => sectorTickers(s, hz).length);
  const tot = periodStats(d.tick, hz);
  const lines = [], xs = [];
  let x = null;
  for (const s of sects) {
    const sr = series(sectorTickers(s, hz), hz);
    if (!x) x = sr.x;
    if (S.hidden.has(s)) continue;
    lines.push({ name: s, color: sectColor(s), y: sr.pct.slice(0, x.length) });
  }
  lineChart($("c-sect"), x || [], lines, { hz, label: "Rendimento per settore",
    fmtY: (v, axis) => axis ? nf2.format(v * 100).replace(/,00$/, "") + "%" : spct(v) });
  $("leg-sect").innerHTML = sects.map((s) => `<button data-s="${esc(s)}" aria-pressed="${!S.hidden.has(s)}" class="${S.hidden.has(s) ? "off" : ""}"><span class="sw" style="background:${sectColor(s)}"></span>${esc(s)}</button>`).join("")
    + `<span class="small">tocca per nascondere</span>`;
  $("leg-sect").querySelectorAll("[data-s]").forEach((e) => e.onclick = () => {
    const s = e.dataset.s; S.hidden.has(s) ? S.hidden.delete(s) : S.hidden.add(s); renderSettori();
  });
  const rows = sects.map((s) => { const tk = sectorTickers(s, hz); return { s, n: tk.filter((t) => d.titoli[t].aperto).length, ...periodStats(tk, hz) }; });
  rows.sort((a, b) => b[S.sortSect] - a[S.sortSect]);
  const maxAbs = Math.max(...rows.map((r) => Math.abs(r[S.sortSect])), 1e-9);
  const thS = (k, l) => `<th class="sort ${S.sortSect === k ? "on" : ""}" data-s="${k}">${l}${S.sortSect === k ? " ▾" : ""}</th>`;
  $("t-settori").innerHTML = `<thead><tr><th>Settore</th>${thS("eur", "P&amp;L €")}${thS("pct", "P&amp;L %")}<th class="barcell"></th><th>Peso</th><th>Valore</th></tr></thead><tbody>`
    + rows.map((r) => `<tr><td><span class="sw" style="background:${sectColor(r.s)}"></span><b>${esc(r.s)}</b><span class="sub">${r.n ? r.n + (r.n === 1 ? " titolo" : " titoli") : "venduto nel periodo"}</span></td>`
      + `<td class="${cls(r.eur)}">${seur(r.eur)}</td><td class="${cls(r.pct)}">${spct(r.pct)}</td><td class="barcell">${diverBar(r[S.sortSect], maxAbs)}</td>`
      + `<td>${pct(tot.v ? r.v / tot.v : 0)}</td><td>${eur(r.v)}</td></tr>`).join("") + "</tbody>";
  $("t-settori").querySelectorAll("th.sort").forEach((th) => th.onclick = () => { S.sortSect = th.dataset.s; syncToggles(); renderSettori(); saveUI(); });
}

function renderPortafoglio() {
  const d = S.data, last = d.n - 1, prev = Math.max(0, d.n - 2);
  const tick = openTickers();
  const tot = agg(tick, "v", last);
  const rows = tick.map((t) => {
    const T = d.titoli[t], v = T.v[last], b = T.base[last], p = T.pnl[last];
    return { t, T, v, w: tot ? v / tot : 0, carico: T.costo_eur, upl: v - T.costo_eur,
      uplp: T.costo_eur > 0 ? v / T.costo_eur - 1 : null, d1: b > 0 ? p / b : 0 };
  }).sort((a, b) => b.v - a.v);
  const sumC = rows.reduce((s, r) => s + r.carico, 0);
  const fmtPx = (T) => T.ultimo && T.ultimo.prezzo != null ? nf2.format(T.ultimo.prezzo) + " " + (T.ccy === "EUR" ? "€" : T.ccy) : "–";
  $("t-port").innerHTML = `<thead><tr><th>Titolo</th><th>Quantità</th><th>Prezzo</th><th>Oggi</th><th>Valore</th><th>Peso</th><th>Carico</th><th>P&amp;L da carico</th></tr></thead><tbody>`
    + rows.map((r) => `<tr><td><b>${esc(shortT(r.t))}</b><span class="sub">${esc(r.T.nome || r.T.settore)}</span></td>`
      + `<td>${nf0.format(r.T.qty)}</td><td>${fmtPx(r.T)}<span class="sub">${r.T.ultimo && r.T.ultimo.data ? new Date(r.T.ultimo.data + "T12:00:00").toLocaleDateString("it-IT", { day: "numeric", month: "short" }) + (r.T.ultimo.ora ? " · " + r.T.ultimo.ora : "") : ""}</span></td>`
      + `<td class="${cls(r.d1)}">${spct(r.d1)}</td><td>${eur(r.v)}</td><td>${pct(r.w)}</td><td>${eur(r.carico)}</td>`
      + `<td class="${cls(r.upl)}">${seur(r.upl)}<span class="sub">${spct(r.uplp)}</span></td></tr>`).join("")
    + `</tbody><tfoot><tr><td><b>Totale</b></td><td></td><td></td><td></td><td><b>${eur(tot)}</b></td><td>100%</td><td><b>${eur(sumC)}</b></td>`
    + `<td class="${cls(tot - sumC)}"><b>${seur(tot - sumC)}</b><span class="sub">${spct(sumC ? tot / sumC - 1 : null)}</span></td></tr></tfoot>`;
  $("p-upd").textContent = d.portafoglio_aggiornato ? "Portafoglio pubblicato il " + new Date(d.portafoglio_aggiornato).toLocaleString("it-IT", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
  void prev;
}

const fmtD = (s) => new Date(s + "T12:00:00").toLocaleDateString("it-IT", { day: "numeric", month: "short", year: "numeric" });
const sedute = (n) => {
  if (n == null) return "–";
  const m = n / 21, mt = m < 1 ? (Math.round(m * 10) / 10).toString().replace(".", ",") : nf0.format(m);
  return `${nf0.format(n)} sedute (~${mt} ${mt === "1" ? "mese" : "mesi"})`;
};

const ogni = (m) => {
  if (m == null) return "–";
  if (m < 1) { const n = Math.max(1, Math.round(m * 21)); return n === 1 ? "ogni seduta" : `${n} sedute`; }
  const k = Math.round(m); return k === 1 ? "1 mese" : `${k} mesi`;
};

function renderRischio() {
  const rk = S.data.rischio;
  $("r-empty").classList.toggle("hidden", !!rk);
  $("r-body").classList.toggle("hidden", !rk);
  if (!rk) return;
  $("r-since").textContent = `composizione attuale dal ${fmtD(rk.dal)}`;
  const v20 = rk.vol["20"], st = REGIME_STYLE[rk.regime] || ["#9aa3af", rk.regime || "–"];
  const g = rk.garch;
  $("r-regime").innerHTML =
    `<div class="badge"><span class="dot" style="background:${st[0]}"></span>${esc(st[1])}</div>`
    + `<div class="kv">`
    + `<div><span>Volatilità 20 sedute</span><b>${pct(v20.attuale)}</b><div class="track"><i style="width:${v20.percentile * 100}%;background:${st[0]}"></i></div><span>${nf0.format(v20.percentile * 100)}° percentile storico</span></div>`
    + (g ? `<div><span>Prevista prossime 20 sedute</span><b>${pct(g.term["20"])}</b><span>lungo periodo ${pct(g.lungo)} · emivita ${nf0.format(g.emivita)} sedute</span></div>` : "")
    + `<div><span>Dispersione (carta EWMS)</span><b>${rk.cc.dispersione.startsWith("fuori") ? "fuori limite" : rk.cc.dispersione.startsWith("in") ? "normale" : "sotto la norma"}</b><span>${rk.cc.fuori_60} sedute fuori limite su 60</span></div>`
    + `<div><span>Direzione (carta EWMA)</span><b>${rk.cc.media.startsWith("in") ? "in controllo" : rk.cc.media.includes("negativa") ? "deriva negativa" : "deriva positiva"}</b><span>media giornaliera rispetto al normale</span></div>`
    + `</div>`
    + `<div class="scroll"><table><thead><tr><th>Finestra</th><th>Oggi</th><th>Mediana</th><th>75°</th><th>Max</th><th>Percentile</th></tr></thead><tbody>`
    + Object.entries(rk.vol).map(([w, x]) => `<tr><td>${w} sedute</td><td><b>${pct(x.attuale)}</b></td><td>${pct(x.mediana)}</td><td>${pct(x.p75)}</td><td>${pct(x.max)}</td><td>${nf0.format(x.percentile * 100)}°</td></tr>`).join("")
    + `</tbody></table></div><div class="small" style="margin-top:6px">La volatilità è la parte prevedibile del rischio (si raggruppa nel tempo); la direzione dei prezzi no. Vista descrittiva, non un segnale operativo.</div>`;

  const dd = rk.dd;
  let ddHtml = `<div class="kv"><div><span>Distanza dal massimo</span><b class="${cls(dd.attuale)}">${spct(dd.attuale)}</b>`
    + `<span>${dd.picco ? "dal " + fmtD(dd.picco) + ` (${dd.sedute_dal_picco} sedute)` : "sul massimo"}</span></div>`;
  if (dd.minimo_episodio != null) ddHtml += `<div><span>Minimo dell'episodio</span><b class="down">${spct(dd.minimo_episodio)}</b><span>il ${fmtD(dd.data_minimo)} · fase: ${dd.fase}</span></div>`;
  ddHtml += `<div><span>Peggior calo dal ${new Date(rk.dal).getFullYear()}</span><b class="down">${spct(dd.max)}</b><span>stessa composizione</span></div></div>`;
  if (dd.n_rec) {
    const main = dd.fase === "risalita"
      ? `Sei <b>in risalita</b>. Nei ${dd.n_rec} cali passati arrivati almeno a questo livello, da quando la ripresa li ha riportati qui al nuovo massimo sono mancate in mediana <b>${sedute(dd.rec_su)}</b>${dd.n_rec > 1 ? ` (da ${dd.rec_su_min} a ${dd.rec_su_max})` : ""}.`
      : `Sei <b>in discesa</b>. Nei ${dd.n_rec} cali passati arrivati almeno a questo livello, da qui al nuovo massimo sono servite in mediana <b>${sedute(dd.rec_giu)}</b>, compresa l'eventuale ulteriore discesa.`;
    ddHtml += `<div class="note">${main} Più sotto di oggi nel ${pct(dd.quota_peggiori).replace(",00", "")} dei giorni. Pochi episodi: sono precedenti, non probabilità.</div>`;
  } else if (dd.attuale < -0.01) {
    ddHtml += `<div class="note">Nessun calo storico così profondo poi recuperato con questa composizione.</div>`;
  }
  $("r-dd").innerHTML = ddHtml;

  // grafico underwater sull'orizzonte scelto (1D e 1W mostrano 1 mese)
  const hz = (S.hz === "1D" || S.hz === "1W") ? "1M" : S.hz;
  const startDate = S.data.date[S.data.orizzonti[hz] ?? 0];
  const ds = rk.dd_serie, i0 = Math.max(0, ds.date.findIndex((x) => x >= startDate));
  lineChart($("c-dd"), ds.date.slice(i0), [{ name: "Drawdown", color: "var(--down)", y: ds.v.slice(i0) }], {
    hz, label: "Distanza dal massimo precedente",
    fmtY: (v, axis) => axis ? nf0.format(v * 100) + "%" : spct(v),
  });
  $("c-dd-note").textContent = "Composizione di oggi applicata ai prezzi passati (dividendi inclusi): descrive questo portafoglio, non il rendimento storico del conto."
    + (S.hz === "1D" || S.hz === "1W" ? " Per 1G e 1S è mostrato l'ultimo mese." : "");

  $("t-rar").innerHTML = `<thead><tr><th>Orizzonte</th><th>Rendimento</th><th>Frequenza</th><th>Una volta ogni</th></tr></thead><tbody>`
    + rk.rarita.map((x) => `<tr><td>${esc(x.orizzonte.replace(/^1 sedute$/, "1 seduta"))}</td><td class="${cls(x.rendimento)}">${spct(x.rendimento)}</td>`
      + `<td>${pct(x.frequenza)}<span class="sub">${x.lato === "calo" ? "cali" : "rialzi"} così o più ampi</span></td>`
      + `<td>${ogni(x.ogni_mesi)}</td></tr>`).join("") + "</tbody>";
  $("t-worst").innerHTML = `<thead><tr><th>Picco</th><th>Minimo</th><th>Calo</th><th>Recupero dal minimo</th></tr></thead><tbody>`
    + rk.peggiori.map((e) => `<tr><td>${fmtD(e.picco)}</td><td>${fmtD(e.minimo)}</td><td class="down">${spct(e.profondita)}</td>`
      + `<td>${e.recupero ? sedute(e.sedute_recupero) : "<b>in corso</b>"}</td></tr>`).join("") + "</tbody>";
}

function renderFooter() {
  $("foot").innerHTML = `${esc(S.data.note)}<br>P&amp;L % = rendimento time-weighted nel periodo (gli acquisti e le vendite non lo falsano). `
    + `Carico = costo in € registrato nell'app. Sola lettura: le operazioni si registrano nell'app sul PC.<br>`
    + `<a href="#" id="logout" style="color:var(--ink2)">Dimentica la passphrase su questo iPad</a>`;
  $("logout").onclick = (e) => { e.preventDefault(); store.del(KEY_PW); location.reload(); };
}

function render() {
  if (!S.data) return;
  renderHeader();
  for (const [k] of TABS) $("tab-" + k).classList.toggle("hidden", k !== S.tab);
  if (S.tab === "andamento") { renderPortChart(); renderMovers(); }
  if (S.tab === "titoli") renderTitoli();
  if (S.tab === "settori") renderSettori();
  if (S.tab === "portafoglio") renderPortafoglio();
  if (S.tab === "rischio") renderRischio();
  renderFooter();
}

// ------------------------------------------------------------------ controlli
function saveUI() { store.set(KEY_UI, JSON.stringify({ hz: S.hz, tab: S.tab, unit: S.unit, sort: S.sort, sortSect: S.sortSect })); }
function syncToggles() {
  document.querySelectorAll("#hz button").forEach((b) => b.classList.toggle("on", b.dataset.k === S.hz));
  document.querySelectorAll("#tabs button").forEach((b) => { const on = b.dataset.k === S.tab; b.classList.toggle("on", on); on ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"); });
  document.querySelectorAll("#unit button").forEach((b) => b.classList.toggle("on", b.dataset.u === S.unit));
  document.querySelectorAll("#sortby button").forEach((b) => b.classList.toggle("on", b.dataset.s === S.sort));
  document.querySelectorAll("#sortsect button").forEach((b) => b.classList.toggle("on", b.dataset.s === S.sortSect));
}
function setupControls() {
  try { Object.assign(S, JSON.parse(store.get(KEY_UI) || "{}")); } catch (e) { /* */ }
  $("hz").innerHTML = HZ.map((k) => `<button data-k="${k}">${HZ_LBL[k] || k}</button>`).join("");
  $("tabs").innerHTML = TABS.map(([k, l, i]) => `<button data-k="${k}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${i}"/></svg>${l}</button>`).join("");
  $("hz").onclick = (e) => { const b = e.target.closest("button"); if (!b) return; S.hz = b.dataset.k; syncToggles(); render(); saveUI(); };
  $("tabs").onclick = (e) => { const b = e.target.closest("button"); if (!b) return; S.tab = b.dataset.k; syncToggles(); render(); saveUI(); window.scrollTo(0, 0); };
  $("unit").onclick = (e) => { const b = e.target.closest("button"); if (!b) return; S.unit = b.dataset.u; syncToggles(); render(); saveUI(); };
  $("sortby").onclick = (e) => { const b = e.target.closest("button"); if (!b) return; S.sort = b.dataset.s; syncToggles(); render(); saveUI(); };
  $("sortsect").onclick = (e) => { const b = e.target.closest("button"); if (!b) return; S.sortSect = b.dataset.s; syncToggles(); render(); saveUI(); };
  $("showclosed").onchange = (e) => { S.showClosed = e.target.checked; render(); };
  $("refresh").onclick = () => refresh(true);
  setupRecalc();
  let rt; window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(render, 150); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (waiting()) checkRecalc();
    else if (Date.now() - S.loadedAt > 10 * 60e3) refresh(false);
  });
  syncToggles();
}

async function refresh(manual) {
  const pw = S.pw; if (!pw) return;
  const b = $("refresh"); b.disabled = true; b.textContent = "…";
  try { await load(pw); render(); }
  catch (e) { if (manual) alertBox("Aggiornamento non riuscito: " + e.message); }
  finally { b.disabled = false; b.textContent = "↻ Aggiorna"; }
}
// ------------------------------------------------------------------ ricalcolo su GitHub
/* La PWA non ha (e non deve avere) un token GitHub: «Ricalcola» apre la pagina del workflow, dove si tocca
   «Run workflow». Tornati qui, la PWA controlla ogni 20 secondi se GitHub ha pubblicato dati nuovi. */
function workflowUrl() {
  const host = location.hostname, seg = location.pathname.split("/").filter(Boolean)[0];
  if (!host.endsWith(".github.io") || !seg) return null;
  return `https://github.com/${host.split(".")[0]}/${seg}/actions/workflows/update.yml`;
}
function waiting() {
  try {
    const w = JSON.parse(store.get(KEY_WAIT) || "null");
    if (w && Date.now() - w.t < WAIT_MS) return w;
  } catch (e) { /* */ }
  store.del(KEY_WAIT);
  return null;
}
function recalcNote(html) {
  const n = $("recalc-note");
  n.classList.toggle("hidden", !html);
  n.innerHTML = html || "";
}
let recalcTimer = null;
function setupRecalc() {
  const url = workflowUrl(), b = $("recalc");
  if (!url) return;                                    // in locale o su un altro dominio: niente pulsante
  b.classList.remove("hidden");
  b.onclick = () => {
    store.set(KEY_WAIT, JSON.stringify({ gen: S.data ? S.data.generato : null, t: Date.now() }));
    recalcNote("Su GitHub tocca <b>Run workflow</b> → <b>Run workflow</b>. Poi torna qui: i dati si aggiornano da soli appena pronti (1–2 minuti).");
    window.open(url, "_blank", "noopener");
    startPolling();
  };
}
function startPolling() {
  clearInterval(recalcTimer);
  recalcTimer = setInterval(() => { if (document.visibilityState === "visible") checkRecalc(); }, 20000);
}
async function checkRecalc() {
  const w = waiting();
  if (!w) { clearInterval(recalcTimer); recalcNote(""); return; }
  try {
    await load(S.pw);
    if (S.data && S.data.generato !== w.gen) {
      store.del(KEY_WAIT); clearInterval(recalcTimer); render();
      recalcNote("✅ Dati ricalcolati.");
      setTimeout(() => recalcNote(""), 8000);
    } else {
      const s = Math.round((Date.now() - w.t) / 1000);
      recalcNote(`⏳ In attesa del ricalcolo su GitHub… (${s < 60 ? s + " s" : Math.floor(s / 60) + " min"})`);
    }
  } catch (e) { /* rete assente: riprova al giro successivo */ }
}

function alertBox(msg) { $("warns").insertAdjacentHTML("afterbegin", `<div class="warn">${esc(msg)}</div>`); }

async function unlock(pw, remember) {
  await load(pw);
  S.pw = pw;
  if (remember) store.set(KEY_PW, pw);
  $("lock").classList.add("hidden"); $("app").classList.remove("hidden");
  render();
  if (waiting()) { startPolling(); checkRecalc(); }
}

async function start() {
  setupControls();
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => { /* */ });
  const saved = store.get(KEY_PW);
  if (saved) {
    try { await unlock(saved, true); return; } catch (e) { store.del(KEY_PW); }
  }
  $("lock").classList.remove("hidden");
  $("pw").focus();
  $("lockform").onsubmit = async (e) => {
    e.preventDefault();
    $("lockerr").textContent = "Decifro…";
    try { await unlock($("pw").value, $("remember").checked); $("lockerr").textContent = ""; }
    catch (err) {
      $("lockerr").textContent = err && err.name === "OperationError" ? "Passphrase errata." : "Errore: " + (err.message || err);
    }
  };
}
start();
