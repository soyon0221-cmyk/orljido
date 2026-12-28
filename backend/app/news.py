"""RSS로 뉴스 제목을 모아 SQLite에 쌓는다. 본문과 기자 이름은 저장하지 않는다.

한 번만 모으려면: python -m app.news (뒤에 3을 붙이면 3일이 지난 기사는 지운다)
"""
import html
import logging
import os
import re
import sqlite3
import sys
import threading
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.market import KST, UA

DB = Path(os.environ.get("ORLJIDO_DB", Path(__file__).resolve().parents[2] / "data" / "app.db"))
FEEDS = {
    "한국경제": "https://www.hankyung.com/feed/all-news",
    "연합뉴스": "https://www.yna.co.kr/rss/news.xml",
}
# 2026-12-28 측정: 한국경제 50건이 약 77분치, 연합뉴스 120건이 약 57분치였다. 10분이면 몇 번 실패해도 겹친다.
EVERY = 600
SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
  id INTEGER PRIMARY KEY,
  url TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  clean_title TEXT NOT NULL,
  routine INTEGER NOT NULL,
  publisher TEXT NOT NULL,
  published_at TEXT NOT NULL,
  date_kst TEXT NOT NULL,
  collected_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS articles_date ON articles(date_kst);
CREATE INDEX IF NOT EXISTS articles_published ON articles(published_at);
CREATE TABLE IF NOT EXISTS feed_runs (
  id INTEGER PRIMARY KEY,
  publisher TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  items INTEGER NOT NULL DEFAULT 0,
  added INTEGER NOT NULL DEFAULT 0,
  oldest TEXT,
  gap INTEGER NOT NULL DEFAULT 0,
  error TEXT
);
"""
# 키워드를 흐리는 정형 기사. 지우지 않고 표시만 해 둔다.
ROUTINE = re.compile(r"^\s*\[(인사|부고|표|포토|사진|그래픽|알림|게시판|코스피|코스닥|외환)\]|^외국환시세")
TAG = re.compile(r"\[[^\[\]]*\]|\((?:종합\d*보?|\d보|속보|장종료)\)")
log = logging.getLogger("uvicorn.error")


def connect() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def clean_title(title: str) -> str:
    """[단독], (종합) 같은 꼬리표를 떼고 따옴표와 빈칸을 정리한다."""
    text = TAG.sub(" ", title)
    text = re.sub(r"[\"'“”‘’`]", "", text).replace("…", " ").replace("·", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse(xml: bytes) -> list[dict]:
    out = []
    for item in ET.fromstring(xml).iter("item"):
        title = html.unescape(item.findtext("title") or "").strip()
        url = urlsplit((item.findtext("link") or "").strip())
        try:
            at = parsedate_to_datetime(item.findtext("pubDate") or "")
        except ValueError:
            continue
        if not title or url.scheme not in ("http", "https"):
            continue
        # 시간대가 없으면 UTC로 본다. 저장은 모두 한국시간이라 문자열 비교로 정렬된다.
        at = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(KST)
        out.append({"url": f"{url.scheme}://{url.netloc}{url.path}", "title": title, "clean_title": clean_title(title),
                    "routine": bool(ROUTINE.search(title)), "published_at": at.isoformat(timespec="seconds"),
                    "date_kst": at.date().isoformat()})
    return out


def save(con: sqlite3.Connection, publisher: str, items: list[dict], now: datetime) -> dict:
    """새 기사만 넣고, 제목이 고쳐진 기사는 제목만 바꾼다."""
    before = con.execute("SELECT max(published_at) FROM articles WHERE publisher=?", (publisher,)).fetchone()[0]
    oldest = min((i["published_at"] for i in items), default=None)
    stamp = now.isoformat(timespec="seconds")
    with con:
        count = con.execute("SELECT count(*) FROM articles").fetchone()[0]
        con.executemany(
            "INSERT INTO articles(url,title,clean_title,routine,publisher,published_at,date_kst,collected_at) "
            "VALUES (:url,:title,:clean_title,:routine,:publisher,:published_at,:date_kst,:collected_at) "
            "ON CONFLICT(url) DO UPDATE SET title=excluded.title, clean_title=excluded.clean_title, routine=excluded.routine",
            [i | {"publisher": publisher, "collected_at": stamp} for i in items])
        added = con.execute("SELECT count(*) FROM articles").fetchone()[0] - count
        # 이번 목록의 가장 오래된 기사가 지난번 최신 기사보다 뒤면, 그 사이를 놓쳤을 수 있다.
        gap = bool(before and oldest and oldest > before)
        con.execute("INSERT INTO feed_runs(publisher,fetched_at,items,added,oldest,gap) VALUES (?,?,?,?,?,?)",
                    (publisher, stamp, len(items), added, oldest, gap))
    return {"items": len(items), "added": added, "gap": gap}


def collect(client: httpx.Client | None = None) -> dict[str, dict]:
    """한쪽이 실패해도 다른 쪽은 저장한다."""
    result = {}
    own = client or httpx.Client(headers=UA, timeout=15, follow_redirects=True)
    try:
        with closing(connect()) as con:
            for publisher, url in FEEDS.items():
                now = datetime.now(KST)
                try:
                    r = own.get(url)
                    r.raise_for_status()
                    items = parse(r.content)
                    if not items:
                        raise ValueError("기사가 없음")
                    result[publisher] = save(con, publisher, items, now)
                except (httpx.HTTPError, ET.ParseError, ValueError) as e:
                    result[publisher] = {"error": f"{type(e).__name__}: {e}"[:200]}
                    with con:
                        con.execute("INSERT INTO feed_runs(publisher,fetched_at,error) VALUES (?,?,?)",
                                    (publisher, now.isoformat(timespec="seconds"), result[publisher]["error"]))
    finally:
        if client is None:
            own.close()
    return result


def prune(days: int) -> int:
    """오래된 기사를 지운다. GitHub에서 저장 공간이 계속 커지지 않게 할 때만 쓴다."""
    old = (datetime.now(KST) - timedelta(days=days)).isoformat(timespec="seconds")
    with closing(connect()) as con:
        with con:
            count = con.execute("DELETE FROM articles WHERE published_at < ?", (old,)).rowcount
        con.execute("VACUUM")
        return count


def run_forever(stop: threading.Event) -> None:
    while True:
        try:
            log.info("뉴스 수집 %s", collect())
        except Exception:  # 한 번의 오류로 수집이 영영 멈추지 않게 한다
            log.exception("뉴스 수집 실패")
        if stop.wait(EVERY):
            return


def covered(con: sqlite3.Connection, start: datetime, end: datetime) -> bool:
    """그 기간을 두 언론사 모두 빠짐없이 모았는지."""
    a, b = start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")
    for publisher in FEEDS:
        first, last = con.execute("SELECT min(oldest), max(fetched_at) FROM feed_runs WHERE publisher=? AND error IS NULL",
                                  (publisher,)).fetchone()
        if first is None or first > a or last < min(b, (datetime.now(KST) - timedelta(seconds=EVERY * 2)).isoformat()):
            return False
        for run in con.execute("SELECT id, oldest FROM feed_runs WHERE publisher=? AND gap=1", (publisher,)):
            before = con.execute("SELECT max(fetched_at) FROM feed_runs WHERE publisher=? AND error IS NULL AND id<?",
                                 (publisher, run["id"])).fetchone()[0]
            if before < b and run["oldest"] > a:
                return False
    return True


def search(terms: list[str], start: datetime, end: datetime) -> dict:
    """terms 가운데 하나라도 맞는 제목. 한 항목 안의 낱말은 모두 들어 있어야 한다."""
    groups = [t.split() for t in terms if t.split()]
    where = " OR ".join("(" + " AND ".join("instr(lower(title), lower(?)) > 0" for _ in g) + ")" for g in groups) or "0"
    args = [start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds"), *(w for g in groups for w in g)]
    with closing(connect()) as con:
        rows = con.execute("SELECT title, url, publisher, published_at AS at FROM articles "
                           f"WHERE published_at >= ? AND published_at < ? AND ({where}) ORDER BY published_at DESC", args).fetchall()
        return {"count": len(rows), "complete": covered(con, start, end), "articles": [dict(r) for r in rows[:5]]}


def day_window(day) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(), KST)
    return start, start + timedelta(days=1)


def status() -> dict:
    with closing(connect()) as con:
        days = con.execute("SELECT date_kst AS date, publisher, count(*) AS count FROM articles "
                           "GROUP BY 1, 2 ORDER BY 1 DESC, 2").fetchall()
        last = con.execute("SELECT publisher, fetched_at, items, added, gap, error FROM feed_runs "
                           "WHERE id IN (SELECT max(id) FROM feed_runs GROUP BY publisher)").fetchall()
        total, since = con.execute("SELECT count(*), min(published_at) FROM articles").fetchone()
        return {"total": total, "since": since, "last": [dict(r) for r in last], "days": [dict(r) for r in days]}


if __name__ == "__main__":
    print(collect())
    if len(sys.argv) > 1:
        print("지운 기사", prune(int(sys.argv[1])))
