"""서버 없이 열리는 HTML 한 파일로 내보낸다. 주가, 사례, 최근 기사, 글꼴을 파일 안에 담는다.

uv run python export_html.py        내 PC용 파일과 웹용 파일을 모두 만든다 (매일 자동 실행은 daily.py)
uv run python export_html.py --web  웹용만 만든다 (GitHub가 10분마다 실행)
"""
import base64
import io
import json
import re
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
from fontTools import subset
from fontTools.ttLib import TTFont

from app import cases, market, news

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "오를지도.html"
WEB = ROOT / "data" / "web" / "index.html"  # 링크로 올리는 파일
ABOUT = ('<meta name="claude:search" content="황당한 이슈에 이름이나 인연이 엮여 급등한 국내 종목을 모은 한국어 화면. '
         '키워드를 누르면 급등 이유, 관련 기사, 이슈 뒤 3일·7일·14일 등락률과 2026년 주가 그래프를 볼 수 있다. 테마주, 급등주 사례 모음.">')
PRETENDARD = "https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/variable/woff2/PretendardVariable.woff2"
GOOGLE = "https://fonts.googleapis.com/css2?family={}&display=swap&text={}"


WEB_STATUS = """    $('status').textContent = `뉴스 제목 ${SNAPSHOT.total.toLocaleString('ko-KR')}건을 살펴봤어요. ${SNAPSHOT.stamp}에 확인했고 약 10분마다 새로 받아요.`
      + (SNAPSHOT.failed.length ? ` ${SNAPSHOT.failed.join(', ')}는 이번에 받지 못했어요.` : '');
"""
# 열어 둔 화면도 새로고침 없이 바뀌게 한다. 보고 있던 후보는 그대로 둔다.
WEB_REFRESH = """async function refresh() {
  try {
    const r = await fetch(`DATA_URL?t=${Date.now()}`, { cache: 'no-store' }), d = r.ok && await r.json();
    if (!d || d.stamp === SNAPSHOT.stamp) return;
    Object.assign(SNAPSHOT, d); loadStatus();
    if (current) { loadLive(current); loadCasePrice(current); }
  } catch { /* 다음 번에 다시 받는다 */ }
}
setInterval(refresh, 120_000);
</script>"""
LIVE_URL = "https://soyon0221-cmyk.github.io/orljido/data.json"


def replace(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise SystemExit(f"화면 코드가 바뀌어 내보낼 수 없어요: {old[:60]!r} {text.count(old)}곳")
    return text.replace(old, new)


def face(family: str, weight: str, data: bytes) -> str:
    return (f"@font-face{{font-family:'{family}';font-weight:{weight};font-display:swap;"
            f"src:url(data:font/woff2;base64,{base64.b64encode(data).decode()}) format('woff2')}}")


def get(client: httpx.Client, url: str) -> httpx.Response:
    r = client.get(url)
    r.raise_for_status()
    return r


def pretendard(client: httpx.Client, chars: str) -> str:
    """쓰는 글자만 남겨 크기를 줄인다."""
    font = TTFont(io.BytesIO(get(client, PRETENDARD).content))
    options = subset.Options()
    options.flavor = "woff2"
    tool = subset.Subsetter(options)
    tool.populate(text=chars)
    tool.subset(font)
    out = io.BytesIO()
    font.flavor = "woff2"
    font.save(out)
    return face("Pretendard Variable", "45 920", out.getvalue())


def google(client: httpx.Client, family: str, query: str, chars: str) -> str:
    css = get(client, GOOGLE.format(query, quote(chars, safe=""))).text
    blocks = re.findall(r"font-weight: ([^;]+);.*?url\((https://fonts\.gstatic\.com/[^)]+)\)", css, re.DOTALL)
    if not blocks:
        raise SystemExit(f"글꼴을 받지 못했어요: {family}")
    return "".join(face(family, w, get(client, u).content) for w, u in {b[0]: b for b in blocks}.values())


def write(path: Path, text: str) -> None:
    """쓰다가 끊겨도 전 파일이 남도록 다 쓴 뒤 바꾼다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def main() -> None:
    data = cases.load()
    symbols = {c["stocks"][0]["symbol"] for c in data["cases"]}
    if any(s["result"] is None for c in data["cases"] for s in c["stocks"]):
        raise SystemExit("시세를 받지 못한 종목이 있어요. 잠시 뒤 다시 해 주세요.")
    prices = {}
    for s in sorted(symbols):
        p = market.prices(s)
        prices[s] = p | {"rows": [{"date": r["date"], "close": round(r["close"], 2), "pct": r["pct"] and round(r["pct"], 4)} for r in p["rows"]]}
    now = datetime.now(market.KST)
    recent = {c["keyword"]: news.search(c["terms"], now - timedelta(days=1), now) for c in data["cases"]}
    stamp = f"{now.month}월 {now.day}일 {'오전' if now.hour < 12 else '오후'} {now.hour % 12 or 12}:{now:%M}"
    with closing(news.connect()) as con:
        total = con.execute("SELECT count(*) FROM articles WHERE published_at >= ?",
                            ((now - timedelta(days=1)).isoformat(timespec="seconds"),)).fetchone()[0]
    failed = [r["publisher"] for r in news.status()["last"] if r["error"]]
    live = {"prices": prices, "news": recent, "stamp": stamp, "total": total, "failed": failed}
    # </script>로 끊기지 않게 <를 바꾼다.
    blob = json.dumps({"cases": data} | live, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")

    page = (ROOT / "preview" / "index.html").read_text(encoding="utf-8")
    start = page.index("async function api(path) {")
    page = page[:start] + ("// 서버 대신 이 파일에 담아 둔 자료를 쓴다.\nasync function api(path) {\n"
        "  return structuredClone(path === '/api/cases' ? SNAPSHOT.cases : SNAPSHOT.prices[path.split('/').at(-1)]);\n}\n"
        ) + page[page.index("\n}\n", start) + 3:]
    start = page.index("async function loadLive(c) {")
    page = page[:start] + ("""function loadLive(c) {
  const n = SNAPSHOT.news[c.keyword], known = new Set(c.news.map(a => a[1]));
  $('live').textContent = n.count ? `마지막 업데이트 전 24시간에 모은 새 기사 ${n.count}건이 있어요` : '이슈가 있던 때의 기사예요';
  $('news').replaceChildren(...newsRows(n.articles.filter(a => !known.has(a.url))), ...c.news.map(a => article(...a)));
}
""") + page[page.index("\n}\n", start) + 3:]
    start = page.index("async function loadStatus() {")
    page = page[:start] + ("async function loadStatus() {\n  $('status').textContent = `${SNAPSHOT.stamp}에 업데이트했어요. 만든 PC에서 매일 새로 바뀌고, 복사해 보낸 파일은 그대로예요.`;\n"
        "  return true;\n}\n") + page[page.index("\n}\n", start) + 3:]
    page = re.sub(r"^setInterval\(.*\n", "", page, flags=re.MULTILINE)
    page = re.sub(r"^const newsUrl = .*\n", "", page, flags=re.MULTILINE)
    page = replace(page, "<script>\n", f"<script>\nconst SNAPSHOT = {blob};\n")

    line = next(x for x in page.splitlines(keepends=True) if "SNAPSHOT.stamp}에 업데이트했어요." in x)
    web = replace(page, line, WEB_STATUS)
    web = replace(replace(web, "</title>", f"</title>\n{ABOUT}"), "</script>", WEB_REFRESH.replace("DATA_URL", "data.json"))
    write(WEB, web)
    write(WEB.with_name("data.json"), json.dumps(live, ensure_ascii=False, separators=(",", ":")))
    print(WEB, f"뉴스 {total}건, 새 기사 {sum(n['count'] for n in recent.values())}건")
    if "--web" in sys.argv:
        return

    # 받은 사람의 PC에서도 새로 바뀌게 공개 주소의 자료를 받는다. 인터넷이 없으면 담아 둔 자료를 보여준다.
    page = replace(page, line, WEB_STATUS)
    page = replace(page, "</script>", WEB_REFRESH.replace("DATA_URL", LIVE_URL).replace("</script>", "refresh();\n</script>"))
    page = re.sub(r'<link rel="stylesheet"[^>]*>\n', "", page)

    ascii_ = "".join(map(chr, range(32, 127)))
    chars = "".join(sorted(set(page + ascii_ + "오전오후년월일원")))
    with httpx.Client(headers=market.UA, timeout=60, follow_redirects=True) as client:
        fonts = (pretendard(client, chars) + google(client, "IBM Plex Sans", "IBM+Plex+Sans:wght@400;600;700", ascii_)
                 + google(client, "Black Han Sans", "Black+Han+Sans", "오를지도"))
    page = replace(page, "<style>\n", f"<style>\n{fonts}\n")
    write(OUT, page)
    print(OUT, f"{OUT.stat().st_size / 1e6:.2f}MB, 글자 {len(chars)}개, 종목 {len(prices)}개")


if __name__ == "__main__":
    main()
