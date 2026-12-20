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
