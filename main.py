#!/usr/bin/env python3
"""
Email/phone scraper with Playwright rendering fallback.

Why: some sites (like https://www.adrianmaples.org/departments/fine-arts.php)
inject mailto links via JS, so requests/BeautifulSoup won't see them in page source.

Usage:
  1) pip install playwright bs4 lxml pandas coloredlogs requests
  2) playwright install
  3) Put domains/urls in web_urls.txt (one per line)
  4) Run: python main.py
"""

import logging
from threading import Thread
from queue import Queue
from urllib.parse import urljoin

import coloredlogs
import pandas as pd
import re
import requests
from bs4 import BeautifulSoup
import csv

# Playwright (sync API). If you prefer async later, you can switch.
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeoutError

requests.packages.urllib3.disable_warnings()

FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
logging.basicConfig(level=logging.INFO, format=FORMAT)
logger = logging.getLogger(__name__)
coloredlogs.install(logger=logger)

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

EMAIL_PATTERN = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+(?:\.[A-Za-z]{2,})+\b"
)

PHONE_PATTERN = re.compile(
    r"(?:(?:8|\+7)[\- ]?)?(?:\(?\d{3}\)?[\- ]?)?[\d\- ]{7,10}"
)


def remove_dup(x):
    # preserves order
    return list(dict.fromkeys(x))


def get_email(text: str) -> list[str]:
    try:
        return remove_dup([m.strip() for m in EMAIL_PATTERN.findall(text or "")])
    except Exception as e:
        logger.error(f"Email search error: {e}")
        return []


def get_phone(text: str) -> list[str]:
    try:
        return remove_dup([m.strip() for m in PHONE_PATTERN.findall(text or "")])
    except Exception as e:
        logger.error(f"Phone search error: {e}")
        return []


def extract_mailto_emails(html: str) -> list[str]:
    # catches mailto:someone@example.com?subject=...
    try:
        mailtos = re.findall(
            r"mailto:([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+(?:\.[A-Za-z]{2,})+)",
            html or "",
            flags=re.IGNORECASE,
        )
        return remove_dup([m.strip() for m in mailtos])
    except Exception:
        return []


def read_file() -> list[str]:
    urls = []

    with open("urls.csv", "r", encoding="utf-8") as f:
        reader = csv.reader(f)

        for row in reader:
            if not row:
                continue

            url = row[0].strip()

            if not url or url.lower() == "WEBSITE":
                continue

            if not url.startswith("http"):
                url = "https://" + url

            urls.append(url)

    return urls


def fetch_html_requests(url: str, timeout: int = 20) -> tuple[str, str, int]:
    """
    Returns (html, final_url, status_code).
    """
    r = requests.get(url, headers=DEFAULT_HEADERS, verify=False, timeout=timeout, allow_redirects=True)
    return r.text, r.url, r.status_code


def fetch_html_playwright(url: str, timeout_ms: int = 45000) -> str:
    """
    Render the page in a real browser context, then return the final DOM HTML.
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(user_agent=DEFAULT_HEADERS["User-Agent"])
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="networkidle", timeout=timeout_ms)
            # extra small wait can help for late DOM injections
            page.wait_for_timeout(500)
            html = page.content()
        finally:
            ctx.close()
            browser.close()
    return html


def parse_contacts_from_html(html: str) -> tuple[list[str], list[str], BeautifulSoup]:
    soup = BeautifulSoup(html, "lxml")
    text = soup.get_text(" ", strip=True)
    emails = remove_dup(get_email(text) + get_email(html) + extract_mailto_emails(html))
    phones = remove_dup(get_phone(text))
    return emails, phones, soup


def find_contact_link(soup: BeautifulSoup) -> str | None:
    """
    Find an <a> that looks like a contact page link.
    """
    a = soup.find("a", string=re.compile(r"\bcontact\b", re.IGNORECASE))
    if not a:
        # Sometimes the text isn't exactly "Contact" (e.g., "Contact Us")
        a = soup.find("a", href=re.compile(r"contact", re.IGNORECASE))
    if not a:
        return None
    return a.get("href")


def crawl_worker(q: Queue, result: list[dict], pw_sem: Queue):
    """
    pw_sem is a simple semaphore queue limiting concurrent Playwright browsers.
    """
    while not q.empty():
        idx, url = q.get()
        try:
            contacts_f = {"website": url, "Email": "", "Phone": ""}

            # 1) Try requests first (fast)
            html, final_url, status = fetch_html_requests(url)
            logger.info(f"Searched home URL: {final_url} (status {status})")

            if status != 200:
                result[idx] = {}
                logger.warning(f"{url} Status code: {status}")
                continue

            emails_home, phones_home, soup = parse_contacts_from_html(html)

            # 2) If we got nothing, try Playwright render for the home page
            if not emails_home:
                # Limit Playwright concurrency (it's heavy)
                pw_sem.get()
                try:
                    logger.info(f"Playwright fallback (home): {final_url}")
                    try:
                        html_pw = fetch_html_playwright(final_url)
                        emails_home, phones_home, soup = parse_contacts_from_html(html_pw)
                    except PWTimeoutError:
                        logger.warning(f"Playwright timeout (home): {final_url}")
                finally:
                    pw_sem.put(True)

            # 3) Optional: follow contact link
            emails_f = emails_home
            phones_f = phones_home

            contact_href = find_contact_link(soup)
            if contact_href:
                contact_url = urljoin(final_url, contact_href)

                # requests first
                html_c, final_c, status_c = fetch_html_requests(contact_url)
                logger.info(f"Searched contact URL: {final_c} (status {status_c})")

                if status_c == 200:
                    emails_c, phones_c, _ = parse_contacts_from_html(html_c)

                    # Playwright fallback for contact page too
                    if not emails_c:
                        pw_sem.get()
                        try:
                            logger.info(f"Playwright fallback (contact): {final_c}")
                            try:
                                html_c_pw = fetch_html_playwright(final_c)
                                emails_c, phones_c, _ = parse_contacts_from_html(html_c_pw)
                            except PWTimeoutError:
                                logger.warning(f"Playwright timeout (contact): {final_c}")
                        finally:
                            pw_sem.put(True)

                    emails_f = remove_dup(emails_f + emails_c)
                    phones_f = remove_dup(phones_f + phones_c)

            contacts_f["website"] = final_url
            contacts_f["Email"] = emails_f[0] if emails_f else ""
            contacts_f["Phone"] = phones_f[0] if phones_f else ""

            result[idx] = contacts_f

        except Exception as e:
            logger.error(f"Request error in threads: {e}")
            result[idx] = {}
        finally:
            q.task_done()
            logger.debug(f"Queue task no {idx} completed.")


def main():
    urls = read_file()
    if not urls:
        logger.error("web_urls.txt is empty.")
        return

    q = Queue(maxsize=0)
    results = [{} for _ in urls]

    for i, u in enumerate(urls):
        q.put((i, u))

    # Threading:
    # - Requests is cheap, but Playwright is heavy.
    # - We'll keep your multi-threading, but limit Playwright concurrency with a semaphore queue.
    num_threads = min(30, len(urls))  # keep sane
    max_playwright_concurrency = 3    # IMPORTANT: don't spawn 50 browsers at once

    pw_sem = Queue()
    for _ in range(max_playwright_concurrency):
        pw_sem.put(True)

    for i in range(num_threads):
        logger.debug(f"Starting thread: {i}")
        worker = Thread(target=crawl_worker, args=(q, results, pw_sem))
        worker.daemon = True
        worker.start()

    q.join()

    df = pd.DataFrame(results)
    excel_file = "websites_info.xlsx"
    df.to_excel(excel_file, index=False)
    logger.info(f"Wrote {excel_file} with {len(df)} rows.")


if __name__ == "__main__":
    main()