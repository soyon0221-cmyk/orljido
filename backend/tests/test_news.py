from datetime import date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app import news
from app.main import app
from app.market import KST

NOW = datetime(2026, 12, 28, 15, 0, tzinfo=KST)


@pytest.fixture(autouse=True)
def db(monkeypatch, tmp_path):
    monkeypatch.setattr(news, "DB", tmp_path / "t.db")


def feed(*items):
    rows = "".join(f"<item><title><![CDATA[{t}]]></title><link>{u}</link><pubDate>{d}</pubDate></item>" for t, u, d in items)
    return f"<rss><channel>{rows}</channel></rss>".encode()


def one(title="모나미 급등", url="https://a.kr/1", at="Mon, 28 Dec 2026 14:00:00 +0900"):
    return news.parse(feed((title, url, at)))


def test_kst_date_around_midnight():
    assert one(at="Mon, 28 Dec 2026 14:59:59 GMT")[0]["date_kst"] == "2026-12-28"
    assert one(at="Mon, 28 Dec 2026 15:00:00 GMT")[0]["date_kst"] == "2026-12-29"
    assert one(at="Mon, 28 Dec 2026 15:00:00 -0000")[0]["published_at"] == "2026-12-29T00:00:00+09:00"


def test_bad_items_are_skipped():
    xml = feed(("날짜 없음", "https://a.kr/1", ""), ("나쁜 링크", "javascript:alert(1)", "Mon, 28 Dec 2026 14:00:00 +0900"))
    assert news.parse(xml) == []


@pytest.mark.parametrize(("raw", "expected"), [
    ("[단독] SK하이닉스, '3D 적층 디램' 낙점…삼성과 승부", "SK하이닉스, 3D 적층 디램 낙점 삼성과 승부"),
    ("코스피 최고치 마감(종합2보)", "코스피 최고치 마감"),
    ("'AI 불안'에 총기 더 산다", "AI 불안에 총기 더 산다"),
    ("환율(28일) 상승", "환율(28일) 상승"),
])
def test_clean_title(raw, expected):
    assert news.clean_title(raw) == expected


def test_routine_articles_are_marked():
    assert one("[부고] 홍길동씨 부친상")[0]["routine"] and not one("[단독] 모나미 급등")[0]["routine"]


def test_same_link_is_saved_once_and_title_is_updated():
    with news.connect() as con:
        assert news.save(con, "연합뉴스", one(url="https://a.kr/1?utm=x"), NOW)["added"] == 1
        again = news.save(con, "연합뉴스", one("모나미 급등(종합)", "https://a.kr/1#top"), NOW)
        assert (again["added"], again["gap"]) == (0, False)
        assert [r["title"] for r in con.execute("SELECT title FROM articles")] == ["모나미 급등(종합)"]


def test_gap_is_recorded_when_feeds_do_not_overlap():
    with news.connect() as con:
        news.save(con, "연합뉴스", one(), NOW)
        assert news.save(con, "연합뉴스", one(url="https://a.kr/2", at="Mon, 28 Dec 2026 14:30:00 +0900"), NOW)["gap"]


def test_one_broken_feed_does_not_stop_the_other():
    def handler(r):
        return httpx.Response(500) if "yna" in str(r.url) else httpx.Response(200, content=feed(
            ("모나미 급등", "https://a.kr/1", "Mon, 28 Dec 2026 14:00:00 +0900")))
    r = news.collect(httpx.Client(transport=httpx.MockTransport(handler)))
    assert r["한국경제"]["added"] == 1 and "error" in r["연합뉴스"]
    assert [x["error"] is None for x in news.status()["last"]].count(False) == 1


def test_search_words_and_missing_period():
    with news.connect() as con:
        news.save(con, "연합뉴스", one("삼성전자, 공조 회사 인수") + one("LG전자 실적", "https://a.kr/2"), NOW)
    start, end = news.day_window(date(2026, 12, 28))
    assert news.search(["삼성전자 공조"], start, end)["count"] == 1
    assert news.search(["없는말", "lg전자"], start, end)["count"] == 1
    assert news.search(["%"], start, end)["count"] == 0
    assert news.search(["삼성전자"], start, end)["complete"] is False


def test_covered_only_without_gap():
    now = datetime.now(KST)
    def item(minutes, url):
        return [{"url": url, "title": "x", "clean_title": "x", "routine": False, "date_kst": "2026-01-01",
                 "published_at": (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")}]
    with news.connect() as con:
        for p in news.FEEDS:
            news.save(con, p, item(120, f"https://a.kr/{p}1"), now - timedelta(minutes=60))
            news.save(con, p, item(120, f"https://a.kr/{p}1"), now)
        assert news.covered(con, now - timedelta(minutes=100), now)
        assert not news.covered(con, now - timedelta(minutes=180), now)
        news.save(con, "연합뉴스", item(5, "https://a.kr/new"), now)
        assert not news.covered(con, now - timedelta(minutes=100), now + timedelta(minutes=1))


def test_api():
    c = TestClient(app)
    assert c.get("/api/news", params={"q": "모나미"}).json() == {"count": 0, "complete": False, "articles": []}
    assert c.get("/api/news").status_code == 422
    assert c.get("/api/news/status").json()["total"] == 0


def test_prune_removes_only_old_articles():
    now = datetime.now(KST)
    with news.connect() as con:
        for n in (1, 5):
            at = (now - timedelta(days=n)).strftime("%a, %d %b %Y %H:%M:%S +0900")
            news.save(con, "연합뉴스", one(url=f"https://a.kr/{n}", at=at), now)
    assert news.prune(3) == 1
    assert news.status()["total"] == 1
