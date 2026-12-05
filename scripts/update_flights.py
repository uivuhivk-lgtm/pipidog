"""
FarePulse 5 分鐘快取更新腳本（免 Gemini API）
採用 GitHub 開源專案 AWeirdDev/flights (fast-flights) 直接向 Google Flights 抓取結構化票價。

準確度與容錯設計：
1. 自動偵測 fast-flights v3 (create_query/FlightQuery) 與 v2 (create_filter/FlightData) 介面，避免版本差異崩潰
2. 同時實抓「不含寄艙行李」(checked_bags=0) 與「含 1 件寄艙行李」(checked_bags=1) 兩組真實報價
3. 幣別校驗防呆：若回傳字串幣別與預期（HKD/TWD/SGD）不符，暫停顯示該筆價格，絕不把美元當港幣顯示
4. 輸出每條航線 Top 3 班次與 data/debug_last_run.json 完整原始診斷紀錄，方便與 Google Flights 對照
5. 支援 --only <id1,id2> 只更新指定航線做快速對價測試，其餘航線保留既有快取
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

ff = importlib.import_module("fast_flights")
try:
    from importlib.metadata import version as _pkg_version

    FF_VERSION = _pkg_version("fast-flights")
except Exception:
    FF_VERSION = str(getattr(ff, "__version__", "unknown"))

HAS_V3 = hasattr(ff, "create_query") and hasattr(ff, "FlightQuery")
HAS_V2_FILTER = (
    hasattr(ff, "create_filter")
    and hasattr(ff, "get_flights_from_filter")
    and hasattr(ff, "FlightData")
)
HAS_V2 = hasattr(ff, "FlightData") and hasattr(ff, "get_flights")

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_JSON_PATH = ROOT_DIR / "flights.json"
OUTPUT_JS_PATH = ROOT_DIR / "flights.js"
HISTORY_PATH = ROOT_DIR / "data" / "price_history.json"
DEBUG_PATH = ROOT_DIR / "data" / "debug_last_run.json"

ORIGIN_CURRENCY = {"HKG": "HKD", "TPE": "TWD", "SIN": "SGD"}
ORIGIN_LANG = {"HKG": "zh-HK", "TPE": "zh-TW", "SIN": "en"}
DEFAULT_BAG_FEE = {"HKG": 620, "TPE": 2400, "SIN": 110}

CURRENCY_TOKENS = {
    "HKD": ("HK$", "HKD"),
    "TWD": ("NT$", "TWD"),
    "SGD": ("S$", "SGD", "SG$"),
}

SLEEP_SECONDS = 1.0
FAR_FUTURE_DAYS = 330

LCC_KEYWORDS = (
    "HK EXPRESS", "PEACH", "AIRASIA", "SCOOT", "TIGERAIR", "JEJU", "JINAIR",
    "T'WAY", "EASTAR", "JETSTAR", "CEBU", "ZIPAIR", "SPRING",
    "樂桃", "香港快運", "虎航", "酷航", "亞航",
)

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


def parse_price(raw_price: object) -> int | None:
    if isinstance(raw_price, (int, float)):
        return int(round(raw_price))
    if not raw_price:
        return None
    digits = re.sub(r"[^\d]", "", str(raw_price))
    return int(digits) if digits else None


def currency_mismatch(raw_price: object, expected: str) -> bool:
    s = str(raw_price or "").strip()
    if not s or not re.search(r"[^\d,.\s]", s):
        return False
    upper = s.upper()
    return not any(tok in upper for tok in CURRENCY_TOKENS.get(expected, ()))


def load_json(path: Path, default: object) -> object:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def extract_airline(flight_obj: object) -> str:
    airlines = getattr(flight_obj, "airlines", None)
    if isinstance(airlines, (list, tuple)) and airlines:
        return " / ".join(str(a) for a in airlines)
    if isinstance(airlines, str) and airlines:
        return airlines
    return str(getattr(flight_obj, "name", None) or getattr(flight_obj, "airline", "未知航空"))


def extract_stops(flight_obj: object) -> int:
    stops = getattr(flight_obj, "stops", None)
    if isinstance(stops, int):
        return stops
    legs = getattr(flight_obj, "flights", None)
    if isinstance(legs, (list, tuple)) and legs:
        return max(0, len(legs) - 1)
    return 0


def _time_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%H:%M")
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            return f"{int(value[-2]):02d}:{int(value[-1]):02d}"
        except Exception:
            return ""
    m = re.search(r"(\d{1,2}):(\d{2})", str(value))
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else ""


def extract_time_range(flight_obj: object) -> str:
    legs = getattr(flight_obj, "flights", None)
    dep = arr = ""
    if isinstance(legs, (list, tuple)) and legs:
        dep = _time_text(getattr(legs[0], "departure", None))
        arr = _time_text(getattr(legs[-1], "arrival", None))
    if not dep:
        dep = _time_text(getattr(flight_obj, "departure", None))
    if not arr:
        arr = _time_text(getattr(flight_obj, "arrival", None))
    return f"{dep} → {arr}" if dep and arr else ""


def get_flight_list(result: object) -> list:
    if isinstance(result, (list, tuple)):
        return list(result)
    return list(getattr(result, "flights", None) or [])


def sample_raw_flights(raw_flights: list, limit: int = 5) -> list[dict]:
    samples = []
    for f in raw_flights[:limit]:
        samples.append({
            "name": extract_airline(f),
            "priceRaw": str(getattr(f, "price", "")),
            "stops": extract_stops(f),
            "departure": str(getattr(f, "departure", "")),
            "arrival": str(getattr(f, "arrival", "")),
            "timeParsed": extract_time_range(f),
        })
    return samples


def extract_top_flights(raw_flights: list, limit: int = 3) -> list[dict]:
    rows = []
    seen = set()
    for f in raw_flights:
        raw_p = getattr(f, "price", None)
        price = parse_price(raw_p)
        if not price:
            continue
        airline = extract_airline(f)
        time_range = extract_time_range(f)
        key = (airline, time_range, price)
        if key in seen:
            continue
        seen.add(key)
        stops = extract_stops(f)
        rows.append({
            "airline": airline,
            "price": price,
            "priceRaw": str(raw_p),
            "direct": stops == 0,
            "stops": stops,
            "time": time_range,
        })
    rows.sort(key=lambda r: r["price"])
    return rows[:limit]


def extract_google_url(query_or_filter: object, route: dict, currency: str, language: str) -> str:
    url = ""
    try:
        attr = getattr(query_or_filter, "url", None)
        if isinstance(attr, str) and attr.startswith("http"):
            url = attr
        elif callable(getattr(query_or_filter, "to_url", None)):
            url = str(query_or_filter.to_url())
        elif callable(getattr(query_or_filter, "as_b64", None)):
            b64 = query_or_filter.as_b64()
            if isinstance(b64, bytes):
                b64 = b64.decode()
            url = f"https://www.google.com/travel/flights?tfs={b64}"
    except Exception:
        url = ""

    if not url:
        text = (
            f"Flights from {route['origin']} to {route['destCode']} "
            f"on {route['departDate']} through {route['returnDate']}"
        )
        url = f"https://www.google.com/travel/flights?q={quote(text)}"

    sep = "&" if "?" in url else "?"
    if "curr=" not in url:
        url += f"{sep}curr={currency}"
        sep = "&"
    if "hl=" not in url:
        url += f"{sep}hl={language}"
    return url


def build_v3_query_safe(route: dict, currency: str, language: str, checked_bags: int):
    legs = [
        ff.FlightQuery(date=route["departDate"], from_airport=route["origin"], to_airport=route["destCode"]),
        ff.FlightQuery(date=route["returnDate"], from_airport=route["destCode"], to_airport=route["origin"]),
    ]
    base = dict(flights=legs, seat="economy", trip="round-trip", passengers=ff.Passengers(adults=1))
    attempts = [
        (dict(currency=currency, language=language, checked_bags=checked_bags), True),
        (dict(currency=currency, language=language), False),
        (dict(currency=currency), False),
        ({}, False),
    ]
    last_err: Exception | None = None
    for extra, bag_ok in attempts:
        try:
            return ff.create_query(**base, **extra), bag_ok
        except TypeError as exc:
            last_err = exc
    raise last_err or RuntimeError("create_query failed")


def run_search(route: dict, currency: str, language: str, checked_bags: int):
    """回傳 (raw_flights, url, bag_ok, api_mode)"""
    if HAS_V3:
        query, bag_ok = build_v3_query_safe(route, currency, language, checked_bags)
        result = ff.get_flights(query)
        url = extract_google_url(query, route, currency, language)
        return get_flight_list(result), url, bag_ok, "v3"

    if HAS_V2_FILTER:
        legs = [
            ff.FlightData(date=route["departDate"], from_airport=route["origin"], to_airport=route["destCode"]),
            ff.FlightData(date=route["returnDate"], from_airport=route["destCode"], to_airport=route["origin"]),
        ]
        filt = ff.create_filter(
            flight_data=legs,
            trip="round-trip",
            seat="economy",
            passengers=ff.Passengers(adults=1),
        )
        try:
            result = ff.get_flights_from_filter(filt, currency=currency, mode="fallback")
        except TypeError:
            try:
                result = ff.get_flights_from_filter(filt, currency=currency)
            except TypeError:
                result = ff.get_flights_from_filter(filt)
        url = extract_google_url(filt, route, currency, language)
        return get_flight_list(result), url, False, "v2-filter"

    if HAS_V2:
        legs = [
            ff.FlightData(date=route["departDate"], from_airport=route["origin"], to_airport=route["destCode"]),
            ff.FlightData(date=route["returnDate"], from_airport=route["destCode"], to_airport=route["origin"]),
        ]
        try:
            result = ff.get_flights(
                flight_data=legs,
                trip="round-trip",
                seat="economy",
                passengers=ff.Passengers(adults=1),
                fetch_mode="fallback",
            )
        except TypeError:
            result = ff.get_flights(
                flight_data=legs,
                trip="round-trip",
                seat="economy",
                passengers=ff.Passengers(adults=1),
            )
        url = extract_google_url(None, route, currency, language)
        return get_flight_list(result), url, False, "v2"

    raise RuntimeError(f"Unsupported fast_flights API (version={FF_VERSION})")


def fetch_once(route: dict, currency: str, language: str, checked_bags: int):
    raw_flights, url, bag_ok, api_mode = run_search(route, currency, language, checked_bags)
    top = extract_top_flights(raw_flights)
    return top, url, bag_ok, raw_flights, api_mode


def days_ahead_of(route: dict) -> int:
    return (date.fromisoformat(route["departDate"]) - datetime.now(timezone.utc).date()).days


def unavailable_record(route: dict, currency: str, language: str, status: str = "unavailable", note: str | None = None) -> dict:
    ahead = days_ahead_of(route)
    far = ahead > FAR_FUTURE_DAYS
    fallback = extract_google_url(None, route, currency, language)
    default_note = (
        "距離出發逾 330 日，多數航空公司尚未開放訂位"
        if far else "本輪暫無即時報價，請直接前往 Google Flights 確認"
    )
    return {
        **route,
        "status": status,
        "saleStatus": "unreleased" if far else "open",
        "price": None,
        "priceWithBag": None,
        "avg30d": None,
        "topFlightsNoBag": [],
        "topFlightsWithBag": [],
        "googleUrlNoBag": fallback,
        "googleUrlWithBag": fallback,
        "statusNote": note or default_note,
        "cachedAt": datetime.now(timezone.utc).isoformat(),
    }


def strip_raw_price_field(top_rows: list[dict]) -> list[dict]:
    return [{k: v for k, v in r.items() if k != "priceRaw"} for r in top_rows]


def fetch_route(route: dict, debug_entry: dict) -> tuple[dict | None, str]:
    currency = ORIGIN_CURRENCY.get(route["origin"], "HKD")
    language = ORIGIN_LANG.get(route["origin"], "en")

    top_no, url_no, first_bag_ok, raw_no, api_mode = fetch_once(route, currency, language, 0)
    debug_entry["apiMode"] = api_mode
    debug_entry["noBag"] = {
        "count": len(raw_no),
        "url": url_no,
        "sample": sample_raw_flights(raw_no),
    }

    if not top_no:
        return None, api_mode

    best = top_no[0]
    raw_str = best.get("priceRaw", "")
    if currency_mismatch(raw_str, currency):
        debug_entry["currencyMismatch"] = True
        rec = unavailable_record(
            route,
            currency,
            language,
            status="unavailable",
            note=f"幣別不符（抓到 {raw_str}，預期 {currency}），已暫停顯示避免誤導",
        )
        return rec, api_mode

    price = best["price"]
    airline = best["airline"]
    is_lcc = any(kw in airline.upper() for kw in LCC_KEYWORDS)

    top_bag: list[dict] = []
    url_bag = url_no
    bag_live = False

    if first_bag_ok:
        time.sleep(SLEEP_SECONDS)
        try:
            top_bag, url_bag, bag_supported, raw_bag, _ = fetch_once(route, currency, language, 1)
            debug_entry["withBag"] = {
                "count": len(raw_bag),
                "url": url_bag,
                "sample": sample_raw_flights(raw_bag),
            }
            if top_bag and bag_supported and not currency_mismatch(top_bag[0].get("priceRaw", ""), currency):
                bag_live = True
        except Exception as exc:
            debug_entry["withBagError"] = repr(exc)[:300]

    est_fee = 0 if not is_lcc else DEFAULT_BAG_FEE.get(route["origin"], 620)
    if bag_live:
        price_with_bag = top_bag[0]["price"]
        source = "live"
    else:
        price_with_bag = price + est_fee
        source = "estimated"
        top_bag = []

    fee = max(0, price_with_bag - price)
    return {
        **route,
        "status": "ok",
        "saleStatus": "unreleased" if days_ahead_of(route) > FAR_FUTURE_DAYS else "open",
        "airline": airline,
        "direct": best["direct"],
        "price": price,
        "priceWithBag": price_with_bag,
        "baggagePriceSource": source,
        "baggageIncluded": (bag_live and fee == 0) or (not bag_live and not is_lcc),
        "baggageFee": fee,
        "topFlightsNoBag": strip_raw_price_field(top_no),
        "topFlightsWithBag": strip_raw_price_field(top_bag),
        "googleUrlNoBag": url_no,
        "googleUrlWithBag": url_bag,
        "cachedAt": datetime.now(timezone.utc).isoformat(),
    }, api_mode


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

    debug_routes: dict[str, dict] = {}
    detected_mode = "unknown"
    deals = []

    print(f"[INIT] fast-flights={FF_VERSION} HAS_V3={HAS_V3} HAS_V2_FILTER={HAS_V2_FILTER} HAS_V2={HAS_V2} only={sorted(only_ids) or 'ALL'}")

    for route in WATCH_ROUTES:
        rid = route["id"]
        currency = ORIGIN_CURRENCY.get(route["origin"], "HKD")
        language = ORIGIN_LANG.get(route["origin"], "en")

        if only_ids and rid not in only_ids:
            if rid in prev_by_id:
                deals.append(prev_by_id[rid])
            continue

        dbg: dict = {"noBag": None, "withBag": None, "error": None, "currencyMismatch": False}
        debug_routes[rid] = dbg
        item = None
        try:
            item, detected_mode = fetch_route(route, dbg)
        except Exception as exc:
            dbg["error"] = repr(exc)[:300]

        n_found = (dbg.get("noBag") or {}).get("count", 0)
        sample0 = ((dbg.get("noBag") or {}).get("sample") or [{}])[0]
        raw_cheapest = sample0.get("priceRaw", "-")

        if item and item.get("price") is not None:
            hist_list = history.setdefault(rid, [])
            hist_list.append(item["price"])
            history[rid] = hist_list[-120:]
            avg_price = int(round(sum(history[rid]) / len(history[rid])))
            item["avg30d"] = max(avg_price, item["price"])
            deals.append(item)
            print(f"[{rid}] mode={detected_mode} n={n_found} cheapest={raw_cheapest}->{item['price']} bag={item['baggagePriceSource']}->{item['priceWithBag']} err=-")
        elif item is not None:
            deals.append(item)
            print(f"[{rid}] mode={detected_mode} n={n_found} cheapest={raw_cheapest} status={item.get('status')} note={item.get('statusNote')}")
        else:
            prev = prev_by_id.get(rid)
            if prev and prev.get("price") is not None:
                deals.append(prev)
                print(f"[{rid}] mode={detected_mode} n={n_found} FALLBACK=prev({prev.get('price')}) err={dbg.get('error')}")
            else:
                deals.append(unavailable_record(route, currency, language))
                print(f"[{rid}] mode={detected_mode} n={n_found} UNAVAILABLE err={dbg.get('error')}")

        time.sleep(SLEEP_SECONDS)

    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    debug_payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "fastFlightsVersion": FF_VERSION,
        "apiMode": detected_mode,
        "routes": debug_routes,
    }
    DEBUG_PATH.write_text(json.dumps(debug_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "ttlSeconds": 300,
        "source": f"fast-flights {FF_VERSION} ({detected_mode})",
        "deals": deals,
    }
    json_text = json.dumps(payload, ensure_ascii=False, indent=2)
    OUTPUT_JSON_PATH.write_text(json_text, encoding="utf-8")
    OUTPUT_JS_PATH.write_text(f"window.__FAREPULSE_LIVE__ = {json_text};\n", encoding="utf-8")
    ok = sum(1 for d in deals if d.get("price") is not None)
    print(f"[OK] {ok}/{len(deals)} 條航線有即時報價，已寫入 {OUTPUT_JSON_PATH.name}、{OUTPUT_JS_PATH.name} 與 {DEBUG_PATH.name}")


if __name__ == "__main__":
    main()
