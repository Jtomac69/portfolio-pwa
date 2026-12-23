import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "builder"))
import build  # noqa: E402
import pwacrypto  # noqa: E402

IDX = pd.bdate_range("2026-01-01", periods=60)


def frame(**cols):
    return pd.DataFrame(cols, index=IDX, dtype=float)


def H(ops, pos=None, splits=None, proxy=None, chiusi=None):
    return {"posizioni": pos or {"AAA.MI": {"qty": 100, "ccy": "EUR", "settore": "Banche", "costo_eur": 1000},
                                 "BBB": {"qty": 10, "ccy": "USD", "settore": "Tech/Growth", "costo_eur": 900}},
            "chiusi": chiusi or {}, "operazioni": ops, "splits": splits or [], "proxy": proxy or {}}


def test_roundtrip_crypto():
    env = pwacrypto.encrypt({"a": [1, 2, "è"]}, "passphrase-lunga-1", it=1000)
    assert pwacrypto.decrypt(env, "passphrase-lunga-1") == {"a": [1, 2, "è"]}
    with pytest.raises(Exception):
        pwacrypto.decrypt(env, "sbagliata-sbagliata")


def test_pnl_identity_with_trades_fx_and_dividend():
    rng = np.random.default_rng(1)
    a = 10 * np.exp(np.cumsum(rng.normal(0, .01, 60)))
    b = 100 * np.exp(np.cumsum(rng.normal(0, .02, 60)))
    fx = 1.1 + np.cumsum(rng.normal(0, .002, 60))
    close = frame(**{"AAA.MI": a, "BBB": b, "EURUSD=X": fx})
    divs = frame(**{"AAA.MI": np.zeros(60), "BBB": np.zeros(60), "EURUSD=X": np.zeros(60)})
    divs.iloc[30, 0] = 0.5
    ops = [{"data": str(IDX[20].date()), "ticker": "AAA.MI", "qty": 40, "importo_eur": 40 * a[20] + 5},
           {"data": str(IDX[40].date()), "ticker": "BBB", "qty": -5, "importo_eur": 5 * b[40] / fx[40] - 3}]
    d = build.build(H(ops), close, divs, pd.DataFrame(), {})
    T = d["titoli"]
    A = T["AAA.MI"]
    assert A["v"][0] == pytest.approx(60 * a[0], abs=.01)          # 100 oggi − 40 comprate
    assert A["v"][-1] == pytest.approx(100 * a[-1], abs=.01)
    flows = 40 * a[20] + 5
    divcash = 100 * .5
    assert sum(A["pnl"][1:]) == pytest.approx(A["v"][-1] - A["v"][0] - flows + divcash, abs=.05)
    B = T["BBB"]
    assert B["v"][0] == pytest.approx(15 * b[0] / fx[0], abs=.01)
    flowsB = -(5 * b[40] / fx[40] - 3)
    assert sum(B["pnl"][1:]) == pytest.approx(B["v"][-1] - B["v"][0] - flowsB, abs=.05)
    assert d["orizzonti"]["1D"] == 58


def test_split_pence_proxy_and_closed():
    close = frame(**{"SPL": [80.0] * 30 + [10.0] * 30, "AZN.L": [13000.0] * 60, "EURGBP=X": [0.85] * 60,
                     "EURUSD=X": [1.0] * 60, "NEW": [np.nan] * 10 + [20.0] * 50, "OLD": np.linspace(10, 20, 60),
                     "GONE": [5.0] * 60})
    close["SPL"] = 10.0                            # Yahoo: storico già rettificato per lo split
    divs = close * 0
    pos = {"SPL": {"qty": 80, "ccy": "USD", "settore": "Tech"}, "AZN.L": {"qty": 10, "ccy": "GBP", "settore": "Pharma"},
           "NEW": {"qty": 1, "ccy": "EUR", "settore": "Tech"}}
    ops = [{"data": str(IDX[5].date()), "ticker": "SPL", "qty": 2, "importo_eur": 160},   # 2 azioni pre-split
           {"data": str(IDX[50].date()), "ticker": "GONE", "qty": -10, "importo_eur": 50}]
    h = H(ops, pos=pos, splits=[{"ticker": "SPL", "data": str(IDX[30].date()), "rapporto": 8}],
          proxy={"NEW": "OLD"}, chiusi={"GONE": {"ccy": "EUR", "settore": "Altro"}})
    d = build.build(h, close, divs, pd.DataFrame(), {"AZN.L": "GBp"})
    T = d["titoli"]
    assert T["SPL"]["v"][0] == pytest.approx(64 * 10)               # 80 − 2·8
    assert T["AZN.L"]["v"][0] == pytest.approx(10 * 130 / .85, abs=.01)
    assert T["NEW"]["v"][0] == pytest.approx(20 * 10 / OLD_AT(close, 10), abs=.01)
    assert T["GONE"]["v"][0] == 50 and T["GONE"]["v"][-1] == 0 and not T["GONE"]["aperto"]


def OLD_AT(close, i):
    return close["OLD"].iloc[i]


def test_late_operation_not_in_history():
    close = frame(**{"AAA.MI": [10.0] * 60, "BBB": [100.0] * 60, "EURUSD=X": [1.0] * 60})
    ops = [{"data": "2030-01-01", "ticker": "AAA.MI", "qty": 50, "importo_eur": 500}]
    d = build.build(H(ops), close, close * 0, pd.DataFrame(), {})
    assert d["titoli"]["AAA.MI"]["v"][-1] == 500                  # 100 − 50 non ancora eseguite


def test_intraday_block():
    close = frame(**{"AAA.MI": [10.0] * 60, "BBB": [100.0] * 60, "EURUSD=X": [1.0] * 60})
    t = pd.date_range(IDX[-1] + pd.Timedelta(hours=8), periods=20, freq="15min", tz="UTC")
    intra = pd.DataFrame({"AAA.MI": np.linspace(10, 11, 20), "BBB": [np.nan] * 5 + [101.0] * 15,
                          "EURUSD=X": [1.0] * 20}, index=t)
    d = build.build(H([]), close, close * 0, intra, {})
    I = d["intraday"]
    assert len(I["t"]) == 20 and I["v"]["BBB"][0] == 1000 and I["v"]["AAA.MI"][-1] == pytest.approx(1100)


def test_broker_ops_without_amount_are_estimated():
    close = frame(**{"AAA.MI": [10.0] * 60, "BBB": [100.0] * 60, "EURUSD=X": [1.25] * 60, "XOM": [50.0] * 60})
    ops = [{"data": str(IDX[10].date()), "ticker": "XOM", "qty": 10, "importo_eur": None, "prezzo": 50, "valuta": "USD"},
           {"data": str(IDX[20].date()), "ticker": "XOM", "qty": -10, "importo_eur": None, "prezzo": 50, "valuta": "USD"}]
    h = H(ops, chiusi={"XOM": {"ccy": "USD", "settore": "Energy"}})
    d = build.build(h, close, close * 0, pd.DataFrame(), {})
    X = d["titoli"]["XOM"]
    assert X["f"][10] == pytest.approx(400) and X["f"][20] == pytest.approx(-400)
    assert X["v"][15] == pytest.approx(400) and sum(X["pnl"]) == pytest.approx(0, abs=1e-6)


def test_risk_block_on_long_history():
    idx = pd.bdate_range("2021-01-01", periods=1400)
    rng = np.random.default_rng(4)
    a = 10 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, len(idx))))
    b = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.015, len(idx))))
    a[-30:] = a[-31] * np.exp(np.cumsum(rng.normal(-0.01, 0.03, 30)))     # fase agitata finale
    close = pd.DataFrame({"AAA.MI": a, "BBB": b, "EURUSD=X": 1.1}, index=idx)
    d = build.build(H([]), close, close * 0, pd.DataFrame(), {}, adj=close)
    rk = d["rischio"]
    assert rk is not None and rk["sedute"] > 1300 and rk["regime"] in ("agitata", "molto agitata")
    assert set(rk["vol"]) == {"10", "20", "60", "120"} and 0 <= rk["vol"]["20"]["percentile"] <= 1
    assert len(rk["dd_serie"]["date"]) == len(rk["dd_serie"]["v"]) and rk["dd"]["attuale"] <= 0
    assert [x["orizzonte"] for x in rk["rarita"]] == ["1 sedute", "5 sedute", "10 sedute", "20 sedute"]
    # le serie per titolo restano limitate agli ultimi ~2 anni
    assert len(d["date"]) < 600


# ------------------------------------------------------------------ scaricamenti parziali di Yahoo
def _abc():
    return frame(**{"AAA.MI": np.linspace(10, 12, 60), "BBB": np.linspace(100, 110, 60), "EURUSD=X": [1.1] * 60})


def _tot(d):
    return sum(T["v"][-1] for T in d["titoli"].values())


def test_repair_downloads_only_missing_series():
    good = _abc()
    bad = good.copy()
    bad["AAA.MI"] = np.nan
    calls = []

    def one(t):
        calls.append(t)
        if len(calls) == 1:
            raise RuntimeError("rate limit")
        return pd.DataFrame({"Close": good[t], "Adj Close": good[t], "Dividends": 0.0}).tz_localize("Europe/Rome")
    c, d, a = build.repair(bad, bad * 0, bad.copy(), list(good), one, waits=(0, 0, 0))
    assert calls == ["AAA.MI", "AAA.MI"]
    pd.testing.assert_frame_equal(c, good, check_freq=False)
    assert a["AAA.MI"].notna().all() and (d == 0).all().all()


def test_stale_series_is_detected():
    c = _abc()
    c.loc[IDX[-8]:, "BBB"] = np.nan
    assert build.missing_series(c, list(c)) == ["BBB"]


def test_missing_title_uses_previous_data():
    full = _abc()
    old = build.build(H([]), full.iloc[:58], full.iloc[:58] * 0, pd.DataFrame(), {})
    bad = full.copy()
    bad["AAA.MI"] = np.nan
    d = build.build(H([]), bad, bad.fillna(0) * 0, pd.DataFrame(), {}, prev=old)
    A = d["titoli"]["AAA.MI"]
    assert A["v"][-1] == pytest.approx(100 * full["AAA.MI"].iloc[57], abs=.01) and A["pnl"][-1] == 0
    assert A["base"][-1] == A["v"][-2] and len(A["v"]) == 60
    assert d["mancanti"] == [] and d["non_aggiornati"][0]["t"] == "AAA.MI"
    assert _tot(d) == pytest.approx(A["v"][-1] + 10 * 110 / 1.1, abs=.02)


def test_missing_title_without_previous_is_declared():
    bad = _abc()
    bad["AAA.MI"] = np.nan
    d = build.build(H([]), bad, bad.fillna(0) * 0, pd.DataFrame(), {})
    assert d["mancanti"] == ["AAA.MI"] and "AAA.MI" not in d["titoli"]


def test_missing_fx_uses_previous_for_all_usd_titles():
    full = _abc()
    old = build.build(H([]), full, full * 0, pd.DataFrame(), {})
    bad = full.copy()
    bad["EURUSD=X"] = np.nan
    d = build.build(H([]), bad, bad.fillna(0) * 0, pd.DataFrame(), {}, prev=old)
    assert _tot(d) == pytest.approx(_tot(old)) and d["non_aggiornati"][0]["t"] == "BBB"


def test_complete_download_has_no_warnings():
    c = _abc()
    d = build.build(H([]), c, c * 0, pd.DataFrame(), {})
    assert d["mancanti"] == [] and d["non_aggiornati"] == []


def _intra(full, days=5):
    ix = pd.DatetimeIndex([d + pd.Timedelta(hours=h) for d in IDX[-days:] for h in range(8, 17)], tz="UTC")
    return pd.DataFrame({t: [full[t].loc[pd.Timestamp(x.date())] for x in ix] for t in full}, index=ix)


def test_missing_intraday_does_not_create_false_drop():
    """Senza prezzi a 15 min per un titolo il grafico 1D non deve partire da un prezzo di 5 giorni prima."""
    full = _abc()
    full["AAA.MI"] = [10.0] * 54 + [10, 11, 12, 13, 14, 15]
    I = _intra(full)
    I["AAA.MI"] = np.nan
    d = build.build(H([]), full, full * 0, I, {})
    X, prev = d["intraday"], d["titoli"]["AAA.MI"]["v"][-2]
    k = [j for j, g in enumerate(X["giorno"]) if g == d["date"][-1]]
    assert X["v"]["AAA.MI"][k[0]] == pytest.approx(prev) and X["v"]["AAA.MI"][k[-1]] == pytest.approx(1500)


def test_intraday_fills_daily_bar_not_yet_published():
    full = _abc()
    late = full.copy()
    late.iloc[-1, late.columns.get_loc("BBB")] = np.nan
    I = _intra(full)
    c = build.refresh_daily(late, I, now=pd.Timestamp("2030-01-01", tz="UTC"))
    pd.testing.assert_frame_equal(c, full, check_freq=False)
    c = build.refresh_daily(full.iloc[:-1], I, now=pd.Timestamp("2030-01-01", tz="UTC"))       # seduta tutta assente
    assert c.index[-1] == IDX[-1] and c["BBB"].iloc[-1] == full["BBB"].iloc[-1]


def test_open_market_uses_latest_quote():
    full = _abc()
    I = _intra(full)
    I.iloc[-1, I.columns.get_loc("BBB")] = 120.0
    now = I.index[-1] + pd.Timedelta(minutes=20)
    assert build.refresh_daily(full, I, now=now)["BBB"].iloc[-1] == 120
    assert build.refresh_daily(full, I, now=now + pd.Timedelta(hours=3))["BBB"].iloc[-1] == full["BBB"].iloc[-1]


def test_one_session_lag_is_reported():
    full = _abc()
    full["CCC"] = 5.0
    full.iloc[-1, full.columns.get_loc("BBB")] = np.nan
    pos = {t: {"qty": 1, "ccy": "EUR", "settore": "X"} for t in ("BBB", "CCC")}
    d = build.build(H([], pos=pos), full, full.fillna(0) * 0, pd.DataFrame(), {})
    assert [x["t"] for x in d["non_aggiornati"]] == ["BBB"] and d["mancanti"] == []


def test_todays_date_with_yesterdays_price_is_replaced_and_time_shown():
    full = _abc()
    old = full.copy()
    old.iloc[-1, old.columns.get_loc("BBB")] = full["BBB"].iloc[-2]
    I = _intra(full)
    c = build.refresh_daily(old, I, now=pd.Timestamp("2030-01-01", tz="UTC"))
    assert c["BBB"].iloc[-1] == full["BBB"].iloc[-1]
    d = build.build(H([]), c, c * 0, I, {})
    assert d["titoli"]["BBB"]["ultimo"]["ora"] == I.index[-1].tz_convert("Europe/Rome").strftime("%H:%M")
