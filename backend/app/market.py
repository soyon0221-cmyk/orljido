"""키가 필요 없는 실시간 자료: Google 트렌드 이슈와 Yahoo 일별 시세."""
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx

KST = timezone(timedelta(hours=9))
TRENDS = "https://trends.google.com/trending/rss?geo=KR"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
UA = {"User-Agent": "Mozilla/5.0"}
_cache: dict[str, tuple[float, object]] = {}


def cached(key: str, ttl: int, load):
    if key not in _cache or time.monotonic() - _cache[key][0] >= ttl:
        _cache[key] = (time.monotonic(), load())
    return _cache[key][1]


def parse_trends(xml: str) -> list[dict]:
    items = ET.fromstring(xml).iter("item")
    return [{"keyword": i.findtext("title"), "at": parsedate_to_datetime(i.findtext("pubDate")).astimezone(KST).isoformat()}
            for i in items if i.findtext("title") and i.findtext("pubDate")]


def parse_prices(result: dict) -> dict:
    """전일 종가 대비 등락률을 함께 준다. 빈 날은 뺀다."""
    quote, rows, prev = result["indicators"]["quote"][0], [], None
    for ts, high, close in zip(result["timestamp"], quote["high"], quote["close"], strict=True):
        if close is None:
            continue
        day = datetime.fromtimestamp(ts, KST).date().isoformat()
        rows.append({"date": day, "high": high, "close": close,
                     "high_pct": prev and high and (high / prev - 1) * 100, "pct": prev and (close / prev - 1) * 100})
        prev = close
    at = datetime.fromtimestamp(result["meta"]["regularMarketTime"], KST).isoformat()
    return {"at": at, "price": result["meta"]["regularMarketPrice"], "rows": rows}


def get(url: str, **kw) -> httpx.Response:
    r = httpx.get(url, headers=UA, timeout=10, follow_redirects=True, **kw)
    r.raise_for_status()
    return r


def issues() -> list[dict]:
    return cached("issues", 600, lambda: parse_trends(get(TRENDS).text))


def prices(symbol: str) -> dict:
    # 2026년 첫 거래일의 등락률을 구하려고 2025년 마지막 주부터 받는다.
    params = {"period1": int(datetime(2025, 12, 26, tzinfo=KST).timestamp()), "period2": int(time.time()), "interval": "1d"}
    data = cached(symbol, 60, lambda: parse_prices(get(YAHOO.format(symbol), params=params).json()["chart"]["result"][0]))
    return {**data, "rows": [r for r in data["rows"] if "2026-01-01" <= r["date"] <= "2026-12-31"]}
