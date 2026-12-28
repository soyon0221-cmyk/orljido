"""하루 한 번 뉴스를 모으고 오를지도.html을 다시 만든다. 윈도우 예약 작업 '오를지도 매일 업데이트'가 실행한다.

실패하면 5분 뒤 다시 하고, 끝내 안 되면 어제 파일을 그대로 둔다. 결과는 data/daily.log에 남는다.
"""
import logging
import sys
import time

import export_html
from app import news

TRIES = 3
log = logging.getLogger("daily")


def main() -> int:
    logging.basicConfig(filename=export_html.ROOT / "data" / "daily.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("fontTools").setLevel(logging.WARNING)
    try:
        log.info("뉴스 %s", news.collect())
    except Exception:  # 뉴스를 못 받아도 주가는 새로 고친다
        log.exception("뉴스 수집 실패")
    for n in range(1, TRIES + 1):
        try:
            export_html.main()
            log.info("업데이트 완료")
            return 0
        except (Exception, SystemExit) as e:  # noqa: BLE001 어떤 오류든 기록하고 다시 한다
            log.error("%d번째 실패: %s: %s", n, type(e).__name__, e)
        if n < TRIES:
            time.sleep(300)
    return 1


if __name__ == "__main__":
    sys.exit(main())
