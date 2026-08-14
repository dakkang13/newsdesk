"""
무료 뉴스 수집기 — API 키가 전혀 필요 없습니다.

구글 뉴스 RSS(무료, 키 불필요)에서 회사별 기사를 가져와
제목 키워드로 분류/방향성을 매기고 docs/data/news.json 에 저장합니다.
"""

import json
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

KST = timezone(timedelta(hours=9))
ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "docs", "data")
UA = "Mozilla/5.0 (compatible; newsdesk/1.0)"

# ── 분류 규칙 ────────────────────────────────────────────────
# 위에 있는 규칙이 먼저 적용됩니다.
CATEGORY_RULES = [
    ("실적", ["실적", "영업이익", "순이익", "매출", "어닝", "분기", "흑자", "적자",
             "컨센서스", "earnings", "revenue", "profit", "quarter", "eps", "beat", "miss"]),
    ("가이던스", ["가이던스", "전망", "목표주가", "상향", "하향", "예상", "추정",
                "guidance", "outlook", "forecast", "target price", "upgrade", "downgrade"]),
    ("정책", ["정부", "규제", "금리", "한은", "연준", "fed", "관세", "제재", "법안",
             "공정위", "국회", "세제", "policy", "tariff", "regulat", "antitrust", "sanction"]),
    ("사업", ["수주", "계약", "출시", "공장", "증설", "인수", "합병", "투자", "신제품",
             "제휴", "특허", "리콜", "launch", "deal", "acquisition", "merger", "plant", "contract"]),
]

POSITIVE = ["상승", "급등", "강세", "호조", "최대", "신기록", "흑자", "개선", "성장", "증가",
            "돌파", "수주", "호실적", "상향", "기대", "반등", "회복", "surge", "jump", "beat",
            "record", "growth", "rally", "upgrade", "gain", "rise", "strong", "profit"]
NEGATIVE = ["하락", "급락", "약세", "부진", "적자", "감소", "축소", "우려", "리스크", "충격",
            "하향", "경고", "조사", "제재", "리콜", "소송", "파업", "plunge", "drop", "fall",
            "miss", "loss", "cut", "warn", "probe", "lawsuit", "weak", "decline", "slump"]
HIGH_IMPACT = ["잠정실적", "실적발표", "어닝쇼크", "어닝서프라이즈", "사상 최대", "급등", "급락",
               "인수", "합병", "리콜", "제재", "금리", "earnings", "acquisition", "merger", "surge", "plunge"]


def hit(text, words):
    low = text.lower()
    return sum(1 for w in words if w.lower() in low)


def classify(title):
    for cat, words in CATEGORY_RULES:
        if hit(title, words):
            return cat
    return "시장"


def judge(title):
    p, n = hit(title, POSITIVE), hit(title, NEGATIVE)
    if p > n:
        return "긍정"
    if n > p:
        return "부정"
    return "중립"


def impact_of(title, category):
    score = hit(title, HIGH_IMPACT)
    if category in ("실적", "가이던스"):
        score += 1
    return "상" if score >= 2 else "중" if score == 1 else "하"


# ── RSS 수집 ─────────────────────────────────────────────────
def rss_url(entry):
    if entry["kind"] == "macro":
        query = entry["query"]
    else:
        query = entry.get("query") or entry["label"]
    q = urllib.parse.quote(query)
    if entry["market"] == "KR":
        return f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def clean(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    return re.sub(r"\s+", " ", text).strip()


def fetch(entry, cfg, now):
    url = rss_url(entry)
    ctx = ssl.create_default_context()
    items = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=25, context=ctx) as r:
            root = ET.fromstring(r.read())
    except Exception as e:
        print(f"  [FAIL] {entry['label']}: {e}")
        return {**entry, "items": [], "error": str(e)}

    days = cfg["days_macro"] if entry["kind"] == "macro" else cfg["days_stock"]
    cutoff = now - timedelta(days=days)
    seen = set()

    for node in root.findall(".//item"):
        title = clean(node.findtext("title"))
        if not title or title in seen:
            continue
        seen.add(title)

        try:
            pub = parsedate_to_datetime(node.findtext("pubDate")).astimezone(KST)
        except Exception:
            pub = now
        if pub < cutoff:
            continue

        source = clean(node.findtext("source")) or ""
        # 구글 뉴스 제목은 "기사제목 - 매체명" 형태입니다.
        if not source and " - " in title:
            title, source = title.rsplit(" - ", 1)

        cat = classify(title)
        items.append({
            "title": title,
            "category": cat,
            "sentiment": judge(title),
            "impact": impact_of(title, cat),
            "date": pub.strftime("%Y-%m-%d"),
            "time": pub.strftime("%H:%M"),
            "source": source,
            "url": clean(node.findtext("link")),
            "_ts": pub.timestamp(),
        })

    rank = {"상": 0, "중": 1, "하": 2}
    items.sort(key=lambda n: (rank[n["impact"]], -n["_ts"]))
    items = items[: cfg["max_items"]]
    for n in items:
        n.pop("_ts", None)

    print(f"  [OK]   {entry['label']}: {len(items)}건")
    return {**entry, "items": items, "error": None}


def main():
    with open(os.path.join(ROOT, "watchlist.json"), encoding="utf-8") as f:
        cfg = json.load(f)

    now = datetime.now(KST)
    entries = cfg["entries"]
    print(f"{now:%Y-%m-%d %H:%M} 수집 시작 — 대상 {len(entries)}개")

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda e: fetch(e, cfg, now), entries))

    flat = [n for e in results for n in e["items"]]
    payload = {
        "generated_at": now.strftime("%Y-%m-%d %H:%M KST"),
        "date": now.strftime("%Y-%m-%d"),
        "summary": {
            "total": len(flat),
            "earnings": sum(1 for n in flat if n["category"] in ("실적", "가이던스")),
            "positive": sum(1 for n in flat if n["sentiment"] == "긍정"),
            "neutral": sum(1 for n in flat if n["sentiment"] == "중립"),
            "negative": sum(1 for n in flat if n["sentiment"] == "부정"),
            "high_impact": sum(1 for n in flat if n["impact"] == "상"),
        },
        "entries": results,
    }

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "news.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    s = payload["summary"]
    print(f"완료 — 전체 {s['total']}건 / 실적·가이던스 {s['earnings']}건 / 긍정 {s['positive']} 부정 {s['negative']}")
    if s["total"] == 0:
        print("경고: 기사가 하나도 없습니다. watchlist.json 의 query 를 확인하세요.")
        sys.exit(1)


if __name__ == "__main__":
    main()
