#!/usr/bin/env python3
"""
Uzbekistan Railways ticket watcher (eticket.uzrailpass.uz)

Checks the chosen route for 25, 26 and 27 December every minute and
notifies you (sound + desktop popup + optional Telegram message) as soon
as free seats appear.

Setup:
    pip install requests
    1. Fill in FROM_STATION / TO_STATION below (see "How to get station codes").
    2. (Optional) fill in TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to get alerts on your phone.
    3. Test it once:   python train_watcher.py --test
    4. Start watching: python train_watcher.py

On Railway: deploy this folder (with requirements.txt and Procfile) and set
FROM_STATION, TO_STATION, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID in Variables.

How to get station codes:
    Open https://eticket.uzrailpass.uz in Chrome, press F12 -> "Network" tab,
    search for your route. Click the request named "list" and look at
    "Payload": depStationCode / arvStationCode are the codes you need
    (Tashkent is 2900000). If the request URL there differs from API_PATHS
    below, put that URL in API_PATHS.
"""

import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime

import requests

# ------------------------- SETTINGS -------------------------
# On Railway, set these in the service's "Variables" tab.
# Locally you can also just edit the defaults here.
FROM_STATION = os.getenv("FROM_STATION", "2900000")   # 2900000 = Tashkent
TO_STATION = os.getenv("TO_STATION", "2900700")       # <-- your destination code
DATES = [d.strip() for d in os.getenv("DATES", "2026-12-25,2026-12-26,2026-12-27").split(",") if d.strip()]
CHECK_EVERY_SECONDS = int(os.getenv("CHECK_EVERY_SECONDS", "60"))
MIN_SEATS = int(os.getenv("MIN_SEATS", "1"))

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

HOSTS = ["https://eticket.uzrailpass.uz", "https://eticket.railway.uz"]
API_PATHS = [p.strip() for p in os.getenv("API_PATHS", "/api/v3/handbook/trains/list").split(",")]
ON_SERVER = bool(os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("ON_SERVER"))
# ------------------------------------------------------------


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


class Client:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({
            "Accept": "application/json",
            "Accept-Language": "uz",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
        })
        self.base = None

    def _prepare(self, host):
        # The first GET gives us the XSRF-TOKEN cookie the API wants back as a header.
        self.s.get(host + "/uz/", timeout=20)
        token = self.s.cookies.get("XSRF-TOKEN")
        self.s.headers["Origin"] = host
        self.s.headers["Referer"] = host + "/uz/pages/trains-page"
        if token:
            self.s.headers["X-XSRF-TOKEN"] = token

    def search(self, date):
        body = {"directions": {"forward": {
            "date": date,
            "depStationCode": FROM_STATION,
            "arvStationCode": TO_STATION,
        }}}
        candidates = [self.base] if self.base else [(h, p) for h in HOSTS for p in API_PATHS]
        last_err = None
        for host, path in candidates:
            try:
                if "X-XSRF-TOKEN" not in self.s.headers or self.base is None:
                    self._prepare(host)
                r = self.s.post(host + path, data=json.dumps(body), timeout=20)
                if r.status_code in (401, 403, 419):      # token expired -> refresh once
                    self._prepare(host)
                    r = self.s.post(host + path, data=json.dumps(body), timeout=20)
                r.raise_for_status()
                self.base = (host, path)
                return r.json()
            except Exception as e:                          # try next host/path
                last_err = f"{host}{path}: {e}"
                self.base = None
        raise RuntimeError(last_err)


def find_seats(data):
    """Walk the response and return [(train, departure, car_type, free_seats)]."""
    found = []

    def walk(node, train=None):
        if isinstance(node, dict):
            if "number" in node and ("places" in node or "cars" in node):
                train = node
            if "freeSeats" in node:
                try:
                    free = int(node.get("freeSeats") or 0)
                except (TypeError, ValueError):
                    free = 0
                t = train or {}
                found.append((
                    str(t.get("number", "?")),
                    str(t.get("departureDate") or t.get("depTime") or t.get("departure") or ""),
                    str(node.get("typeShow") or node.get("type") or "?"),
                    free,
                ))
            for v in node.values():
                walk(v, train)
        elif isinstance(node, list):
            for v in node:
                walk(v, train)

    walk(data)
    return found


def notify(text):
    log("ALERT:\n" + text)
    # sound + desktop popup (skipped on a server)
    try:
        if ON_SERVER:
            raise RuntimeError("no desktop")
        system = platform.system()
        if system == "Windows":
            import winsound
            for _ in range(3):
                winsound.Beep(1000, 400)
            subprocess.Popen(["powershell", "-Command",
                              "[System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms');"
                              f"[System.Windows.Forms.MessageBox]::Show('{text[:300]}','Train tickets!')"])
        elif system == "Darwin":
            subprocess.run(["osascript", "-e",
                            f'display notification "{text[:200]}" with title "Train tickets!" sound name "Glass"'])
        else:
            subprocess.run(["notify-send", "Train tickets!", text[:300]])
            print("\a", end="", flush=True)
    except Exception:
        print("\a", end="", flush=True)
    send_telegram(text + "\n\nhttps://eticket.uzrailpass.uz/uz/pages/trains-page")


def send_telegram(text):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                          data={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=15)
        if not r.ok:
            log(f"Telegram error: {r.text[:200]}")
    except Exception as e:
        log(f"Telegram failed: {e}")


def main():
    test = "--test" in sys.argv
    client = Client()
    seen = {}   # (date, train, car_type) -> seats last reported

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log("WARNING: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set - you will not get phone alerts.")
    if test or ON_SERVER:
        send_telegram(f"✅ Train watcher started\n{FROM_STATION} → {TO_STATION}\nDates: {', '.join(DATES)}")
    failures = 0
    warned = False

    log(f"Watching {FROM_STATION} -> {TO_STATION} on {', '.join(DATES)}")
    while True:
        for date in DATES:
            try:
                data = client.search(date)
            except Exception as e:
                log(f"{date}: request failed ({e})")
                failures += 1
                if failures >= 10 and not warned:
                    send_telegram(f"⚠️ Train watcher can't reach the ticket site (10 failures in a row).\nLast error: {e}")
                    warned = True
                continue
            failures = 0
            warned = False

            rows = find_seats(data)
            if test:
                log(f"{date}: {len(rows)} car entries found")
                for tr, dep, car, free in rows:
                    print(f"     train {tr} {dep}  {car}: {free} free")
                if not rows:
                    print(json.dumps(data, ensure_ascii=False)[:1500])
                continue

            new = []
            for tr, dep, car, free in rows:
                key = (date, tr, car)
                if free >= MIN_SEATS and free > seen.get(key, 0):
                    new.append(f"{date}  train {tr} {dep}\n  {car}: {free} seats")
                seen[key] = free
            if new:
                notify("🚆 Tickets available!\n\n" + "\n".join(new))
            else:
                log(f"{date}: no seats yet")
            time.sleep(2)

        if test:
            break
        time.sleep(CHECK_EVERY_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Stopped.")
