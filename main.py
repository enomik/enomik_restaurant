import csv
import os
import random
import time
from datetime import datetime, timedelta
from io import StringIO
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import requests
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

TIMEZONE = os.environ.get("BOT_TIMEZONE", "Asia/Seoul")
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "5"))
REQUEST_TIMEOUT = 20

IPARK_MAIN_URL = "https://www.hdc-iparkmall.com/main/webrender.do"
IPARK_STORE_URL = "https://www.hdc-iparkmall.com/shop/store/nmsearch.do?pageNo=1&chnlNm="
RESTAURANT_CATEGORIES = {
    "F201": "한식",
    "F202": "중식",
    "F203": "일식",
    "F204": "아시안",
    "F205": "양식",
    "F206": "뷔페",
    "F207": "패스트푸드",
    "F208": "분식",
    "F209": "샐러드",
    "F210": "와인",
}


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
    content = response.content.decode("utf-8-sig")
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


def crawl_restaurants():
    """아이파크몰 웹사이트에서 레스토랑 목록을 크롤링하여 반환합니다."""
    options = webdriver.ChromeOptions()
    options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")

    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()),
        options=options,
    )
    wait = WebDriverWait(driver, 15)
    names = []

    try:
        # 메인 페이지에서 용산점 선택
        driver.get(IPARK_MAIN_URL)
        time.sleep(2)
        yongsan_btn = wait.until(
            EC.element_to_be_clickable((By.XPATH, "//a[contains(@onclick, 'yongsan')]"))
        )
        yongsan_btn.click()
        time.sleep(3)

        # 매장검색 페이지로 이동
        driver.get(IPARK_STORE_URL)
        time.sleep(2)

        # 레스토랑 카테고리 클릭
        restaurant_tab = wait.until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "a.cate-restaurant"))
        )
        restaurant_tab.click()
        time.sleep(2)

        # 각 음식 카테고리별 수집
        for code, category in RESTAURANT_CATEGORIES.items():
            try:
                # 비표시 카테고리는 즉시 건너뜀 (timeout 방지)
                category_links = driver.find_elements(By.CSS_SELECTOR, f"a[name='{code}']")
                visible_links = [l for l in category_links if l.is_displayed()]
                if not visible_links:
                    continue

                visible_links[0].click()
                time.sleep(2)

                count = 0
                for elem in driver.find_elements(By.CSS_SELECTOR, "div.info p.name"):
                    try:
                        parent_li = elem.find_element(By.XPATH, "./ancestor::li")
                        if "display: none" in (parent_li.get_attribute("style") or ""):
                            continue
                        name = elem.text.strip()
                        if name and name not in names:
                            names.append(name)
                            count += 1
                    except Exception:
                        continue

                print(f"  [{category}] {count}개 수집")

            except Exception as e:
                print(f"  [{category}] 크롤링 실패: {e}")
                continue

    finally:
        driver.quit()

    if not names:
        raise RuntimeError("크롤링된 레스토랑 목록이 없습니다. 사이트 구조를 확인하세요.")

    print(f"크롤링 완료: 총 {len(names)}개 레스토랑")
    return names


def load_data():
    blacklist_url = resolve_sheet_csv_url(get_required_env("BLACKLIST_CSV_URL"))
    history_url = resolve_sheet_csv_url(get_required_env("HISTORY_CSV_URL"))

    print("아이파크몰 레스토랑 목록 크롤링 중...")
    all_restaurants = crawl_restaurants()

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


def send_to_dooray(picked_list, lookback_days=5):
    webhook_url = get_required_env("DOORAY_WEBHOOK_URL")
    vote_callback_url = os.environ.get("VOTE_CALLBACK_URL", "")

    def make_action(restaurant):
        action = {
            "name": "vote",
            "type": "button",
            "text": restaurant,
            "value": restaurant,
        }
        if vote_callback_url:
            action["callbackUrl"] = vote_callback_url
        return action

    actions = [make_action(r) for r in picked_list]

    payload = {
        "botName": "아이파크몰 점심 추천",
        "botIconImage": "https://static.dooray.com/static_images/dooray-bot.png",
        "text": f"🍱 오늘 점심 뭐 먹을까요? (최근 {lookback_days}일 내 추천 제외)",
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

    append_history(picked_list)
    status_code = send_to_dooray(picked_list, lookback_days=LOOKBACK_DAYS)

    print(f"Dooray sent: {status_code}")
    print(f"Selected restaurants: {', '.join(picked_list)}")


if __name__ == "__main__":
    main()
