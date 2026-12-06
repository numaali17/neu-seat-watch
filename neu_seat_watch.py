#!/usr/bin/env python3
"""
neu_seat_watch.py - watch Northeastern (NEU) course sections on the public
Banner class search and ping your phone through ntfy when a seat opens up
(enrollment drops below max).

No pip installs needed: standard-library Python 3 only.

Use /usr/bin/python3 (Apple's). The python.org 3.10 install on this Mac has no
CA bundle and fails every HTTPS call with CERTIFICATE_VERIFY_FAILED; fixable by
running "/Applications/Python 3.10/Install Certificates.command" if you'd rather
use that one.

Usage:
  /usr/bin/python3 neu_seat_watch.py --terms         # list term codes (pick one for TERM)
  /usr/bin/python3 neu_seat_watch.py --test-notify   # send a test push to your phone
  /usr/bin/python3 neu_seat_watch.py --once          # check once and exit
  /usr/bin/python3 neu_seat_watch.py                 # loop forever (Ctrl-C to stop)
  /usr/bin/python3 neu_seat_watch.py --install       # run automatically in the background (launchd)
  /usr/bin/python3 neu_seat_watch.py --uninstall     # stop the background job
"""

import argparse
import html
import json
import os
import random
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import http.cookiejar
from datetime import datetime
from xml.sax.saxutils import escape as xml_escape

# ============================ CONFIG ============================
# Each of these can be overridden by an environment variable, which is how the
# GitHub Actions job keeps the ntfy topic out of public source.
#
# Term code. NEU format: YYYY + 10 (Fall of YYYY-1), 30 (Spring), 40/50/60 (Summer).
# e.g. 202730 = Spring 2027. Run with --terms to see the real list.
TERM = os.environ.get("NEU_TERM") or "202730"

# Pick a long, hard-to-guess topic; anyone who knows it can read your alerts.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC") or "neu-seats-numaali"
NTFY_SERVER = os.environ.get("NTFY_SERVER") or "https://ntfy.sh"

# Up to whatever you like. Leave out "crn" to watch every section of the course,
# or add "crn" to watch one specific section.
COURSES = [
    {"subject": "FINA", "number": "4412"},
    {"subject": "FINA", "number": "4220"},
    {"subject": "STRT", "number": "4501", "crn": "30303"},  # Strategy in Action, section 05 (online)
]

INTERVAL_SECONDS = 180         # how often to check (please don't go below ~60)
NOTIFY_WHEN_FULL_AGAIN = True  # low-priority ping if an open seat gets taken
NOTIFY_WAITLIST = False        # also ping when a waitlist spot opens on a full section
# ================================================================

BASE = "https://nubanner.neu.edu/StudentRegistrationSsb/ssb"
REGISTER_URL = BASE + "/registration"
STATE_FILE = os.environ.get("NEU_STATE_FILE") or os.path.expanduser(
    "~/.neu_seat_watch_state.json")
LOG_FILE = os.path.expanduser("~/Library/Logs/neu-seat-watch.log")
PLIST_LABEL = "edu.neu.seatwatch"
PLIST_PATH = os.path.expanduser(f"~/Library/LaunchAgents/{PLIST_LABEL}.plist")
# launchd agents get no access to ~/Desktop, ~/Documents or ~/Downloads, so
# --install runs a copy of this script from here instead.
INSTALL_DIR = os.path.expanduser("~/Library/Application Support/neu-seat-watch")
INSTALLED_SCRIPT = os.path.join(INSTALL_DIR, "neu_seat_watch.py")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) neu-seat-watch/1.0"


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# ---------------------------- Banner ----------------------------
class Banner:
    """Minimal client for NEU's public Banner 9 class search."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.session_id = "nsw" + str(random.randint(10**9, 10**10 - 1))

    def _req(self, method, path, params=None, data=None):
        url = BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, method=method, headers={
            "User-Agent": UA,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        })
        if body is not None:
            req.add_header("Content-Type",
                           "application/x-www-form-urlencoded; charset=UTF-8")
        with self.opener.open(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")

    def terms(self):
        return json.loads(self._req("GET", "/classSearch/getTerms",
                                    {"searchTerm": "", "offset": 1, "max": 30}))

    def start(self, term):
        # Grab session cookies, then pick the term for this session.
        self._req("GET", "/term/termSelection", {"mode": "search"})
        self._req("POST", "/term/search", {"mode": "search"}, {
            "term": term,
            "studyPath": "",
            "studyPathText": "",
            "startDatepicker": "",
            "endDatepicker": "",
            "uniqueSessionId": self.session_id,
        })

    def search(self, term, subject, number):
        # Banner remembers the previous search; clear it first.
        self._req("POST", "/classSearch/resetDataForm", data={})
        txt = self._req("GET", "/searchResults/searchResults", {
            "txt_subject": subject,
            "txt_courseNumber": number,
            "txt_term": term,
            "startDatepicker": "",
            "endDatepicker": "",
            "uniqueSessionId": self.session_id,
            "pageOffset": 0,
            "pageMaxSize": 100,
            "sortColumn": "subjectDescription",
            "sortDirection": "asc",
        })
        j = json.loads(txt)
        if not j.get("success", True):
            raise RuntimeError(f"Banner search failed for {subject} {number}: {txt[:200]}")
        return j.get("data") or []


# ----------------------------- ntfy -----------------------------
def _latin1(s):
    # HTTP headers must be latin-1; drop anything else.
    return s.encode("latin-1", "ignore").decode("latin-1")


def notify(title, message, priority="high", tags="bell", click=None):
    req = urllib.request.Request(
        f"{NTFY_SERVER.rstrip('/')}/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        method="POST",
        headers={"Title": _latin1(title), "Priority": priority, "Tags": tags},
    )
    if click:
        req.add_header("Click", click)
    try:
        with urllib.request.urlopen(req, timeout=15):
            pass
        log(f"  -> notified: {title}")
    except Exception as e:
        log(f"  !! ntfy failed: {e}")


# ---------------------------- state -----------------------------
def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {"sections": {}, "failures": 0}


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_FILE)


# ---------------------------- checks ----------------------------
def as_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def evaluate(s, state):
    crn = str(s.get("courseReferenceNumber"))
    title = html.unescape(s.get("courseTitle") or "")
    short = f"{s.get('subject')} {s.get('courseNumber')}-{s.get('sequenceNumber', '')}"
    label = f"{short} {title} (CRN {crn})"

    seats = as_int(s.get("seatsAvailable"))
    enrolled = as_int(s.get("enrollment"))
    cap = as_int(s.get("maximumEnrollment"))
    wl_avail = as_int(s.get("waitAvailable"))
    wl_count = as_int(s.get("waitCount"))
    wl_cap = as_int(s.get("waitCapacity"))

    is_open = seats > 0 and enrolled < cap
    wl_open = (not is_open) and wl_avail > 0

    log(f"{label}: {enrolled}/{cap} enrolled, {seats} open, "
        f"waitlist {wl_count}/{wl_cap}")

    prev = state["sections"].get(crn, {})

    if is_open and not prev.get("open"):
        notify(f"Seat open: {short}",
               f"{label}\n{seats} seat(s) open ({enrolled}/{cap}). Register now!",
               priority="urgent", tags="rotating_light", click=REGISTER_URL)
    elif NOTIFY_WHEN_FULL_AGAIN and not is_open and prev.get("open"):
        notify(f"Full again: {short}", f"{label}\nNow {enrolled}/{cap}.",
               priority="low", tags="no_entry")

    if NOTIFY_WAITLIST and wl_open and not prev.get("wl_open"):
        notify(f"Waitlist spot: {short}",
               f"{label}\nSection full, but {wl_avail} waitlist spot(s) open.",
               priority="default", tags="hourglass", click=REGISTER_URL)

    state["sections"][crn] = {
        "label": label, "open": is_open, "wl_open": wl_open,
        "seats": seats, "enrolled": enrolled, "cap": cap,
        "checked": datetime.now().isoformat(timespec="seconds"),
    }


def check_once(state):
    b = Banner()  # fresh session every check avoids stale cookies
    b.start(TERM)
    for c in COURSES:
        subj, num = c["subject"].upper(), str(c["number"])
        sections = b.search(TERM, subj, num)
        if c.get("crn"):
            sections = [s for s in sections
                        if str(s.get("courseReferenceNumber")) == str(c["crn"])]
        if not sections:
            log(f"WARNING: nothing found for {subj} {num}"
                + (f" CRN {c['crn']}" if c.get("crn") else "")
                + f" in term {TERM}")
        for s in sections:
            evaluate(s, state)
        time.sleep(1.5)  # be polite between searches


def run_check(state):
    try:
        check_once(state)
        state["failures"] = 0
    except Exception as e:
        state["failures"] = state.get("failures", 0) + 1
        log(f"ERROR ({state['failures']} in a row): {e}")
        if state["failures"] == 5:
            notify("NEU seat watcher is having trouble",
                   f"5 failed checks in a row. Last error: {e}",
                   priority="default", tags="warning")
    save_state(state)


# --------------------------- launchd ----------------------------
def install():
    script = os.path.abspath(__file__)
    os.makedirs(os.path.dirname(PLIST_PATH), exist_ok=True)
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    os.makedirs(INSTALL_DIR, exist_ok=True)
    if script != INSTALLED_SCRIPT:
        shutil.copyfile(script, INSTALLED_SCRIPT)
        script = INSTALLED_SCRIPT
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{PLIST_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{xml_escape(sys.executable)}</string>
    <string>{xml_escape(script)}</string>
    <string>--once</string>
  </array>
  <key>StartInterval</key><integer>{INTERVAL_SECONDS}</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>{xml_escape(LOG_FILE)}</string>
  <key>StandardErrorPath</key><string>{xml_escape(LOG_FILE)}</string>
</dict>
</plist>
"""
    subprocess.run(["launchctl", "unload", PLIST_PATH], capture_output=True)
    with open(PLIST_PATH, "w") as f:
        f.write(plist)
    subprocess.run(["launchctl", "load", "-w", PLIST_PATH], check=True)
    print(f"Installed. Checking every {INTERVAL_SECONDS}s in the background.")
    print(f"Running copy: {script}")
    print("Edit the CONFIG block here, then re-run --install to apply it.")
    print(f"Log: tail -f {LOG_FILE}")


def uninstall():
    subprocess.run(["launchctl", "unload", "-w", PLIST_PATH], capture_output=True)
    if os.path.exists(PLIST_PATH):
        os.remove(PLIST_PATH)
    print("Uninstalled background job.")


# ----------------------------- main -----------------------------
def main():
    p = argparse.ArgumentParser(description="Watch NEU course seats, alert via ntfy.")
    p.add_argument("--once", action="store_true", help="check once and exit")
    p.add_argument("--terms", action="store_true", help="list available term codes")
    p.add_argument("--test-notify", action="store_true", help="send a test push")
    p.add_argument("--install", action="store_true", help="run in background via launchd")
    p.add_argument("--uninstall", action="store_true", help="remove background job")
    a = p.parse_args()

    if a.terms:
        for t in Banner().terms():
            print(f"{t.get('code')}  {t.get('description')}")
        return
    if a.test_notify:
        notify("NEU seat watcher test", "If you see this, ntfy is set up.",
               tags="white_check_mark")
        return
    if a.install:
        return install()
    if a.uninstall:
        return uninstall()

    state = load_state()
    if a.once:
        run_check(state)
        return

    log(f"Watching {len(COURSES)} course(s) in term {TERM} every {INTERVAL_SECONDS}s.")
    try:
        while True:
            run_check(state)
            time.sleep(INTERVAL_SECONDS + random.uniform(0, 20))
    except KeyboardInterrupt:
        log("Stopped.")


if __name__ == "__main__":
    main()
