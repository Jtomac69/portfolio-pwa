"""Builder della PWA: gira su GitHub Actions.

1. decifra holdings.enc (portafoglio pubblicato dall'app Docker);
2. scarica con yfinance prezzi giornalieri (2 anni + margine), dividendi, cambi e intraday 15 min (5 giorni);
3. ricostruisce le quantità nel tempo dal registro operazioni (split inclusi) e calcola, per titolo e giorno,
   valore €, P&L € e base di calcolo del rendimento;
4. scrive site/data.enc cifrato con la stessa passphrase.

Metodo (per titolo i, giorno t, prezzi in €):
    pnl_t  = q_{t-1}·(P_t − P_{t-1}) + q_{t-1}·D_t + Σ_trade (q·P_t − importo firmato)
    base_t = q_{t-1}·P_{t-1} + acquisti_t
Il rendimento di un aggregato (portafoglio, settore) è r_t = Σpnl/Σbase concatenato nel tempo
(time-weighted, flussi a inizio giorno – Dietz giornaliero, cfr. GIPS / Bacon, Practical Portfolio
Performance Measurement, cap. 2). I prezzi Yahoo "Close" sono già rettificati per gli split, quindi le
quantità anteriori a uno split vengono convertite in azioni di oggi (come nell'app).
"""
from __future__ import annotations

import datetime as dt
import math
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import pwacrypto  # noqa: E402
import regime  # noqa: E402  (copia identica di portfolio_app/core/regime.py)

ROOT = Path(__file__).resolve().parents[1]
DAYS_BACK = 800                      # 2 anni + margine per l'orizzonte 2Y (serie per titolo)
REGIME_START = "2021-01-01"          # storico per regime e drawdown, come START dell'app
TZ = "Europe/Rome"


# --------------------------------------------------------------------------- holdings
def split_factor(splits: list[dict], ticker: str, d: str) -> float:
    f = 1.0
    for s in splits or []:
        if s.get("ticker") == ticker and str(d) < str(s.get("data")):
            f *= float(s.get("rapporto") or 1)
    return f


def normalize_holdings(h: dict) -> dict:
    """Uniforma il formato pubblicato dall'app: quantità in azioni di oggi, operazioni ordinate."""
    pos = {t: {"qty": float(p.get("qty") or 0), "ccy": (p.get("ccy") or "EUR").upper(),
               "settore": p.get("settore") or "Altro", "costo_eur": float(p.get("costo_eur") or 0),
               "nome": p.get("nome") or ""} for t, p in (h.get("posizioni") or {}).items()}
    chiusi = {t: {"ccy": (p.get("ccy") or "EUR").upper(), "settore": p.get("settore") or "Altro"}
              for t, p in (h.get("chiusi") or {}).items() if t not in pos}
    splits = h.get("splits") or []
    ops = []
    for o in h.get("operazioni") or []:
        try:
            q0 = float(o["qty"])
            amt = o.get("importo_eur")
            amt = abs(float(amt)) if amt is not None else None
            px = float(o["prezzo"]) if amt is None and o.get("prezzo") is not None else None
            if amt is None and px is None:
                continue
            ops.append({"data": str(o["data"])[:10], "ticker": o["ticker"],
                        "qty": q0 * split_factor(splits, o["ticker"], o["data"]), "importo_eur": amt,
                        "q_orig": q0, "prezzo": px, "valuta": (o.get("valuta") or "EUR").upper(),
                        "provvisorio": bool(o.get("provvisorio"))})
        except (KeyError, TypeError, ValueError):
            continue
    ops.sort(key=lambda o: o["data"])
    return {"posizioni": pos, "chiusi": chiusi, "operazioni": ops, "splits": splits,
            "proxy": h.get("proxy") or {}, "aggiornato": h.get("aggiornato")}


def fill_amounts(H: dict, close: pd.DataFrame) -> None:
    """Importo € stimato per le operazioni importate con solo prezzo e valuta (cambio del giorno)."""
    cf = close.sort_index().ffill()
    for o in H["operazioni"]:
        if o["importo_eur"] is not None:
            continue
        fx = 1.0
        fxt = fx_ticker(o["valuta"])
        if fxt:
            s = cf[fxt].loc[:pd.Timestamp(o["data"])].dropna() if fxt in cf else pd.Series(dtype=float)
            if s.empty:
                s = cf[fxt].dropna() if fxt in cf else s
            fx = float(s.iloc[-1]) if len(s) else float("nan")
        o["importo_eur"] = abs(o["q_orig"] * o["prezzo"]) / fx
        o["stimato"] = True
    H["operazioni"] = [o for o in H["operazioni"] if o["importo_eur"] == o["importo_eur"]]   # scarta NaN


def currencies(H: dict) -> set:
    M = meta(H)
    return {m["ccy"] for m in M.values()} | {o["valuta"] for o in H["operazioni"] if o["importo_eur"] is None}


def meta(H: dict) -> dict:
    m = {t: dict(p) for t, p in H["posizioni"].items()}
    for t, p in H["chiusi"].items():
        m[t] = {"qty": 0.0, "ccy": p["ccy"], "settore": p["settore"], "costo_eur": 0.0, "nome": ""}
    for o in H["operazioni"]:                     # ticker nel registro ma senza anagrafica
        m.setdefault(o["ticker"], {"qty": 0.0, "ccy": "EUR", "settore": "Altro", "costo_eur": 0.0, "nome": ""})
    return m


# --------------------------------------------------------------------------- download (yfinance)
def _retry(fn, tries=4, wait=8):
    for k in range(tries):
        try:
            return fn()
        except Exception as e:  # rate limit Yahoo / rete
            if k == tries - 1:
                raise
            print(f"  tentativo {k + 1} fallito: {e}; riprovo tra {wait * (k + 1)} s", flush=True)
            time.sleep(wait * (k + 1))


def _field(df: pd.DataFrame, field: str, tickers: list[str]) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=tickers, dtype=float)
    if isinstance(df.columns, pd.MultiIndex):
        lv0 = df.columns.get_level_values(0)
        out = df[field] if field in set(lv0) else df.xs(field, axis=1, level=1)
    else:
        out = df[[field]].rename(columns={field: tickers[0]})
    return out.reindex(columns=tickers).astype(float)


def fetch(tickers: list[str], fx_tickers: list[str]):
    import yfinance as yf
    allt = tickers + fx_tickers
    start = REGIME_START
    print(f"yfinance: {len(allt)} ticker giornalieri dal {start}", flush=True)
    d = _retry(lambda: yf.download(allt, start=start, interval="1d", auto_adjust=False, actions=True,
                                   group_by="column", progress=False, threads=True))
    close, divs = _field(d, "Close", allt), _field(d, "Dividends", allt).fillna(0.0)
    adj = _field(d, "Adj Close", allt)
    close.index = pd.to_datetime(close.index).tz_localize(None).normalize()
    divs.index = adj.index = close.index
    print("yfinance: intraday 15m, 5 giorni", flush=True)
    try:
        i = _retry(lambda: yf.download(allt, period="5d", interval="15m", auto_adjust=False,
                                       group_by="column", progress=False, threads=True))
        intra = _field(i, "Close", allt)
        idx = pd.to_datetime(intra.index)
        intra.index = idx.tz_convert("UTC") if idx.tz is not None else idx.tz_localize("UTC")
    except Exception as e:
        print(f"  intraday non disponibile: {e}", flush=True)
        intra = pd.DataFrame(columns=allt, dtype=float)
    quote = {}
    for t in tickers:                     # valuta di quotazione (GBp = pence)
        try:
            quote[t] = yf.Ticker(t).fast_info.get("currency")
        except Exception:
            quote[t] = None
    return close, divs, intra, quote, adj


# --------------------------------------------------------------------------- calcolo
def price_scale(t: str, ccy: str, quote_ccy: str | None) -> float:
    """Fattore per portare il prezzo Yahoo nella valuta di config (pence → sterline)."""
    if quote_ccy in ("GBp", "GBX", "ILA", "ZAc"):
        return 0.01
    if quote_ccy is None and t.endswith(".L") and ccy == "GBP":
        return 0.01
    return 1.0


def fx_ticker(ccy: str) -> str | None:
    return None if ccy == "EUR" else f"EUR{ccy}=X"     # unità di valuta per 1 €


def splice_proxy(px: pd.Series, proxy: pd.Series | None) -> pd.Series:
    """Prima della quotazione usa i rendimenti del proxy (es. SNDK ← WDC), come l'app."""
    first = px.first_valid_index()
    if proxy is None or first is None or proxy.dropna().empty:
        return px
    pr = proxy.ffill()
    if pd.isna(pr.get(first)):
        return px
    early = px.index < first
    out = px.copy()
    out[early] = px[first] * pr[early] / pr[first]
    return out


def eur_prices(close: pd.DataFrame, M: dict, quote: dict, proxy: dict) -> pd.DataFrame:
    close = close.sort_index().ffill()
    out = {}
    for t, m in M.items():
        if t not in close:
            continue
        p = close[t] * price_scale(t, m["ccy"], quote.get(t))
        px_proxy = proxy.get(t)
        if px_proxy and px_proxy in close:
            p = splice_proxy(p, close[px_proxy])
        fxt = fx_ticker(m["ccy"])
        if fxt:
            if fxt not in close:
                continue
            p = p / close[fxt]
        out[t] = p
    return pd.DataFrame(out, index=close.index)


def holdings_matrix(H: dict, M: dict, index: pd.DatetimeIndex):
    """q[t, i] a fine giorno, flussi (acquisti/vendite in €, quantità) per giorno di calendario mercato."""
    tick = list(M)
    q_now = pd.Series({t: M[t]["qty"] for t in tick})
    ops = pd.DataFrame(H["operazioni"], columns=["data", "ticker", "qty", "importo_eur", "provvisorio"])
    ops = ops[ops["ticker"].isin(tick)].copy()
    ops["data"] = pd.to_datetime(ops["data"])
    # giorno di mercato a cui si attribuisce l'operazione: primo indice >= data
    pos = index.searchsorted(ops["data"].values, side="left")
    ops = ops[pos < len(index)].copy()
    ops["day"] = index[pos[pos < len(index)]]
    q = pd.DataFrame(0.0, index=index, columns=tick)
    tq = q.copy()            # quantità scambiate nel giorno
    buys = q.copy()          # € investiti (acquisti) nel giorno
    signed = q.copy()        # importo firmato: + acquisto, − vendita
    for r in ops.itertuples():
        tq.at[r.day, r.ticker] += r.qty
        if r.qty > 0:
            buys.at[r.day, r.ticker] += r.importo_eur
            signed.at[r.day, r.ticker] += r.importo_eur
        else:
            signed.at[r.day, r.ticker] -= r.importo_eur
    # operazioni con data successiva all'ultimo indice (es. registrate oggi prima dei dati) già in q_now
    after = tq.iloc[::-1].cumsum().iloc[::-1].shift(-1).fillna(0.0)    # Σ quantità dopo il giorno t
    late = pd.Series(0.0, index=tick)
    if len(index):
        lo = pd.DataFrame(H["operazioni"])
        if not lo.empty:
            lo = lo[pd.to_datetime(lo["data"]) > index[-1]]
            late = lo.groupby("ticker")["qty"].sum().reindex(tick).fillna(0.0)
    q = (q_now - late) - after
    q = q.clip(lower=0).where(q.abs() > 1e-9, 0.0)
    return q, tq, buys, signed


def daily_series(H: dict, M: dict, P: pd.DataFrame, divs_eur: pd.DataFrame):
    idx = P.index
    q, tq, buys, signed = holdings_matrix(H, M, idx)
    tick = [t for t in M if t in P]
    q, tq, buys, signed = q[tick], tq[tick], buys[tick], signed[tick]
    P = P[tick]
    Pf = P.fillna(0.0)
    qp = q.shift(1).fillna(0.0)
    dP = (P - P.shift(1)).fillna(0.0)
    trade = (tq * Pf - signed).where(P.notna(), 0.0)
    pnl = qp * dP + qp * divs_eur.reindex(index=idx, columns=tick).fillna(0.0) + trade
    base = qp * P.shift(1).fillna(0.0) + buys
    val = q * Pf
    return q, val, pnl, base, signed


def horizon_starts(idx: pd.DatetimeIndex) -> dict:
    last = idx[-1]
    targets = {
        "1W": last - pd.Timedelta(days=7), "1M": last - pd.DateOffset(months=1),
        "3M": last - pd.DateOffset(months=3), "6M": last - pd.DateOffset(months=6),
        "YTD": pd.Timestamp(last.year - 1, 12, 31), "1Y": last - pd.DateOffset(years=1),
        "2Y": last - pd.DateOffset(years=2),
    }
    out = {"1D": max(0, len(idx) - 2)}
    for k, d in targets.items():
        out[k] = int(max(0, idx.searchsorted(d, side="right") - 1))
    return out


def intraday_block(M, intra: pd.DataFrame, close: pd.DataFrame, quote, q: pd.DataFrame, val: pd.DataFrame):
    """Valore intraday per titolo (15 min) con le quantità del giorno; prezzi mancanti a inizio finestra
    riempiti con l'ultima chiusura giornaliera precedente."""
    if intra is None or intra.empty:
        return None
    intra = intra.sort_index()
    days = pd.DatetimeIndex(intra.index.tz_convert(TZ).tz_localize(None).normalize())
    first_day = days.min()
    prev = close[close.index < first_day].ffill()
    seed = prev.iloc[-1] if len(prev) else pd.Series(dtype=float)
    I = intra.copy()
    I.iloc[0] = I.iloc[0].fillna(seed.reindex(I.columns))
    I = I.ffill()
    Pi = eur_prices(I.set_axis(range(len(I))), M, quote, {})          # proxy inutile in 5 giorni
    tick = [t for t in val.columns if t in Pi]
    qd = q.reindex(index=pd.DatetimeIndex(sorted(set(days))), method="ffill")[tick]
    qi = qd.reindex(days).values
    vi = pd.DataFrame(qi * Pi[tick].fillna(0.0).values, columns=tick)
    keep = vi.sum(axis=1) > 0
    ts = [int(x.timestamp()) for x in intra.index]
    return {"t": [s for s, k in zip(ts, keep) if k],
            "giorno": [d.strftime("%Y-%m-%d") for d, k in zip(days, keep) if k],
            "v": {t: [round(x, 2) for x in vi.loc[keep, t]] for t in tick}}


def risk_block(M: dict, px: pd.DataFrame, quote: dict, proxy: dict) -> dict | None:
    """Regime e drawdown sulla composizione attuale (quantità di oggi sui prezzi passati, rettificati per i
    dividendi come nell'app). Stesse funzioni di portfolio_app/core/regime.py."""
    openM = {t: m for t, m in M.items() if m["qty"] > 0}
    px = px.sort_index()
    tick = [t for t in openM if t in px]
    if not tick:
        return None
    px = px[px[tick].notna().any(axis=1)]
    P = eur_prices(px, openM, quote, proxy)
    tick = [t for t in tick if t in P]
    V = (P[tick] * pd.Series({t: openM[t]["qty"] for t in tick})).sum(axis=1, min_count=len(tick)).dropna()
    r = V.pct_change().dropna()
    r = r[np.isfinite(r)]
    if len(r) < 300:
        return None
    S = regime.summary(r)
    cone, dd, rar, cc, g = S["cone"], S["dd"], S["rarity"], S["cc"], S["garch"]
    v20 = cone.loc[20] if 20 in cone.index else None
    p20 = float(v20["percentile"]) if v20 is not None else None
    label = (None if p20 is None else "calma" if p20 < 0.25 else "normale" if p20 < 0.75
             else "agitata" if p20 < 0.90 else "molto agitata")
    dd_out = {"attuale": dd["attuale"], "max": dd["max"]}
    if dd["attuale"] < 0 and "picco_attuale" in dd:
        rq, ru = dd["recupero_da_qui"], dd["recupero_in_risalita"]
        dd_out |= {"picco": dd["picco_attuale"].strftime("%Y-%m-%d"), "sedute_dal_picco": dd["sedute_dal_picco"],
                   "fase": dd["fase"], "minimo_episodio": dd["minimo_episodio"],
                   "data_minimo": dd["data_minimo"].strftime("%Y-%m-%d"),
                   "quota_peggiori": dd["quota_giorni_peggiori"], "n_rec": int(len(rq)),
                   "rec_su": float(ru.median()) if len(ru) else None,
                   "rec_su_min": float(ru.min()) if len(ru) else None, "rec_su_max": float(ru.max()) if len(ru) else None,
                   "rec_giu": float(rq.median()) if len(rq) else None}
    worst = dd["peggiori"].head(5)
    return {
        "dal": r.index[0].strftime("%Y-%m-%d"), "sedute": int(len(r)), "regime": label,
        "vol": {str(int(w)): {k: round(float(v), 4) for k, v in row.items()} for w, row in cone.iterrows()},
        "garch": None if g is None else {"term": {str(int(h)): round(float(v), 4) for h, v in S["garch_term"].items()},
                                         "emivita": round(float(g["emivita"]), 1),
                                         "lungo": round(float(np.sqrt(g["var_lp"] * 252) / 100), 4)},
        "cc": {"media": cc["stato_media"], "dispersione": cc["stato_var"], "fuori_60": cc["giorni_fuori_var_60"]},
        "dd": dd_out,
        "dd_serie": {"date": [d.strftime("%Y-%m-%d") for d in dd["dd"].index],
                     "v": [round(float(x), 4) for x in dd["dd"].values]},
        "peggiori": [{"picco": e["picco"].strftime("%Y-%m-%d"), "minimo": e["minimo"].strftime("%Y-%m-%d"),
                      "profondita": round(float(e["profondita"]), 4),
                      "recupero": None if pd.isna(e["recupero"]) else e["recupero"].strftime("%Y-%m-%d"),
                      "sedute_recupero": None if pd.isna(e["sedute recupero"]) else int(e["sedute recupero"])}
                     for _, e in worst.iterrows()],
        "rarita": [{"orizzonte": k, "rendimento": round(float(x["rendimento"]), 4), "lato": x["lato"],
                    "frequenza": round(float(x["frequenza"]), 4),
                    "ogni_mesi": None if pd.isna(x["ogni (mesi)"]) else round(float(x["ogni (mesi)"]), 1)}
                   for k, x in rar.iterrows()],
    }


def build(H_raw: dict, close: pd.DataFrame, divs: pd.DataFrame, intra: pd.DataFrame, quote: dict,
          now: dt.datetime | None = None, adj: pd.DataFrame | None = None) -> dict:
    H = normalize_holdings(H_raw)
    M = meta(H)
    proxy = {t: p for t, p in H["proxy"].items() if t in M}
    close = close.sort_index()
    fill_amounts(H, close)
    try:
        rischio = risk_block(M, adj if adj is not None and not adj.empty else close, quote, proxy)
    except Exception as e:  # la scheda Rischio non deve mai bloccare il resto
        print(f"  regime non calcolato: {e}", flush=True)
        rischio = None
    # serie per titolo: solo gli ultimi DAYS_BACK giorni (lo storico lungo serve solo al regime)
    if len(close):
        close = close[close.index >= close.index[-1] - pd.Timedelta(days=DAYS_BACK)]
    # solo giorni in cui almeno un titolo in portafoglio ha quotato (niente weekend creati dai cambi)
    tick = [t for t in M if t in close]
    close = close[close[tick].notna().any(axis=1)]
    P = eur_prices(close, M, quote, proxy)
    # dividendi in € (pence → sterline, cambio del giorno)
    dv = {}
    cf = close.ffill()
    for t in P.columns:
        d = divs[t].reindex(close.index).fillna(0.0) * price_scale(t, M[t]["ccy"], quote.get(t)) \
            if t in divs else pd.Series(0.0, index=close.index)
        fxt = fx_ticker(M[t]["ccy"])
        dv[t] = d / cf[fxt] if fxt else d
    divs_eur = pd.DataFrame(dv, index=close.index).fillna(0.0)
    q, val, pnl, base, flow = daily_series(H, M, P, divs_eur)
    # tieni i titoli che contano nella finestra
    used = [t for t in val.columns if (val[t].abs() > 0).any() or (pnl[t].abs() > 0).any()]
    idx = val.index
    now = now or dt.datetime.now(dt.timezone.utc)
    last_px = {}
    for t in used:
        s = close[t].dropna() if t in close else pd.Series(dtype=float)
        last_px[t] = {"data": s.index[-1].strftime("%Y-%m-%d") if len(s) else None,
                      "prezzo": round(float(s.iloc[-1] * price_scale(t, M[t]["ccy"], quote.get(t))), 4)
                      if len(s) else None}
    titoli = {}
    for t in used:
        m = M[t]
        titoli[t] = {"settore": m["settore"], "ccy": m["ccy"], "nome": m.get("nome", ""),
                     "qty": round(m["qty"], 6), "costo_eur": round(m["costo_eur"], 2),
                     "aperto": m["qty"] > 0, "ultimo": last_px[t],
                     "v": [round(x, 2) for x in val[t]], "pnl": [round(x, 2) for x in pnl[t]],
                     "base": [round(x, 2) for x in base[t]], "f": [round(x, 2) for x in flow[t]]}
    intr = intraday_block(M, intra, close, quote, q, val[used])
    prov = [o for o in H["operazioni"] if o["provvisorio"]]
    return {
        "v": 1,
        "generato": now.isoformat(timespec="seconds"),
        "portafoglio_aggiornato": H.get("aggiornato"),
        "date": [d.strftime("%Y-%m-%d") for d in idx],
        "orizzonti": horizon_starts(idx),
        "titoli": titoli,
        "intraday": intr,
        "provvisori": [f'{o["ticker"]} del {o["data"]}' for o in prov],
        "rischio": rischio,
        "note": "P&L lordo (dividendi lordi, senza imposte). Prezzi Yahoo Finance, possibili ritardi di 15-20 min.",
    }


def _clean(o):
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating,)):
        return _clean(float(o))
    if isinstance(o, (np.integer,)):
        return int(o)
    return o


def main():
    pw = os.environ.get("PWA_PASSPHRASE", "")
    if not pw:
        sys.exit("PWA_PASSPHRASE mancante (secret del repository)")
    src = ROOT / "holdings.enc"
    if not src.exists():
        sys.exit("holdings.enc mancante: pubblica il portafoglio dall'app (⚙️ Configurazione → iPad)")
    H_raw = pwacrypto.decrypt(src.read_text(), pw)
    H = normalize_holdings(H_raw)
    M = meta(H)
    tickers = sorted(set(M) | {p for p in H["proxy"].values() if p})
    fx = sorted({f for f in (fx_ticker(c) for c in currencies(H)) if f})
    close, divs, intra, quote, adj = fetch(tickers, fx)
    data = _clean(build(H_raw, close, divs, intra, quote, adj=adj))
    out = ROOT / "site" / "data.enc"
    out.write_text(pwacrypto.encrypt(data, pw))
    print(f"scritto {out} ({out.stat().st_size / 1024:.0f} KB), {len(data['titoli'])} titoli, "
          f"{len(data['date'])} giorni, ultimo {data['date'][-1]}", flush=True)


if __name__ == "__main__":
    main()
