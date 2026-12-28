from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from app import cases, market
from app.main import app


def test_price_changes_skip_empty_days():
    ts = [int(datetime(2026, 1, d, 9, tzinfo=market.KST).timestamp()) for d in (5, 6, 7)]
    r = market.parse_prices({"timestamp": ts, "meta": {"regularMarketTime": ts[-1], "regularMarketPrice": 110},
                             "indicators": {"quote": [{"high": [101, None, 120], "close": [100, None, 110]}]}})
    assert [x["date"] for x in r["rows"]] == ["2026-01-05", "2026-01-07"]
    assert r["rows"][1]["pct"] == pytest.approx(10) and r["rows"][1]["high_pct"] == pytest.approx(20)


def test_bad_symbol():
    assert TestClient(app).get("/api/prices/AAPL").status_code == 422


def rows(closes, high_pct=20.0):
    return [{"date": f"2026-03-{i + 2:02}", "close": c, "high": c, "high_pct": high_pct, "pct": 1.0} for i, c in enumerate(closes)]


def test_outcome_starts_on_next_trading_day_and_finds_peak():
    r = cases.outcome(rows([100, 110, 130, 120, 90, 80, 80, 80, 80, 80, 65]), "2026-03-01")
    assert (r["first"], r["peak"], r["peak_date"], r["until"], r["surged"]) == ("2026-03-02", 2, "2026-03-04", "2026-03-03", True)
    assert r["after_peak_pct"] == pytest.approx((80 / 130 - 1) * 100)
    assert r["next_pct"] == pytest.approx(10)
    # 3월 1일(일)부터 3, 7, 14일 뒤. 14일 뒤 자료는 아직 없다.
    assert r["base"] == 100
    assert [(x["date"], x["pct"] and round(x["pct"])) for x in r["later"]] == [("2026-03-04", 30), ("2026-03-08", -20), (None, None)]


def test_outcome_unfinished_window_has_no_result_yet():
    r = cases.outcome(rows([100, 90], high_pct=1.0), "2026-03-02")
    assert (r["days"], r["later"][0]["pct"], r["surged"], r["peak"]) == (1, None, False, 0)
    assert cases.outcome(rows([100]), "2026-12-31") is None


def test_case_file_uses_defined_categories():
    d = cases.DATA
    for c in d["cases"]:
        assert c["type"] in d["issue_types"] and c["news"]
        assert all(s.get("reason", c["reason"]) in d["reasons"] for s in c["stocks"])


def test_one_failed_price_does_not_break_the_list(monkeypatch):
    def prices(symbol):
        if symbol == "351330.KQ":
            raise httpx.ConnectError("x")
        return {"rows": rows([100, 90])}
    monkeypatch.setattr(market, "prices", prices)
    body = TestClient(app).get("/api/cases").json()
    assert body["cases"][0]["stocks"][0]["result"] is None
    assert body["cases"][1]["stocks"][0]["name"] == "삼성공조"


def test_surge_can_come_days_after_the_issue_started():
    data = rows([100, 100, 100, 130, 90], high_pct=1.0)
    data[3]["high_pct"] = 29.9
    r = cases.outcome(data, "2026-03-02")
    assert (r["surge_date"], r["until"], r["surged"]) == ("2026-03-05", "2026-03-04", True)


def test_later_uses_next_trading_day_when_closed():
    data = [{"date": d, "close": c} for d, c in [("2026-12-09", 100), ("2026-12-11", 90), ("2026-12-14", 120)]]
    assert cases.later(data, "2026-12-09", 3, 100) == {"after": 3, "date": "2026-12-14", "pct": pytest.approx(20)}
