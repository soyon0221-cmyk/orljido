"""기사로 확인한 2026년 사례와 실제 시세로 계산한 구매 기한. 지나고 나서 본 결과이며 예측이 아니다."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import httpx

from app import market

DATA = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))
WINDOW = 10  # 이슈 뒤 살펴보는 거래일 수
SURGE = 15  # 장중 이만큼 오르면 급등으로 본다


def later(rows: list[dict], day: str, n: int, base: float) -> dict:
    """이슈 날부터 달력으로 n일 뒤 종가가 이슈 날 종가보다 얼마나 올랐는지. 쉬는 날이면 다음 거래일로 본다."""
    target = (date.fromisoformat(day) + timedelta(days=n)).isoformat()
    row = next((r for r in rows if r["date"] >= target), None)
    return {"after": n, "date": row and row["date"], "pct": row and (row["close"] / base - 1) * 100}


def outcome(rows: list[dict], day: str) -> dict | None:
    """이슈가 시작된 날 이후 첫 거래일(0번째)부터 10거래일 뒤까지의 결과."""
    start = next((i for i, r in enumerate(rows) if r["date"] >= day), None)
    if start is None:
        return None
    w = rows[start:start + WINDOW + 1]
    closes = [r["close"] for r in w]
    peak = closes.index(max(closes))
    surge = max(w, key=lambda r: r["high_pct"] or 0)
    after = rows[start + peak:start + peak + 6]
    return {
        "first": w[0]["date"], "last": w[-1]["date"], "days": len(w) - 1,
        "surge_date": surge["date"], "high_pct": surge["high_pct"], "pct": surge["pct"],
        "surged": (surge["high_pct"] or 0) >= SURGE,
        "peak": peak, "peak_date": w[peak]["date"],
        # 종가 기준으로 고점 전날까지는 사야 했다. 고점이 첫 거래일이면 그날 장중뿐이다.
        "until": w[max(peak - 1, 0)]["date"],
        "after_peak_pct": (after[-1]["close"] / closes[peak] - 1) * 100 if len(after) == 6 else None,
        "next_pct": (closes[1] / closes[0] - 1) * 100 if len(w) > 1 else None,
        "base": closes[0],
        "later": [later(rows, day, n, closes[0]) for n in (3, 7, 14)],
    }


def load() -> dict:
    def stock(case: dict, s: dict) -> dict:
        try:
            result = outcome(market.prices(s["symbol"])["rows"], case["day"])
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            result = None
        return {"reason": case["reason"], **s, "result": result}

    jobs = [(c, s) for c in DATA["cases"] for s in c["stocks"]]
    with ThreadPoolExecutor(4) as pool:
        stocks = list(pool.map(lambda j: stock(*j), jobs))
    done = iter(stocks)
    return DATA | {"cases": [c | {"stocks": [next(done) for _ in c["stocks"]]} for c in DATA["cases"]]}
