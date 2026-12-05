"""
FarePulse 5 分鐘快取更新腳本（免 Gemini API）

雙引擎設計（專治「價格與香港 Google Flights 不合」）：
1. 主引擎 Playwright Headless Chromium：
   直接帶入 `gl=HK&curr=HKD`（香港銷售點 POS + 港幣）開啟真實 Google Flights 頁面，
   同時擷取預設「最佳 (Best)」分頁前 3 名班次與「最便宜 (Cheapest)」分頁最低價，
   解決 fast-flights 3.1.0 因 Google 前端改版產生的 IndexError 以及美國機房 POS 價差問題。
依賴安裝：
    pip install --upgrade playwright
    python -m playwright install chromium
"""

from __future__ import annotations

import argparse
import json
import re
import time
import traceback
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_JSON_PATH = ROOT_DIR / "flights.json"
OUTPUT_JS_PATH = ROOT_DIR / "flights.js"
HISTORY_PATH = ROOT_DIR / "data" / "price_history.json"
DEBUG_PATH = ROOT_DIR / "data" / "debug_last_run.json"

ORIGIN_CURRENCY = {"HKG": "HKD", "TPE": "TWD", "SIN": "SGD"}
ORIGIN_GL = {"HKG": "HK", "TPE": "TW", "SIN": "SG"}
ORIGIN_LANG = {"HKG": "zh-HK", "TPE": "zh-TW", "SIN": "en"}
DEFAULT_BAG_FEE = {"HKG": 620, "TPE": 2400, "SIN": 110}

CURRENCY_TOKENS = {
    "HKD": ("HK$", "HKD"),
    "TWD": ("NT$", "TWD"),
    "SGD": ("S$", "SGD", "SG$"),
}

FAR_FUTURE_DAYS = 330

# 基本票價通常不含寄艙行李的航空關鍵字（含廉航及輕便票種常見航司）
NO_BAG_KEYWORDS = (
    "HK EXPRESS", "PEACH", "AIRASIA", "SCOOT", "TIGERAIR", "JEJU", "JINAIR",
    "T'WAY", "EASTAR", "JETSTAR", "CEBU", "ZIPAIR", "SPRING", "GREATER BAY",
    "VIETJET", "BATIK", "樂桃", "香港快運", "虎航", "酷航", "亞航", "大灣區", "捷星",
)

AIRLINE_DISPLAY_MAP = {
    "HK Express": "香港快運 (UO)",
    "Peach": "樂桃航空 (MM)",
    "Greater Bay Airlines": "大灣區航空 (HB)",
    "Hong Kong Airlines": "香港航空 (HX)",
    "Cathay Pacific": "國泰航空 (CX)",
    "Jetstar Japan": "捷星日本 (GK)",
    "Jetstar": "捷星航空 (JQ)",
    "ANA": "全日空 (NH)",
    "JAL": "日本航空 (JL)",
    "Japan Airlines": "日本航空 (JL)",
    "EVA Air": "長榮航空 (BR)",
    "China Airlines": "中華航空 (CI)",
    "STARLUX Airlines": "星宇航空 (JX)",
    "Thai AirAsia": "泰國亞航 (FD)",
    "AirAsia": "亞洲航空 (AK)",
    "THAI": "泰國國際航空 (TG)",
    "Korean Air": "大韓航空 (KE)",
    "Asiana Airlines": "韓亞航空 (OZ)",
    "Jeju Air": "濟州航空 (7C)",
    "Air Busan": "釜山航空 (BX)",
    "Scoot": "酷航 (TR)",
    "Singapore Airlines": "新加坡航空 (SQ)",
    "Tigerair Taiwan": "台灣虎航 (IT)",
    "Qantas": "澳洲航空 (QF)",
    "Emirates": "阿聯酋航空 (EK)",
    "Qatar Airways": "卡塔爾航空 (QR)",
    "Lufthansa": "漢莎航空 (LH)",
    "Air France": "法國航空 (AF)",
}

WATCH_ROUTES = [
    {"id": "hkg-kix", "origin": "HKG", "destCode": "KIX", "destCity": "大阪關西", "country": "日本", "region": "jpkr", "departDate": "2027-02-23", "returnDate": "2027-02-28", "days": 5},
    {"id": "hkg-nrt", "origin": "HKG", "destCode": "NRT", "destCity": "東京成田", "country": "日本", "region": "jpkr", "departDate": "2027-01-14", "returnDate": "2027-01-19", "days": 5},
    {"id": "hkg-bkk", "origin": "HKG", "destCode": "BKK", "destCity": "曼谷素萬那普", "country": "泰國", "region": "sea", "departDate": "2027-01-08", "returnDate": "2027-01-12", "days": 4},
    {"id": "hkg-icn", "origin": "HKG", "destCode": "ICN", "destCity": "首爾仁川", "country": "韓國", "region": "jpkr", "departDate": "2027-01-19", "returnDate": "2027-01-23", "days": 4},
    {"id": "hkg-tpe", "origin": "HKG", "destCode": "TPE", "destCity": "台北桃園", "country": "台灣", "region": "twcn", "departDate": "2026-12-17", "returnDate": "2026-12-20", "days": 3},
    {"id": "hkg-cny-cts", "origin": "HKG", "destCode": "CTS", "destCity": "札幌新千歲", "country": "日本", "region": "jpkr", "departDate": "2027-02-06", "returnDate": "2027-02-14", "days": 8, "holidayId": "cny-2027"},
    {"id": "hkg-cny-bkk", "origin": "HKG", "destCode": "BKK", "destCity": "曼谷素萬那普", "country": "泰國", "region": "sea", "departDate": "2027-02-07", "returnDate": "2027-02-13", "days": 6, "holidayId": "cny-2027"},
    {"id": "hkg-easter-nrt", "origin": "HKG", "destCode": "NRT", "destCity": "東京成田（賞櫻季）", "country": "日本", "region": "jpkr", "departDate": "2027-03-26", "returnDate": "2027-04-04", "days": 9, "holidayId": "easter-2027"},
    {"id": "hkg-easter-syd", "origin": "HKG", "destCode": "SYD", "destCity": "悉尼", "country": "澳洲", "region": "longhaul", "departDate": "2027-03-27", "returnDate": "2027-04-05", "days": 9, "holidayId": "easter-2027"},
    {"id": "hkg-buddha-tpe", "origin": "HKG", "destCode": "TPE", "destCity": "台北桃園", "country": "台灣", "region": "twcn", "departDate": "2027-05-13", "returnDate": "2027-05-16", "days": 3, "holidayId": "buddha-2027"},
    {"id": "hkg-buddha-oka", "origin": "HKG", "destCode": "OKA", "destCity": "沖繩那霸", "country": "日本", "region": "jpkr", "departDate": "2027-05-13", "returnDate": "2027-05-16", "days": 3, "holidayId": "buddha-2027"},
    {"id": "hkg-dragon-kix", "origin": "HKG", "destCode": "KIX", "destCity": "大阪關西", "country": "日本", "region": "jpkr", "departDate": "2027-06-09", "returnDate": "2027-06-13", "days": 4, "holidayId": "dragon-2027"},
    {"id": "hkg-dragon-fuk", "origin": "HKG", "destCode": "FUK", "destCity": "福岡", "country": "日本", "region": "jpkr", "departDate": "2027-06-09", "returnDate": "2027-06-13", "days": 4, "holidayId": "dragon-2027"},
    {"id": "hkg-hksar-dad", "origin": "HKG", "destCode": "DAD", "destCity": "峴港", "country": "越南", "region": "sea", "departDate": "2027-07-01", "returnDate": "2027-07-04", "days": 3, "holidayId": "hksar-2027"},
    {"id": "hkg-midautumn-hnd", "origin": "HKG", "destCode": "HND", "destCity": "東京羽田", "country": "日本", "region": "jpkr", "departDate": "2027-09-16", "returnDate": "2027-09-19", "days": 3, "holidayId": "midautumn-2027"},
    {"id": "hkg-national-cts", "origin": "HKG", "destCode": "CTS", "destCity": "札幌新千歲（紅葉）", "country": "日本", "region": "jpkr", "departDate": "2027-10-01", "returnDate": "2027-10-10", "days": 9, "holidayId": "national-2027"},
    {"id": "hkg-xmas-nrt", "origin": "HKG", "destCode": "NRT", "destCity": "東京成田（跨年）", "country": "日本", "region": "jpkr", "departDate": "2027-12-25", "returnDate": "2028-01-02", "days": 8, "holidayId": "xmas-2027"},
    {"id": "tpe-nrt", "origin": "TPE", "destCode": "NRT", "destCity": "東京成田", "country": "日本", "region": "jpkr", "departDate": "2027-02-24", "returnDate": "2027-03-01", "days": 5},
    {"id": "sin-bkk", "origin": "SIN", "destCode": "BKK", "destCity": "曼谷", "country": "泰國", "region": "sea", "departDate": "2027-01-15", "returnDate": "2027-01-19", "days": 4},
]

PRICE_RE = re.compile(r"(HK\$|NT\$|S\$|SG\$|US\$|HKD|TWD|SGD|USD|\$)\s*([\d,]+)", re.I)
TIME_12_RE = re.compile(r"(\d{1,2}:\d{2}\s*[AP]M)\s*[–\-—to]+\s*(\d{1,2}:\d{2}\s*[AP]M)", re.I)
TIME_24_RE = re.compile(r"(\d{1,2}:\d{2})\s*[–\-—]+\s*(\d{1,2}:\d{2})")


def load_json(path: Path, default: object) -> object:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def currency_mismatch(prefix: str, expected: str) -> bool:
    p = prefix.strip().upper()
    if not p:
        return False
    return p not in [t.upper() for t in CURRENCY_TOKENS.get(expected, ())]


def to_24h(t_str: str) -> str:
    s = t_str.strip().upper()
    m = re.match(r"(\d{1,2}):(\d{2})\s*(AM|PM)?", s)
    if not m:
        return s
    hh, mm, ampm = int(m.group(1)), m.group(2), m.group(3)
    if ampm == "PM" and hh != 12:
        hh += 12
    elif ampm == "AM" and hh == 12:
        hh = 0
    return f"{hh:02d}:{mm}"


def format_airline_name(raw_name: str) -> str:
    clean = raw_name.strip()
    if clean in AIRLINE_DISPLAY_MAP:
        return AIRLINE_DISPLAY_MAP[clean]
    for eng, disp in AIRLINE_DISPLAY_MAP.items():
        if clean.lower() == eng.lower():
            return disp
    return clean


def build_user_url(route: dict) -> str:
    origin = route["origin"]
    currency = ORIGIN_CURRENCY.get(origin, "HKD")
    gl = ORIGIN_GL.get(origin, "HK")
    hl = ORIGIN_LANG.get(origin, "zh-HK")
    q = f"Flights from {origin} to {route['destCode']} on {route['departDate']} through {route['returnDate']}"
    return f"https://www.google.com/travel/flights?q={quote(q)}&curr={currency}&gl={gl}&hl={hl}"


def build_scrape_url(route: dict) -> str:
    origin = route["origin"]
    currency = ORIGIN_CURRENCY.get(origin, "HKD")
    gl = ORIGIN_GL.get(origin, "HK")
    q = f"Flights from {origin} to {route['destCode']} on {route['departDate']} through {route['returnDate']}"
    return f"https://www.google.com/travel/flights?q={quote(q)}&curr={currency}&gl={gl}&hl=en"


def parse_flight_card_text(raw_text: str, expected_currency: str) -> dict | None:
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if len(lines) < 3 or len(lines) > 28:
        return None
    full = " ".join(lines)
    if full.lower().count("round trip") > 2:
        return None

    # 1) Stops
    lower_full = full.lower()
    if "nonstop" in lower_full:
        stops = 0
    else:
        sm = re.search(r"(\d+)\s*stop", lower_full)
        if not sm:
            return None
        stops = int(sm.group(1))

    # 2) Time range
    tm = TIME_12_RE.search(full) or TIME_24_RE.search(full)
    if not tm:
        return None
    time_range = f"{to_24h(tm.group(1))} → {to_24h(tm.group(2))}"

    # 3) Price
    pm = PRICE_RE.search(full)
    if not pm:
        return None
    prefix, num_str = pm.group(1), pm.group(2)
    price = int(num_str.replace(",", ""))
    if price <= 0:
        return None

    # 4) Airline line
    skip_re = re.compile(
        r"^(\d{1,2}:\d{2}|[–\-—+12]+$|\d+\s*hr|\d+\s*min|nonstop|\d+\s*stop|"
        r".*co2.*|.*emissions.*|.*round trip.*|.*separate tickets.*|.*self-transfer.*|"
        r"^[A-Z]{3}\s*[–\-—]\s*[A-Z]{3}$|(?:HK\$|NT\$|S\$|US\$|\$)\s*[\d,]+)",
        re.I,
    )
    airline_raw = ""
    saw_time = False
    for ln in lines:
        if re.search(r"\d{1,2}:\d{2}", ln):
            saw_time = True
            continue
        if not saw_time:
            continue
        if skip_re.match(ln):
            continue
        if len(ln) >= 2:
            airline_raw = ln
            break

    if not airline_raw:
        airline_raw = "未知航空"

    return {
        "airline": format_airline_name(airline_raw),
        "airlineRaw": airline_raw,
        "price": price,
        "priceRaw": f"{prefix}{num_str}",
        "currencyPrefix": prefix,
        "currencyMismatch": currency_mismatch(prefix, expected_currency),
        "direct": stops == 0,
        "stops": stops,
        "time": time_range,
    }


def extract_cards_from_page(page, expected_currency: str) -> tuple[list[dict], list[str]]:
    raw_texts: list[str] = page.evaluate(
        """() => Array.from(document.querySelectorAll('li'))
            .map(el => (el.innerText || '').trim())
            .filter(t => t.length > 20 && t.length < 600)"""
    )
    parsed = []
    seen = set()
    samples = []
    for txt in raw_texts:
        row = parse_flight_card_text(txt, expected_currency)
        if not row:
            continue
        if len(samples) < 5:
            samples.append(" | ".join(ln.strip() for ln in txt.splitlines() if ln.strip()))
        key = (row["airline"], row["time"], row["price"])
        if key in seen:
            continue
        seen.add(key)
        parsed.append(row)
    return parsed, samples


def extract_cheapest_tab_price(page, expected_currency: str) -> int | None:
    try:
        tab_texts: list[str] = page.evaluate(
            """() => Array.from(document.querySelectorAll('[role="tab"]'))
                .map(el => (el.innerText || '').trim())"""
        )
        for t in tab_texts:
            if "cheapest" in t.lower():
                pm = PRICE_RE.search(t)
                if pm and not currency_mismatch(pm.group(1), expected_currency):
                    return int(pm.group(2).replace(",", ""))
    except Exception:
        pass
    return None


def scrape_route_playwright(context, route: dict, dbg: dict) -> dict | None:
    currency = ORIGIN_CURRENCY.get(route["origin"], "HKD")
    scrape_url = build_scrape_url(route)
    user_url = build_user_url(route)
    dbg["scrapeUrl"] = scrape_url

    page = context.new_page()
    try:
        page.goto(scrape_url, wait_until="domcontentloaded", timeout=30000)
        # 等待航班結果出現，再多等 2.5 秒讓 OTA/航空即時報價完全穩定
        try:
            page.wait_for_function(
                """() => Array.from(document.querySelectorAll('li')).some(
                    el => /Nonstop|\\d+\\s*stop/i.test(el.innerText || '') && /\\$[\\s]*[\\d,]+/.test(el.innerText || '')
                )""",
                timeout=14000,
            )
            page.wait_for_timeout(2500)
        except Exception:
            page.wait_for_timeout(3000)

        best_rows, best_samples = extract_cards_from_page(page, currency)
        cheapest_badge_price = extract_cheapest_tab_price(page, currency)

        # 點擊 Cheapest 分頁取得「最便宜」分頁前 3 名
        cheapest_rows: list[dict] = []
        try:
            cheapest_tab = page.locator('[role="tab"]').filter(has_text=re.compile(r"Cheapest", re.I)).first
            if cheapest_tab.count() > 0:
                cheapest_tab.click(timeout=3000)
                page.wait_for_timeout(1800)
                cheapest_rows, _ = extract_cards_from_page(page, currency)
        except Exception as exc:
            dbg["cheapestTabClickError"] = repr(exc)[:200]

        dbg["noBag"] = {
            "bestCount": len(best_rows),
            "cheapestCount": len(cheapest_rows),
            "cheapestBadgePrice": cheapest_badge_price,
            "rawSamples": best_samples,
            "bestTop3": best_rows[:3],
            "cheapestTop3": cheapest_rows[:3],
        }

        all_valid = [r for r in (best_rows + cheapest_rows) if not r["currencyMismatch"]]
        if not all_valid:
            if best_rows and best_rows[0]["currencyMismatch"]:
                dbg["currencyMismatch"] = True
                return unavailable_record(
                    route,
                    note=f"幣別不符（抓到 {best_rows[0]['priceRaw']}，預期 {currency}），已暫停顯示",
                )
            return None

        # 預設顯示價對齊 Google Flights 預設打開的「最佳 (Best)」首班最低價（避免點過去第一眼價差），
        # 並同時保存「最便宜 (Cheapest)」分頁最低價供卡片雙重顯示！
        best_sorted = sorted([r for r in best_rows if not r["currencyMismatch"]], key=lambda r: r["price"])
        cheap_sorted = sorted([r for r in cheapest_rows if not r["currencyMismatch"]], key=lambda r: r["price"])

        primary = best_sorted[0] if best_sorted else cheap_sorted[0]
        primary_price = primary["price"]

        cheapest_candidates = [primary_price]
        if cheapest_badge_price:
            cheapest_candidates.append(cheapest_badge_price)
        if cheap_sorted:
            cheapest_candidates.append(cheap_sorted[0]["price"])
        cheapest_price = min(cheapest_candidates)

        airline = primary["airline"]

        def row_is_no_bag(r: dict) -> bool:
            u = (r["airline"] + " " + r.get("airlineRaw", "")).upper()
            return any(kw in u for kw in NO_BAG_KEYWORDS)

        is_no_bag = row_is_no_bag(primary)
        est_fee = DEFAULT_BAG_FEE.get(route["origin"], 620) if is_no_bag else 0

        def clean_top(rows: list[dict]) -> list[dict]:
            return [
                {
                    "airline": r["airline"],
                    "price": r["price"],
                    "direct": r["direct"],
                    "stops": r["stops"],
                    "time": r["time"],
                }
                for r in rows[:3]
            ]

        # 計算「含寄艙行李」同級比較 Top 3（傳統航空不加價、無寄艙廉航加估算行李費後重新排序）
        bag_fee_unit = DEFAULT_BAG_FEE.get(route["origin"], 620)
        bag_candidates = []
        for r in [x for x in best_rows if not x["currencyMismatch"]]:
            nb = row_is_no_bag(r)
            total_bag_p = r["price"] + (bag_fee_unit if nb else 0)
            tag = "加寄艙估" if nb else "已含寄艙"
            bag_candidates.append({
                "airline": f"{r['airline']} ({tag})",
                "price": total_bag_p,
                "direct": r["direct"],
                "stops": r["stops"],
                "time": r["time"],
                "_nb": nb,
            })
        bag_candidates.sort(key=lambda x: x["price"])
        best_with_bag_price = bag_candidates[0]["price"] if bag_candidates else (primary_price + est_fee)
        top_bag_display = [{k: v for k, v in x.items() if k != "_nb"} for x in bag_candidates[:3]]

        # 保留網頁版預設打開看到的「最佳」分頁原序前 3 名
        best_in_order = [r for r in best_rows if not r["currencyMismatch"]][:3]
        top_display = clean_top(best_in_order if best_in_order else cheap_sorted)

        return {
            **route,
            "status": "ok",
            "saleStatus": "unreleased" if days_ahead_of(route) > FAR_FUTURE_DAYS else "open",
            "airline": airline,
            "direct": primary["direct"],
            "price": primary_price,
            "cheapestTabPrice": cheapest_price,
            "priceWithBag": best_with_bag_price,
            "baggagePriceSource": "included" if not is_no_bag else "estimated",
            "baggageIncluded": not is_no_bag,
            "baggageFee": max(0, best_with_bag_price - primary_price),
            "topFlightsNoBag": top_display,
            "topFlightsCheapest": clean_top(cheap_sorted),
            "topFlightsWithBag": top_bag_display,
            "googleUrlNoBag": user_url,
            "googleUrlWithBag": user_url,
            "cachedAt": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        page.close()


def try_fast_flights_diag(route: dict) -> dict:
    """額外記錄 fast-flights (language='en') 的結果或完整 traceback 以供比對診斷"""
    try:
        import fast_flights as ff

        currency = ORIGIN_CURRENCY.get(route["origin"], "HKD")
        q = ff.create_query(
            flights=[
                ff.FlightQuery(date=route["departDate"], from_airport=route["origin"], to_airport=route["destCode"]),
                ff.FlightQuery(date=route["returnDate"], from_airport=route["destCode"], to_airport=route["origin"]),
            ],
            seat="economy",
            trip="round-trip",
            currency=currency,
            language="en",
            passengers=ff.Passengers(adults=1),
        )
        res = ff.get_flights(q)
        flist = res if isinstance(res, list) else list(getattr(res, "flights", None) or [])
        return {
            "count": len(flist),
            "firstPrice": str(getattr(flist[0], "price", "")) if flist else None,
        }
    except Exception:
        return {"error": traceback.format_exc()[-500:]}


def days_ahead_of(route: dict) -> int:
    return (date.fromisoformat(route["departDate"]) - datetime.now(timezone.utc).date()).days


def unavailable_record(route: dict, note: str | None = None) -> dict:
    ahead = days_ahead_of(route)
    far = ahead > FAR_FUTURE_DAYS
    url = build_user_url(route)
    default_note = (
        "距離出發逾 330 日，多數航空公司尚未開放訂位"
        if far else "本輪暫無即時報價，請直接前往 Google Flights 確認"
    )
    return {
        **route,
        "status": "unavailable",
        "saleStatus": "unreleased" if far else "open",
        "price": None,
        "cheapestTabPrice": None,
        "priceWithBag": None,
        "avg30d": None,
        "topFlightsNoBag": [],
        "topFlightsCheapest": [],
        "topFlightsWithBag": [],
        "googleUrlNoBag": url,
        "googleUrlWithBag": url,
        "statusNote": note or default_note,
        "cachedAt": datetime.now(timezone.utc).isoformat(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Update FarePulse flight cache")
    parser.add_argument("--only", default="", help="逗號分隔的航線 id（留空代表全部）")
    args = parser.parse_args()
    only_ids = {s.strip() for s in args.only.split(",") if s.strip()}

    history: dict[str, list[int]] = load_json(HISTORY_PATH, {})  # type: ignore[assignment]
    prev_payload: dict = load_json(OUTPUT_JSON_PATH, {})  # type: ignore[assignment]
    prev_by_id = {
        d["id"]: d for d in prev_payload.get("deals", [])
        if isinstance(d, dict) and "id" in d
    }

    from playwright.sync_api import sync_playwright

    debug_routes: dict[str, dict] = {}
    deals: list[dict] = []

    print(f"[INIT] engine=playwright-chromium (gl=HK/TW/SG POS) only={sorted(only_ids) or 'ALL'}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context(
            locale="en-US",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 900},
        )
        # 預設同意 Google Cookie，避免在歐美機房被導向 consent.google.com
        context.add_cookies([
            {
                "name": "SOCS",
                "value": "CAISHAgBEhJnd3NfMjAyNDAxMDEtMF9SQzIaAmVuIAEaBgiA_LyuBg",
                "domain": ".google.com",
                "path": "/",
            }
        ])

        for idx, route in enumerate(WATCH_ROUTES):
            rid = route["id"]
            if only_ids and rid not in only_ids:
                if rid in prev_by_id:
                    deals.append(prev_by_id[rid])
                continue

            dbg: dict = {"noBag": None, "error": None, "currencyMismatch": False}
            debug_routes[rid] = dbg

            item = None
            try:
                item = scrape_route_playwright(context, route, dbg)
            except Exception:
                dbg["error"] = traceback.format_exc()[-600:]

            if item and item.get("price") is not None:
                hist_list = history.setdefault(rid, [])
                hist_list.append(item["price"])
                history[rid] = hist_list[-120:]
                avg_price = int(round(sum(history[rid]) / len(history[rid])))
                item["avg30d"] = max(avg_price, item["price"])
                deals.append(item)
                print(
                    f"[{rid}] OK best={item['price']} cheapestTab={item.get('cheapestTabPrice')} "
                    f"airline={item['airline']} top={len(item['topFlightsNoBag'])}"
                )
            elif item is not None:
                deals.append(item)
                print(f"[{rid}] MISMATCH/NOTE note={item.get('statusNote')}")
            else:
                prev = prev_by_id.get(rid)
                if prev and prev.get("price") is not None:
                    deals.append(prev)
                    print(f"[{rid}] FALLBACK=prev({prev.get('price')}) err={dbg.get('error')}")
                else:
                    deals.append(unavailable_record(route))
                    print(f"[{rid}] UNAVAILABLE err={dbg.get('error')}")

            time.sleep(0.6)

        context.close()
        browser.close()

    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    debug_payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "engine": "playwright-chromium (Google Flights gl=HK/TW/SG)",
        "routes": debug_routes,
    }
    DEBUG_PATH.write_text(json.dumps(debug_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "ttlSeconds": 300,
        "source": "Google Flights 實時快取 (gl=HK · HKD)",
        "deals": deals,
    }
    json_text = json.dumps(payload, ensure_ascii=False, indent=2)
    OUTPUT_JSON_PATH.write_text(json_text, encoding="utf-8")
    OUTPUT_JS_PATH.write_text(f"window.__FAREPULSE_LIVE__ = {json_text};\n", encoding="utf-8")
    ok = sum(1 for d in deals if d.get("price") is not None)
    print(f"[OK] {ok}/{len(deals)} 條航線有即時報價，已寫入 {OUTPUT_JSON_PATH.name}、{OUTPUT_JS_PATH.name} 與 {DEBUG_PATH.name}")


if __name__ == "__main__":
    main()
