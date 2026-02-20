import csv
import os
import random
from datetime import datetime, timedelta
from io import StringIO
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import requests

TIMEZONE = os.environ.get("BOT_TIMEZONE", "Asia/Seoul")
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "5"))
REQUEST_TIMEOUT = 20


def now_local():
    return datetime.now(ZoneInfo(TIMEZONE))


def get_required_env(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


def resolve_sheet_csv_url(url):
    if "docs.google.com/spreadsheets/d/" not in url:
        return url

    if "export?format=csv" in url:
        return url

    parsed = urlparse(url)
    parts = parsed.path.split("/")
    try:
        sheet_id = parts[parts.index("d") + 1]
    except (ValueError, IndexError):
        return url

    query = parse_qs(parsed.query)
    fragment = parse_qs(parsed.fragment)
    gid = (query.get("gid") or fragment.get("gid") or [None])[0]
    if gid:
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"

    sheet_name = (query.get("sheet") or [None])[0]
    if sheet_name:
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&sheet={sheet_name}"

    return url


def fetch_csv_rows(url):
    response = requests.get(url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    content = response.text.lstrip("\ufeff")
    reader = csv.reader(StringIO(content))
    return list(reader)


def read_first_column(url):
    rows = fetch_csv_rows(url)
    values = []
    for row in rows:
        if not row:
            continue
        value = row[0].strip()
        if not value:
            continue
        if value.lower() in {"식당명", "restaurant", "name"}:
            continue
        if value.startswith("#"):
            continue
        values.append(value)
    return values


def read_history(url):
    rows = fetch_csv_rows(url)
    records = []
    for row in rows:
        if len(row) < 2:
            continue
        date_text = row[0].strip()
        restaurant = row[1].strip()
        if not date_text or not restaurant:
            continue
        if date_text.lower() in {"date", "날짜"}:
            continue
        records.append((date_text, restaurant))
    return records


def load_data():
    restaurants_url = resolve_sheet_csv_url(get_required_env("RESTAURANTS_CSV_URL"))
    blacklist_url = resolve_sheet_csv_url(get_required_env("BLACKLIST_CSV_URL"))
    history_url = resolve_sheet_csv_url(get_required_env("HISTORY_CSV_URL"))

    all_restaurants = read_first_column(restaurants_url)
    if not all_restaurants:
        raise RuntimeError("No restaurants found in Restaurants sheet")

    blacklist = set(read_first_column(blacklist_url))
    history_records = read_history(history_url)
    return all_restaurants, history_records, blacklist


def filter_restaurants(all_list, history_records, blacklist, lookback_days=5):
    candidates = [name for name in all_list if name not in blacklist]
    cutoff = (now_local() - timedelta(days=lookback_days)).date()

    recent_picked = set()
    for date_text, restaurant in history_records:
        try:
            record_date = datetime.strptime(date_text, "%Y-%m-%d").date()
        except ValueError:
            continue

        if record_date >= cutoff:
            recent_picked.add(restaurant)

    return [name for name in candidates if name not in recent_picked]


def send_to_dooray(picked_list):
    webhook_url = get_required_env("DOORAY_WEBHOOK_URL")

    actions = [
        {
            "name": "vote",
            "type": "button",
            "text": restaurant,
            "value": restaurant,
        }
        for restaurant in picked_list
    ]

    payload = {
        "botName": "아이파크몰 점심 추천",
        "botIconImage": "https://static.dooray.com/static_images/dooray-bot.png",
        "text": "🍱 오늘 점심 뭐 먹을까요? (최근 5일 내 추천 제외)",
        "attachments": [
            {
                "title": "오늘의 후보 3곳",
                "text": "원하는 식당 버튼을 눌러 투표해 주세요.",
                "actions": actions,
                "color": "#4286f4",
            }
        ],
    }

    response = requests.post(webhook_url, json=payload, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.status_code


def append_history(picked_list):
    append_url = get_required_env("HISTORY_APPEND_URL")
    today = now_local().strftime("%Y-%m-%d")

    payload = {
        "date": today,
        "restaurants": picked_list,
    }
    response = requests.post(append_url, json=payload, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()


def main():
    all_restaurants, history_records, blacklist = load_data()
    final_candidates = filter_restaurants(
        all_restaurants,
        history_records,
        blacklist,
        lookback_days=LOOKBACK_DAYS,
    )

    if len(final_candidates) < 3:
        raise RuntimeError(f"Not enough eligible restaurants. candidates={len(final_candidates)}")

    picked_list = random.sample(final_candidates, 3)

    status_code = send_to_dooray(picked_list)
    append_history(picked_list)

    print(f"Dooray sent: {status_code}")
    print(f"Selected restaurants: {', '.join(picked_list)}")


if __name__ == "__main__":
    main()
