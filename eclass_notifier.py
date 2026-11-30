"""
eClass notifier
Διαβάζει τις ανακοινώσεις των μαθημάτων σου στο openeclass.uom.gr (μέσω RSS)
και σου στέλνει στο Telegram όσες είναι καινούργιες.

Τα RSS links των μαθημάτων μπαίνουν στη μεταβλητή ECLASS_FEEDS,
ένα σε κάθε γραμμή. Μπορείς να βάλεις και όνομα μπροστά με "|":
    Βάσεις Δεδομένων | https://openeclass.uom.gr/modules/announcements/rss.php?c=...
"""

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from html import escape, unescape
from pathlib import Path

import requests

from notifier import HEADERS, get_with_retries, send_telegram

SEEN_FILE = Path(__file__).with_name("seen_eclass.json")
FEEDS_TEXT = os.environ.get("ECLASS_FEEDS", "")


# ---------- 1. Ποια μαθήματα ----------

def load_feeds() -> list[tuple[str, str]]:
    """Επιστρέφει λίστα (όνομα, url). Αν δεν δώσεις όνομα, το παίρνει από το RSS."""
    feeds = []
    for line in FEEDS_TEXT.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line and not line.startswith("http"):
            name, url = (p.strip() for p in line.split("|", 1))
        else:
            name, url = "", line
        feeds.append((name, url))
    return feeds


# ---------- 2. Διάβασμα RSS ----------

def strip_html(text: str, limit: int = 300) -> str:
    """Κάνει το HTML της ανακοίνωσης απλό κείμενο και το κόβει αν είναι μεγάλο."""
    text = unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = " ".join(text.split())
    text = re.sub(r"\s+([.,;:!?·])", r"\1", text)
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def parse_feed(xml_text: str) -> tuple[str, list[dict]]:
    root = ET.fromstring(xml_text)
    channel = root.find("channel")
    course = (channel.findtext("title") or "").strip()
    # Ο τίτλος είναι συνήθως "Ανακοινώσεις <Μάθημα>"· κρατάμε μόνο το μάθημα.
    course = re.sub(r"^Ανακοινώσεις\s*[-:]?\s*", "", course)

    items = []
    for it in channel.findall("item"):
        link = (it.findtext("link") or "").strip()
        guid = (it.findtext("guid") or link).strip()
        items.append({
            "id": guid,
            "title": (it.findtext("title") or "").strip(),
            "url": link,
            "date": (it.findtext("pubDate") or "").strip(),
            "text": strip_html(it.findtext("description") or ""),
        })
    return course, items


# ---------- 3. Τι έχουμε ήδη δει ----------

def load_seen() -> dict:
    if SEEN_FILE.exists():
        return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    return {}


def save_seen(seen: dict) -> None:
    SEEN_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")


def format_message(course: str, item: dict) -> str:
    msg = f"📚 <b>{escape(course)}</b>\n\n<b>{escape(item['title'])}</b>\n"
    if item["text"]:
        msg += f"\n{escape(item['text'])}\n"
    msg += f"\n🔗 {escape(item['url'])}"
    return msg


# ---------- main ----------

def main() -> int:
    feeds = load_feeds()
    if not feeds:
        print("Δεν έχεις βάλει μαθήματα στο ECLASS_FEEDS.")
        return 1

    seen = load_seen()
    session = requests.Session()
    problems = 0

    for name, url in feeds:
        # Το κλειδί για κάθε μάθημα: ο κωδικός c=... από το link.
        key = (re.search(r"[?&]c=([^&]+)", url) or [None, url])[1]

        try:
            course, items = parse_feed(get_with_retries(session, url))
        except requests.RequestException as e:
            print(f"[{key}] Το eclass δεν απαντάει, θα ξαναδοκιμάσω αργότερα: {e}")
            continue
        except ET.ParseError:
            print(f"[{key}] Δεν πήρα έγκυρο RSS. Μήπως το link είναι λάθος ή έληξε;")
            problems += 1
            continue

        course = name or course or key
        known = set(seen.get(key, []))

        if key not in seen:
            # Πρώτη φορά για αυτό το μάθημα: σημειώνουμε τα παλιά, δεν τα στέλνουμε.
            seen[key] = [i["id"] for i in items]
            print(f"[{course}] Νέο μάθημα: σημείωσα {len(items)} παλιές ανακοινώσεις.")
            send_telegram(f"✅ Παρακολουθώ πλέον το μάθημα: <b>{escape(course)}</b>")
            continue

        new_items = [i for i in items if i["id"] not in known]
        for item in reversed(new_items):
            if send_telegram(format_message(course, item)):
                known.add(item["id"])
                print(f"[{course}] Στάλθηκε: {item['title'][:70]}")
            else:
                problems += 1
                break
        if not new_items:
            print(f"[{course}] Τίποτα καινούργιο.")
        seen[key] = sorted(known)

    save_seen(seen)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
