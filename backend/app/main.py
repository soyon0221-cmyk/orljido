"""로컬 전용 API와 프리뷰 화면. 켜져 있는 동안 10분마다 RSS 뉴스를 모은다."""
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles

from app import cases, market, news


@asynccontextmanager
async def lifespan(_: FastAPI):
    stop = threading.Event()
    threading.Thread(target=news.run_forever, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="오를지도", lifespan=lifespan)


@app.get("/api/issues")
def issues() -> list[dict]:
    try:
        return market.issues()
    except (httpx.HTTPError, ValueError, SyntaxError):
        raise HTTPException(502, "실시간 이슈를 받지 못했어요") from None


@app.get("/api/cases")
def case_list() -> dict:
    return cases.load()


@app.get("/api/news")
def news_search(q: Annotated[list[Annotated[str, Query(max_length=60)]], Query(min_length=1, max_length=10)],
                day: date | None = None) -> dict:
    """제목 검색. day가 없으면 최근 24시간, q가 여럿이면 하나라도 맞는 기사."""
    now = datetime.now(market.KST)
    return news.search(q, *(news.day_window(day) if day else (now - timedelta(days=1), now)))


@app.get("/api/news/status")
def news_status() -> dict:
    return news.status()


@app.get("/api/prices/{symbol}")
def prices(symbol: str) -> dict:
    if not (len(symbol) == 9 and symbol[:6].isalnum() and symbol[6:] in (".KS", ".KQ")):
        raise HTTPException(422, "종목 코드가 올바르지 않아요")
    try:
        return market.prices(symbol)
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise HTTPException(502, "시세를 받지 못했어요") from None


app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[2] / "preview", html=True))
