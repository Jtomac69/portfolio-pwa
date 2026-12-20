"""Regime di mercato, drawdown e orizzonte lungo sulla composizione attuale del portafoglio.

Funzioni pure su una serie di rendimenti giornalieri (composizione di oggi, prezzi in € rettificati):

- carta di controllo EWMA sulla media (Roberts 1959; λ=0,10 e L=2,7 → ARL₀≈500, Lucas & Saccucci 1990)
  e EWMS sulla varianza (MacGregor & Harris 1993, limiti con approssimazione chi-quadro);
- cono di volatilità (Burghardt & Lane 1990) con percentile del valore attuale, EWMA RiskMetrics (λ=0,94)
  e previsione GARCH(1,1) (Bollerslev 1986) per la struttura a termine;
- drawdown: serie underwater, episodi peggiori con tempi di discesa e recupero, rarità del calo in corso
  e dei rendimenti a 1/5/10/20 sedute;
- Monte Carlo su più anni con bootstrap a blocchi circolare (Künsch 1989; Politis & Romano 1992) e drift dichiarato.
I tempi sono in sedute (252 l'anno).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import optimize, signal, stats

TD = 252


# --------------------------------------------------------------------------- 1. carte di controllo
def control_charts(r: pd.Series, monitor_days: int = 63, lam: float = 0.10, L: float = 2.7,
                   alpha: float = 0.0027) -> dict:
    """EWMA della media e EWMS della varianza. Parametri «in controllo» (fase I) stimati sullo storico
    escluse le ultime `monitor_days` sedute, che sono la finestra monitorata."""
    r = r.dropna()
    base = r.iloc[:-monitor_days] if len(r) > monitor_days + 120 else r
    mu, sd = float(base.mean()), float(base.std(ddof=1))
    x = r.values
    n = len(x)
    z = np.empty(n)
    s2 = np.empty(n)
    zp, sp = mu, sd ** 2
    for i in range(n):
        zp = lam * x[i] + (1 - lam) * zp
        sp = lam * (x[i] - mu) ** 2 + (1 - lam) * sp
        z[i], s2[i] = zp, sp
    k = np.arange(1, n + 1)
    half = L * sd * np.sqrt(lam / (2 - lam) * (1 - (1 - lam) ** (2 * k)))
    ewma = pd.DataFrame({"ewma": z, "lcl": mu - half, "ucl": mu + half}, index=r.index)
    nu = (2 - lam) / lam                                     # gradi di libertà equivalenti
    ucl_v = sd ** 2 * stats.chi2.ppf(1 - alpha / 2, nu) / nu
    lcl_v = sd ** 2 * stats.chi2.ppf(alpha / 2, nu) / nu
    ann = np.sqrt(TD)
    ewms = pd.DataFrame({"vol": np.sqrt(s2) * ann, "ucl": np.sqrt(ucl_v) * ann, "lcl": np.sqrt(lcl_v) * ann,
                         "centro": sd * ann}, index=r.index)
    out_m = (ewma["ewma"] < ewma["lcl"]) | (ewma["ewma"] > ewma["ucl"])
    out_v = ewms["vol"] > ewms["ucl"]
    return {"ewma": ewma, "ewms": ewms, "mu": mu, "sd": sd, "lam": lam, "L": L,
            "base_end": base.index[-1], "fuori_media": _runs(out_m, ewma["ewma"] < mu),
            "fuori_var": _runs(out_v), "stato_media": _state(ewma.iloc[-1]),
            "stato_var": "fuori controllo (alta)" if out_v.iloc[-1] else
                         ("sotto il limite inferiore (calma)" if ewms["vol"].iloc[-1] < ewms["lcl"].iloc[-1]
                          else "in controllo"),
            "giorni_fuori_var_60": int(out_v.iloc[-60:].sum())}


def _state(row) -> str:
    if row["ewma"] < row["lcl"]:
        return "fuori controllo (deriva negativa)"
    if row["ewma"] > row["ucl"]:
        return "fuori controllo (deriva positiva)"
    return "in controllo"


def _runs(flag: pd.Series, neg: pd.Series | None = None) -> pd.DataFrame:
    """Periodi consecutivi fuori limite: inizio, fine, sedute, direzione."""
    rows, start = [], None
    f = flag.values
    for i, v in enumerate(f):
        if v and start is None:
            start = i
        if start is not None and (not v or i == len(f) - 1):
            end = i if v else i - 1
            d = {"inizio": flag.index[start], "fine": flag.index[end], "sedute": end - start + 1}
            if neg is not None:
                d["direzione"] = "negativa" if bool(neg.iloc[start]) else "positiva"
            rows.append(d)
            start = None
    return pd.DataFrame(rows, columns=["inizio", "fine", "sedute"] + (["direzione"] if neg is not None else []))


# --------------------------------------------------------------------------- 2. cono di volatilità
def vol_cone(r: pd.Series, windows=(10, 20, 60, 120)) -> pd.DataFrame:
    r = r.dropna()
    rows = {}
    for w in windows:
        rv = r.rolling(w).std(ddof=1).dropna() * np.sqrt(TD)
        if len(rv) < 30:
            continue
        cur = float(rv.iloc[-1])
        rows[w] = {"min": rv.min(), "p25": rv.quantile(.25), "mediana": rv.median(), "p75": rv.quantile(.75),
                   "p90": rv.quantile(.90), "max": rv.max(), "attuale": cur,
                   "percentile": float((rv <= cur).mean())}
    return pd.DataFrame(rows).T.rename_axis("finestra (sedute)")


def ewma_vol(r: pd.Series, lam: float = 0.94) -> pd.Series:
    """Volatilità EWMA annualizzata (RiskMetrics 1996)."""
    r = r.dropna()
    v = np.empty(len(r))
    v0 = float(r.iloc[:30].var()) if len(r) > 30 else float(r.var())
    for i, x in enumerate(r.values):
        v0 = lam * v0 + (1 - lam) * x ** 2
        v[i] = v0
    return pd.Series(np.sqrt(v * TD), index=r.index)


def garch11(r: pd.Series) -> dict | None:
    """GARCH(1,1) gaussiano per massima verosimiglianza su rendimenti demeaned (in %).
    Ritorna parametri, varianza di lungo periodo e varianza condizionale di domani, o None se non stazionario."""
    x = (r.dropna().values - r.dropna().values.mean()) * 100
    if len(x) < 250:
        return None
    var0 = x.var()

    x2 = x ** 2

    def cond_var(w, a, b):
        # h_t = w + a·x²_{t-1} + b·h_{t-1}, h_0 = varianza campionaria: filtro IIR del primo ordine
        u = w + a * np.concatenate(([var0], x2[:-1]))
        h, _ = signal.lfilter([1.0], [1.0, -b], u, zi=[b * var0])
        return h

    def nll(p):
        w, a, b = p
        if w <= 0 or a < 0 or b < 0 or a + b >= 0.9999:
            return 1e12
        h = cond_var(w, a, b)
        if np.any(h <= 0):
            return 1e12
        return 0.5 * np.sum(np.log(h) + x2 / h)

    best = None
    for a0, b0 in ((0.08, 0.90), (0.05, 0.93), (0.12, 0.85)):
        res = optimize.minimize(nll, [var0 * (1 - a0 - b0), a0, b0], method="Nelder-Mead",
                                options={"maxiter": 4000, "xatol": 1e-8, "fatol": 1e-6})
        if res.success or res.fun < 1e11:
            if best is None or res.fun < best.fun:
                best = res
    if best is None:
        return None
    w, a, b = best.x
    if a + b >= 0.9999 or w <= 0:
        return None
    h_next = w + a * x2[-1] + b * cond_var(w, a, b)[-1]
    return {"omega": w, "alpha": a, "beta": b, "persistenza": a + b, "var_lp": w / (1 - a - b),
            "h_next": h_next, "emivita": float(np.log(0.5) / np.log(a + b))}


def garch_term(g: dict, horizons=(10, 20, 60, 120)) -> pd.Series:
    """Volatilità media annualizzata prevista sui prossimi h giorni (struttura a termine GARCH)."""
    out = {}
    p, vl = g["persistenza"], g["var_lp"]
    for h in horizons:
        k = np.arange(h)
        path = vl + p ** k * (g["h_next"] - vl)
        out[h] = float(np.sqrt(path.mean() * TD) / 100)
    return pd.Series(out)


# --------------------------------------------------------------------------- 3. drawdown e rarità
def drawdowns(r: pd.Series, top: int = 10) -> dict:
    r = r.dropna()
    eq = (1 + r).cumprod()
    peak = eq.cummax()
    dd = eq / peak - 1
    eps, i, n = [], 0, len(dd)
    vals = dd.values
    while i < n:
        if vals[i] < 0:
            s = i - 1 if i > 0 else 0
            j = i
            while j < n and vals[j] < 0:
                j += 1
            seg = vals[i:j]
            tr = i + int(np.argmin(seg))
            rec = j if j < n else None
            eps.append({"picco": dd.index[s], "minimo": dd.index[tr], "profondita": float(vals[tr]),
                        "sedute discesa": tr - s, "recupero": dd.index[rec] if rec is not None else pd.NaT,
                        "sedute recupero": (rec - tr) if rec is not None else np.nan,
                        "sedute totali": (rec - s) if rec is not None else np.nan, "in corso": rec is None})
            i = j
        else:
            i += 1
    ep = pd.DataFrame(eps)
    cur = float(dd.iloc[-1])
    out = {"dd": dd, "attuale": cur, "max": float(dd.min()), "episodi": ep,
           "peggiori": ep.nsmallest(top, "profondita").reset_index(drop=True) if len(ep) else ep}
    if cur < 0 and len(ep):
        last_peak = ep.iloc[-1]["picco"]
        out["picco_attuale"] = last_peak
        out["sedute_dal_picco"] = int(len(dd.loc[last_peak:]) - 1)
        out["quota_giorni_peggiori"] = float((dd <= cur).mean())
        deeper = ep[(ep["profondita"] <= cur) & ~ep["in corso"]]
        out["episodi_piu_profondi"] = int(len(deeper))
        # (a) in discesa: da quando il calo passato ha raggiunto il livello attuale, quanto è servito per tornare
        #     al massimo (include l'eventuale ulteriore discesa);
        # (b) in risalita: dopo il minimo, da quando la ripresa ha riportato al livello attuale, quanto è mancato
        #     al nuovo massimo. È il dato pertinente quando il calo in corso ha già superato il suo minimo.
        rec, up = [], []
        for e in deeper.itertuples():
            seg = dd.loc[e.picco:e.recupero]
            first = seg.index[np.argmax(seg.values <= cur)]
            rec.append(len(dd.loc[first:e.recupero]) - 1)
            leg = dd.loc[e.minimo:e.recupero]
            back = leg.index[np.argmax(leg.values >= cur)]
            up.append(len(dd.loc[back:e.recupero]) - 1)
        out["recupero_da_qui"] = pd.Series(rec, dtype=float)
        out["recupero_in_risalita"] = pd.Series(up, dtype=float)
        cur_ep = ep.iloc[-1]
        out["minimo_episodio"] = float(cur_ep["profondita"])
        out["data_minimo"] = cur_ep["minimo"]
        out["fase"] = "risalita" if cur - cur_ep["profondita"] > 0.01 else "discesa"
    return out


def rarity(r: pd.Series, horizons=(1, 5, 10, 20)) -> pd.DataFrame:
    """Rendimento delle ultime h sedute e quanto è raro nello storico della composizione attuale."""
    r = r.dropna()
    lr = np.log1p(r)
    yrs = len(r) / TD
    rows = {}
    for h in horizons:
        roll = np.expm1(lr.rolling(h).sum()).dropna()
        if len(roll) < 50:
            continue
        cur = float(roll.iloc[-1])
        worse = roll <= cur if cur < 0 else roll >= cur
        p = float(worse.mean())
        # episodi distinti: finestre che soddisfano la condizione, separate da almeno h sedute
        idx = np.flatnonzero(worse.values)
        ev = 0 if len(idx) == 0 else 1 + int((np.diff(idx) > h).sum())
        rows[f"{h} sedute"] = {"rendimento": cur, "lato": "calo" if cur < 0 else "rialzo",
                               "percentile": float((roll <= cur).mean()), "frequenza": p,
                               "episodi": ev, "episodi/anno": ev / yrs if yrs > 0 else np.nan,
                               "ogni (mesi)": 12 * yrs / ev if ev else np.nan}
    return pd.DataFrame(rows).T


# --------------------------------------------------------------------------- 4. Monte Carlo pluriennale
def drift_daily(mu_annual: float) -> float:
    return (1 + mu_annual) ** (1 / TD) - 1


def mc_long(r: pd.Series, years: int = 5, mu_annual: float = 0.0, sims: int = 4000, block: int = 10,
            seed: int = 7) -> dict:
    """Bootstrap a blocchi dei rendimenti giornalieri della composizione attuale, con media aritmetica
    imposta a `mu_annual` (0 = solo variabilità). Niente costi, imposte, versamenti né ribilanciamenti."""
    x = r.dropna().values
    x = x - x.mean() + drift_daily(mu_annual)
    days = int(years * TD)
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(days / block))
    # bootstrap a blocchi circolare (Politis & Romano 1992): ogni seduta ha la stessa probabilità di essere
    # estratta, comprese le ultime (con il bootstrap lineare le sedute recenti sarebbero sottocampionate)
    starts = rng.integers(0, len(x), size=(sims, nb))
    idx = ((starts[:, :, None] + np.arange(block)) % len(x)).reshape(sims, -1)[:, :days]
    lp = np.cumsum(np.log1p(x[idx].astype(np.float64)), axis=1)
    paths = np.exp(lp, dtype=np.float32)
    final = paths[:, -1]
    run_max = np.maximum.accumulate(np.maximum(paths, 1.0), axis=1)
    mdd = (paths / run_max - 1).min(axis=1)
    step = max(1, TD // 12)
    cols = np.arange(step - 1, days, step)
    pct = np.percentile(paths[:, cols], [5, 25, 50, 75, 95], axis=0)
    by_year = {}
    for y in range(1, years + 1):
        v = paths[:, y * TD - 1]
        by_year[y] = {"P(sotto il valore di oggi)": float((v < 1).mean()),
                      "P(perdita > 20%)": float((v < 0.8).mean()),
                      "mediana": float(np.median(v) - 1), "5° percentile": float(np.percentile(v, 5) - 1),
                      "95° percentile": float(np.percentile(v, 95) - 1),
                      "CAGR mediano": float(np.median(v) ** (1 / y) - 1)}
    return {"mesi": (cols + 1) / TD * 12, "pct": pct, "final": final, "mdd": mdd, "years": years,
            "mu_annual": mu_annual, "geo_annual": float(np.exp(np.log1p(x).mean() * TD) - 1),
            "by_year": pd.DataFrame(by_year).T.rename_axis("anni"),
            "p_mdd": {k: float((mdd < -k).mean()) for k in (0.2, 0.3, 0.4)},
            "mdd_med": float(np.median(mdd)), "mdd_p5": float(np.percentile(mdd, 5)), "sims": sims,
            "block": block, "n_hist": len(x)}


# --------------------------------------------------------------------------- riepilogo per report e alert
def summary(r: pd.Series) -> dict:
    cone = vol_cone(r)
    d = drawdowns(r)
    rar = rarity(r)
    cc = control_charts(r)
    g = garch11(r)
    return {"cone": cone, "dd": d, "rarity": rar, "cc": cc, "garch": g,
            "garch_term": garch_term(g) if g else None, "ewma": ewma_vol(r)}
