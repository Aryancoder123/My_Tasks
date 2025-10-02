#!/usr/bin/env python3
import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
import argparse
import csv
import json
import time
import random
from typing import List, Dict, Optional

import requests
from bs4 import BeautifulSoup

# Optional selenium import (only when user passes --selenium)
try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
except Exception:
    webdriver = None  # selenium not available


HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
}


def safe_get(url: str, timeout: int = 15) -> Optional[str]:
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        r.raise_for_status()
        return r.text
    except Exception as e:
        print(f"[requests] Error fetching {url}: {e}")
        return None


def parse_with_bs4(html: str) -> List[Dict]:
    """
    Parse the OLX search result HTML and return a list of items.
    Each item dict contains: title, price, location, url, posted (if found), description snippet (if any).
    """
    soup = BeautifulSoup(html, "html.parser")
    items = []

    # Try common container selectors used by marketplaces. OLX often uses 'li' or anchor cards.
    # We'll search for anchors with item links and then find sibling details.
    # The selectors below are broad to be resilient.
    anchors = soup.select(
        "a[href*='/item/'], a[href*='/items/'], a[href*='/catalog/'], a[data-testid='listing-grid']"
    ) or soup.select("a")
    seen = set()
    for a in anchors:
        href = a.get("href")
        if not href:
            continue
        # Ignore external links that are not OLX item pages
        if "olx" not in href:
            continue
        # Normalize relative links
        if href.startswith("/"):
            href = "https://www.olx.in" + href
        if href in seen:
            continue
        seen.add(href)

        # Attempt to extract title & snippets
        title = a.get_text(strip=True) or None

        # Try to find price and location in parent nodes
        price = None
        location = None
        posted = None
        desc = None

        parent = a
        # climb up a few levels to find price / meta
        for i in range(4):
            if parent is None:
                break
            text = parent.get_text(" ", strip=True)
            # crude heuristics
            if not price:
                # price often contains ₹ or Rs or numbers followed by '₹' or 'INR'
                if "₹" in text or "Rs" in text or "INR" in text:
                    # attempt to pull something that looks like a price
                    # This is a simple heuristic:
                    import re

                    m = re.search(r"(₹\s*[0-9,]+|Rs\.?\s*[0-9,]+|[0-9,]+\s*INR)", text)
                    if m:
                        price = m.group(0)
            # location often contains city/state words, use small heuristic: presence of commas and words
            if not location:
                if " near " in text.lower() or "," in text:
                    # pick shorter line as location candidate
                    parts = [p.strip() for p in text.split("\n") if p.strip()]
                    if parts:
                        location = parts[-1]
            # posted date often contains 'ago' or 'Yesterday' or numbers + 'days'
            if not posted:
                if (
                    "ago" in text.lower()
                    or "yesterday" in text.lower()
                    or "day" in text.lower()
                ):
                    posted = text
            parent = parent.parent

        item = {
            "title": title,
            "price": price,
            "location": location,
            "url": href,
            "posted": posted,
            "snippet": desc,
        }
        # require at least title or price to accept
        if title or price:
            items.append(item)

    # De-duplicate by URL
    unique = []
    seen_urls = set()
    for it in items:
        if it["url"] not in seen_urls:
            unique.append(it)
            seen_urls.add(it["url"])
    return unique


def parse_with_selenium(url: str) -> list:
    options = Options()
    options.headless = True
    options.add_argument("--disable-blink-features=AutomationControlled")

    driver = webdriver.Chrome(
        options=options
    )  # no path needed, Selenium will handle it

    try:
        driver.get(url)
        time.sleep(5)

        # Scroll multiple times to load items
        for _ in range(5):
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            time.sleep(2)

        # Grab all <a> tags
        anchors = driver.find_elements(By.TAG_NAME, "a")
        items = []
        seen_urls = set()

        for a in anchors:
            href = a.get_attribute("href")
            if href and "/item/" in href and href not in seen_urls:
                seen_urls.add(href)
                title = a.text or None
                try:
                    price = a.find_element(By.TAG_NAME, "span").text
                except:
                    price = None

                items.append({"title": title, "price": price, "url": href})

        print(f"[debug] Found {len(items)} items")
        return items

    finally:
        driver.quit()


def save_csv(items: List[Dict], filename: str):
    if not items:
        print("[save_csv] No items to write.")
        return
    fieldnames = ["title", "price", "location", "url", "posted", "snippet"]
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for it in items:
            writer.writerow({k: it.get(k, "") for k in fieldnames})
    print(f"[save_csv] Wrote {len(items)} items to {filename}")


def save_json(items: List[Dict], filename: str):
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2, ensure_ascii=False)
    print(f"[save_json] Wrote {len(items)} items to {filename}")


def main():
    parser = argparse.ArgumentParser(description="Scrape OLX search results")
    parser.add_argument(
        "--url",
        required=True,
        help="OLX search URL (e.g. https://www.olx.in/items/q-car-cover)",
    )
    parser.add_argument(
        "--out",
        default="results",
        help="Output file prefix (results.csv, results.json)",
    )
    parser.add_argument(
        "--selenium",
        action="store_true",
        help="Force use of Selenium (if requests approach fails)",
    )
    parser.add_argument(
        "--delay", type=float, default=1.0, help="Delay between requests (seconds)"
    )
    args = parser.parse_args()

    url = args.url
    out_prefix = args.out

    # Basic polite check: only allow olx domains
    if "olx." not in url and "olx" not in url:
        print("[warning] URL does not look like OLX. Exiting.")
        return

    items = []
    html = None
    if not args.selenium:
        print("[info] Trying requests + BeautifulSoup approach...")
        html = safe_get(url)
        if html:
            items = parse_with_bs4(html)
            print(f"[info] Found {len(items)} items with BS4 parsing.")
        # if zero results, we might need selenium for JS loaded pages
        if not items:
            print(
                "[info] No/low results found. You can retry with --selenium for a JS-rendered page."
            )
    else:
        print("[info] Using Selenium to render the page...")
        items = parse_with_selenium(url)
        print(f"[info] Found {len(items)} items with Selenium.")

    # Save outputs
    csv_file = f"{out_prefix}.csv"
    json_file = f"{out_prefix}.json"
    save_csv(items, csv_file)
    save_json(items, json_file)

    # Optionally print sample
    if items:
        print("\nSample item (first):")
        for k, v in items[0].items():
            print(f"  {k}: {v}")

    # polite random delay (if you want to extend for multiple pages later)
    time.sleep(args.delay + random.random())


if __name__ == "__main__":
    main()
