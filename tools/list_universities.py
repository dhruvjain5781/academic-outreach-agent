"""
Scrapes QS World University Rankings from Wikipedia and returns paginated results.
Also manages uni_queue.json.
"""

import json
import os
import re
import time

import requests
from bs4 import BeautifulSoup

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
QUEUE_FILE = os.path.join(DATA_DIR, "uni_queue.json")

# QS 2025 rankings Wikipedia page
QS_WIKI_URL = "https://en.wikipedia.org/wiki/QS_World_University_Rankings"

REGION_COUNTRIES: dict[str, set[str]] = {
    "north_america": {"United States", "Canada", "Mexico"},
    "europe": {
        "United Kingdom", "Germany", "France", "Netherlands", "Switzerland",
        "Sweden", "Denmark", "Belgium", "Austria", "Italy", "Spain",
        "Finland", "Norway", "Ireland", "Portugal", "Czech Republic",
        "Poland", "Russia", "Luxembourg",
    },
    "asia": {
        "China", "Japan", "South Korea", "Singapore", "Hong Kong",
        "Taiwan", "India", "Malaysia", "Indonesia", "Thailand",
        "Vietnam", "Philippines",
    },
    "oceania": {"Australia", "New Zealand"},
    "middle_east": {
        "Saudi Arabia", "UAE", "Israel", "Qatar", "Jordan", "Lebanon",
    },
    "latin_america": {
        "Brazil", "Argentina", "Chile", "Colombia", "Mexico", "Peru",
    },
    "africa": {
        "South Africa", "Egypt", "Nigeria", "Ghana", "Kenya",
    },
}


def _fetch_qs_rankings() -> list[dict]:
    """Scrape QS rankings table from Wikipedia. Returns list sorted by rank."""
    headers = {"User-Agent": "Mozilla/5.0 (academic research tool)"}
    resp = requests.get(QS_WIKI_URL, headers=headers, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    universities: list[dict] = []

    # Find the main rankings table — look for table with "Institution" header
    for table in soup.find_all("table", class_="wikitable"):
        headers_row = table.find("tr")
        if not headers_row:
            continue
        cols = [th.get_text(strip=True).lower() for th in headers_row.find_all(["th", "td"])]
        if not any("institution" in c or "university" in c for c in cols):
            continue

        # Map column indices
        rank_idx = next((i for i, c in enumerate(cols) if "rank" in c), 0)
        name_idx = next((i for i, c in enumerate(cols) if "institution" in c or "university" in c), 1)
        country_idx = next((i for i, c in enumerate(cols) if "country" in c or "location" in c), 2)

        for row in table.find_all("tr")[1:]:
            cells = row.find_all(["td", "th"])
            if len(cells) <= max(rank_idx, name_idx, country_idx):
                continue
            rank_raw = cells[rank_idx].get_text(strip=True)
            name = cells[name_idx].get_text(strip=True)
            country = cells[country_idx].get_text(strip=True) if country_idx < len(cells) else ""

            # Parse rank — may be "1", "=2", "51-60", etc.
            rank_num = re.sub(r"[^0-9]", "", rank_raw.split("-")[0].split("=")[-1])
            if not rank_num or not name:
                continue
            universities.append({
                "rank": int(rank_num),
                "name": name,
                "country": country,
            })

        if universities:
            break

    universities.sort(key=lambda u: u["rank"])
    return universities


_cache: list[dict] = []
_cache_time: float = 0
CACHE_TTL = 3600  # 1 hour


def _get_rankings() -> list[dict]:
    global _cache, _cache_time
    if _cache and (time.time() - _cache_time) < CACHE_TTL:
        return _cache
    _cache = _fetch_qs_rankings()
    _cache_time = time.time()
    return _cache


def list_universities(
    region: str = "all",
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """
    Return a paginated list of QS-ranked universities filtered by region.

    Args:
        region:    One of: all, north_america, europe, asia, oceania,
                   middle_east, latin_america, africa
        page:      1-based page number.
        page_size: Results per page (default 20).

    Returns:
        {
          "region": str,
          "page": int,
          "total": int,
          "has_more": bool,
          "universities": [{"rank": N, "name": str, "country": str}, ...]
        }
    """
    rankings = _get_rankings()

    region_key = region.lower().replace(" ", "_")
    if region_key != "all" and region_key in REGION_COUNTRIES:
        allowed = REGION_COUNTRIES[region_key]
        rankings = [u for u in rankings if u["country"] in allowed]

    total = len(rankings)
    start = (page - 1) * page_size
    end = start + page_size
    page_data = rankings[start:end]

    return {
        "region": region,
        "page": page,
        "total": total,
        "has_more": end < total,
        "universities": page_data,
    }


def add_to_queue(university_names: list[str]) -> dict:
    """
    Add universities to uni_queue.json by name.
    Returns updated queue.
    """
    rankings = _get_rankings()
    name_map = {u["name"].lower(): u for u in rankings}

    queue: list[dict] = []
    if os.path.exists(QUEUE_FILE):
        with open(QUEUE_FILE) as f:
            queue = json.load(f)

    already_queued = {u["name"].lower() for u in queue}
    added = []
    not_found = []

    for name in university_names:
        key = name.lower()
        match = name_map.get(key)
        if not match:
            # fuzzy: check if any ranking name contains the search term
            candidates = [u for u in rankings if key in u["name"].lower()]
            match = candidates[0] if candidates else None
        if match:
            if match["name"].lower() not in already_queued:
                entry = {**match, "status": "pending"}
                queue.append(entry)
                already_queued.add(match["name"].lower())
                added.append(match["name"])
        else:
            not_found.append(name)

    with open(QUEUE_FILE, "w") as f:
        json.dump(queue, f, indent=2)

    return {"added": added, "not_found": not_found, "queue_length": len(queue)}


def get_queue() -> list[dict]:
    """Return current university queue."""
    if not os.path.exists(QUEUE_FILE):
        return []
    with open(QUEUE_FILE) as f:
        return json.load(f)


def mark_queue_entry(university_name: str, status: str) -> None:
    """Update the status of a university in the queue."""
    queue = get_queue()
    for entry in queue:
        if entry["name"].lower() == university_name.lower():
            entry["status"] = status
            break
    with open(QUEUE_FILE, "w") as f:
        json.dump(queue, f, indent=2)
