# -*- coding: utf-8 -*-
"""schedule_guard.py — 決定這次排程要更新哪個市場（印出 MARKET 與 SLOT，寫進 GITHUB_ENV）

GitHub 的排程常晚幾小時，所以每小時觸發一次，由這裡看台北時間決定：
  18:00～隔天 05:59 → 台股（SLOT = 當天，週一～五）
  06:00～17:59      → 美股（SLOT = 前一天的美股交易日，週一～五）
網頁的資料日期已經是 SLOT 就不用再跑（MARKET=none）。
"""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def asof(market):
    p = ROOT / market / "index.html"
    m = re.search(r'"asof": *"([\d-]{10})"', p.read_text(encoding="utf-8")) if p.exists() else None
    return m[1] if m else ""


def decide(now, done=asof):
    market = "us" if 6 <= now.hour < 18 else "tw"
    slot = (now - timedelta(hours=6)).date() if market == "tw" else now.date() - timedelta(days=1)
    if slot.weekday() >= 5 or done(market) >= slot.isoformat():
        market = "none"
    return market, slot.isoformat()


if __name__ == "__main__":
    m, s = decide(datetime.now(timezone(timedelta(hours=8))))
    print(f"MARKET={m}\nSLOT={s}")
