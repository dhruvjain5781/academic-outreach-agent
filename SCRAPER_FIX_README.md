# SCRAPER_FIX_README — Academic Outreach Agent

## Why this fix exists

The current scraping pipeline in `scrape_faculty.py` and `discover_dept_urls.py` uses BeautifulSoup to scrape `.edu` department pages. This approach fails in practice for three compounding reasons:

1. **University websites are inconsistent.** Every university has a different URL structure, different HTML layout, and different pagination scheme. There is no reliable universal scraper for `.edu` faculty pages.
2. **Many are JavaScript-rendered.** BeautifulSoup cannot execute JavaScript. Faculty lists built with React, Vue, or any JS framework return empty or incomplete HTML to a plain `requests` call.
3. **Pagination is not handled.** Most department pages show 10–20 faculty at a time and require interaction (clicks, scroll-load, or URL parameters) to get the rest. The current scraper gets the first partial page and stops.

The fix is to stop scraping `.edu` pages for faculty discovery entirely and replace the data sources with structured academic databases that already have this data indexed, are free to query, and return clean structured data.

---

## New data sources

### Source 1 — CSRankings CSV (CS departments only)

CSRankings publishes its full dataset as a public CSV on GitHub, updated regularly. It contains every CS faculty member at every ranked university with their name, affiliation, and Google Scholar ID. No scraping, no API key, no rate limits — just a CSV download.

```
URL: https://raw.githubusercontent.com/emeryberger/CSRankings/gh-pages/csrankings.csv
Columns: name, affiliation, homepage, scholarid
Coverage: CS, CE, AI, ML, HCI, Systems, Theory — all CS subfields
Update frequency: maintained actively, cache locally for 7 days
```

This single file replaces `discover_dept_urls.py` and the faculty discovery portion of `scrape_faculty.py` for any CS-adjacent department.

### Source 2 — Semantic Scholar API (all departments)

Semantic Scholar provides a free REST API covering all academic fields — not just CS. No API key required for basic use. Use this for BME, neuroscience, ECE, physics, or any field not covered by CSRankings. Also use it as a fallback for CS when a professor is not in CSRankings.

```
Base URL: https://api.semanticscholar.org/graph/v1
Author search: GET /author/search?query={name}+{university}&fields=name,affiliations,papers
Paper lookup: GET /author/{author_id}/papers?fields=title,year,abstract&limit=10
Rate limit: 1 request per second without API key — enforce with time.sleep(1)
```

### Source 3 — scholarly Python library (publication details)

`scholarly` wraps Google Scholar and returns rich author profiles including research interests, all publications with years, and citation counts. Use it when a Google Scholar ID is available (CSRankings provides these directly). It is slower than Semantic Scholar but returns more detail per author.

```bash
.venv/bin/pip install scholarly
```

Rate limit: Google Scholar will throttle if you make rapid requests. Always use `time.sleep(2)` between `scholarly.fill()` calls. For a typical session of 20–50 professor lookups this is fine without proxies.

---

## Changes required

### 1. New dependency — install `scholarly`

```bash
.venv/bin/pip install scholarly
```

Add to `requirements.txt`:
```
scholarly
```

### 2. Delete `tools/discover_dept_urls.py`

This file is no longer needed. Faculty are now discovered via CSRankings CSV and Semantic Scholar, not by finding and scraping department pages. Delete the file entirely.

### 3. Remove `discover_dept_urls` from `mcp_server.py`

Three places to edit:

**Remove the import:**

Before:
```python
from tools.discover_dept_urls import discover_dept_urls
```

After:
```python
# discover_dept_urls removed — replaced by CSRankings + Semantic Scholar
```

**Remove from `list_tools()`:** delete the `types.Tool(name="discover_dept_urls", ...)` entry.

**Remove from `call_tool()` dispatcher:** delete the `elif name == "discover_dept_urls":` branch.

### 4. Rewrite `tools/scrape_faculty.py`

Replace the entire file with the implementation below. The public interface — `scrape_faculty(uni_name, dept_url, search_keywords)` — keeps the same signature so the dispatcher in `mcp_server.py` does not need to change. The `dept_url` parameter is now ignored (kept for signature compatibility) and can be passed as `None` or an empty string.

```python
"""
tools/scrape_faculty.py

Faculty discovery and scoring via CSRankings CSV + Semantic Scholar API.
Replaces the previous BeautifulSoup .edu page scraper.

Public interface (unchanged):
    scrape_faculty(uni_name, dept_url, search_keywords) -> list[dict]

dept_url is accepted but ignored — kept for call-site compatibility.
"""

import json
import time
import pathlib
import csv
import io
import re
from datetime import datetime, timedelta

import requests

DATA_DIR = pathlib.Path("data")
CACHE_DIR = DATA_DIR / "faculty_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

CSRANKINGS_URL = "https://raw.githubusercontent.com/emeryberger/CSRankings/gh-pages/csrankings.csv"
CSRANKINGS_CACHE = DATA_DIR / "csrankings_cache.csv"
CSRANKINGS_TTL_DAYS = 7

SEMANTIC_SCHOLAR_BASE = "https://api.semanticscholar.org/graph/v1"
RECENT_YEAR_CUTOFF = 2024  # only papers from this year onward used for Hook


# ── CSRankings ────────────────────────────────────────────────────────────────

def _get_csrankings() -> list[dict]:
    """Download and cache the CSRankings CSV. Returns list of row dicts."""
    if CSRANKINGS_CACHE.exists():
        age = datetime.now() - datetime.fromtimestamp(CSRANKINGS_CACHE.stat().st_mtime)
        if age < timedelta(days=CSRANKINGS_TTL_DAYS):
            text = CSRANKINGS_CACHE.read_text(encoding="utf-8")
            return list(csv.DictReader(io.StringIO(text)))

    resp = requests.get(CSRANKINGS_URL, timeout=15)
    resp.raise_for_status()
    CSRANKINGS_CACHE.write_text(resp.text, encoding="utf-8")
    return list(csv.DictReader(io.StringIO(resp.text)))


def _search_csrankings(uni_name: str) -> list[dict]:
    """
    Return all CSRankings entries whose affiliation fuzzy-matches uni_name.
    Matching is case-insensitive substring — 'MIT' matches 'Massachusetts Institute of Technology'.
    """
    rows = _get_csrankings()
    uni_lower = uni_name.lower()

    # build a small alias map for common short names
    aliases = {
        "mit": "massachusetts institute of technology",
        "cmu": "carnegie mellon",
        "uc berkeley": "university of california, berkeley",
        "georgia tech": "georgia institute of technology",
        "usc": "university of southern california",
    }
    search_term = aliases.get(uni_lower, uni_lower)

    return [
        r for r in rows
        if search_term in r.get("affiliation", "").lower()
        or uni_lower in r.get("affiliation", "").lower()
    ]


# ── Semantic Scholar ──────────────────────────────────────────────────────────

def _ss_search_author(name: str, uni_name: str) -> dict | None:
    """Search Semantic Scholar for an author by name + university. Returns first match or None."""
    query = f"{name} {uni_name}"
    url = f"{SEMANTIC_SCHOLAR_BASE}/author/search"
    params = {
        "query": query,
        "fields": "name,affiliations,authorId",
        "limit": 3,
    }
    try:
        time.sleep(1)  # respect rate limit
        resp = requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("data", [])
        if not results:
            return None
        # prefer result whose name closely matches
        for r in results:
            if name.split()[-1].lower() in r.get("name", "").lower():
                return r
        return results[0]
    except Exception:
        return None


def _ss_get_recent_papers(author_id: str) -> list[dict]:
    """
    Fetch recent papers for a Semantic Scholar author ID.
    Returns papers sorted by year descending, filtered to RECENT_YEAR_CUTOFF+.
    Falls back to all papers if none are recent.
    """
    url = f"{SEMANTIC_SCHOLAR_BASE}/author/{author_id}/papers"
    params = {
        "fields": "title,year,abstract",
        "limit": 20,
    }
    try:
        time.sleep(1)
        resp = requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        papers = resp.json().get("data", [])
        papers.sort(key=lambda p: p.get("year") or 0, reverse=True)
        recent = [p for p in papers if (p.get("year") or 0) >= RECENT_YEAR_CUTOFF]
        return recent if recent else papers[:5]
    except Exception:
        return []


# ── scholarly (Google Scholar) ────────────────────────────────────────────────

def _scholarly_get_papers(scholar_id: str) -> list[dict]:
    """
    Use scholarly to fetch publications for a Google Scholar ID.
    Returns list of {title, year} dicts sorted by year descending.
    Falls back to empty list on any error (Scholar rate limits, network, etc.)
    """
    try:
        from scholarly import scholarly as _scholarly
        author = _scholarly.search_author_id(scholar_id)
        time.sleep(2)
        filled = _scholarly.fill(author, sections=["publications"])
        pubs = filled.get("publications", [])
        results = []
        for p in pubs:
            bib = p.get("bib", {})
            year = bib.get("pub_year")
            title = bib.get("title", "")
            if title:
                results.append({
                    "title": title,
                    "year": int(year) if year else None,
                    "abstract": bib.get("abstract", ""),
                })
        results.sort(key=lambda p: p.get("year") or 0, reverse=True)
        recent = [p for p in results if (p.get("year") or 0) >= RECENT_YEAR_CUTOFF]
        return recent if recent else results[:5]
    except Exception:
        return []


# ── broad filter ──────────────────────────────────────────────────────────────

def _broad_filter(faculty_list: list[dict], search_keywords: list[str]) -> list[dict]:
    """
    Keep faculty whose research_text contains at least one search keyword.
    Pass-through (no filtering) if search_keywords is empty.
    research_text is built from: name + interests + paper titles concatenated.
    """
    if not search_keywords:
        return faculty_list
    keywords_lower = {kw.lower() for kw in search_keywords}
    filtered = []
    for f in faculty_list:
        text = f.get("research_text", "").lower()
        if any(kw in text for kw in keywords_lower):
            filtered.append(f)
    return filtered


# ── pillar scoring ────────────────────────────────────────────────────────────

def _score_against_pillars(faculty: dict, search_keywords: list[str]) -> float:
    """
    Simple keyword overlap score between faculty research_text and search_keywords.
    Returns a float 0.0–1.0. Claude does the deeper semantic scoring in SYSTEM_PROMPT —
    this is just a numeric pre-sort so the shortlist is ordered before Claude sees it.
    """
    if not search_keywords:
        return 0.5
    text = faculty.get("research_text", "").lower()
    hits = sum(1 for kw in search_keywords if kw.lower() in text)
    return round(hits / len(search_keywords), 3)


# ── main entry point ──────────────────────────────────────────────────────────

def scrape_faculty(
    uni_name: str,
    dept_url: str | None,   # accepted but ignored — kept for call-site compatibility
    search_keywords: list[str] | None = None,
) -> list[dict]:
    """
    Discover and score faculty for uni_name.

    Strategy:
      1. Try CSRankings CSV for CS faculty (fast, structured, includes Scholar ID).
      2. For each CSRankings hit: fetch papers via scholarly (Scholar ID available)
         or Semantic Scholar (fallback).
      3. If CSRankings returns nothing (non-CS field or unrecognised uni name):
         fall back to Semantic Scholar author search using search_keywords as
         query terms to find relevant authors at that university.

    Returns list of faculty dicts, sorted by pillar_score descending.
    Each dict contains:
        name, affiliation, scholar_id (if known), homepage (if known),
        recent_papers ([{title, year, abstract}]),
        research_text (concatenated text for filtering/scoring),
        pillar_score (float),
        no_recent_work (bool — True if no papers >= RECENT_YEAR_CUTOFF)
    """
    if search_keywords is None:
        search_keywords = []

    # ── check cache ──
    uni_slug = re.sub(r"[^\w]", "_", uni_name.lower())
    cache_dir = CACHE_DIR / uni_slug
    raw_cache = cache_dir / "faculty_raw.json"

    if raw_cache.exists():
        age = datetime.now() - datetime.fromtimestamp(raw_cache.stat().st_mtime)
        if age < timedelta(days=30):
            faculty_list = json.loads(raw_cache.read_text())
            filtered = _broad_filter(faculty_list, search_keywords)
            for f in filtered:
                f["pillar_score"] = _score_against_pillars(f, search_keywords)
            filtered.sort(key=lambda f: f["pillar_score"], reverse=True)
            return filtered

    # ── Strategy 1: CSRankings ──
    cs_rows = _search_csrankings(uni_name)
    faculty_list = []

    if cs_rows:
        for row in cs_rows:
            scholar_id = row.get("scholarid", "").strip()
            homepage = row.get("homepage", "").strip()

            # fetch papers: try scholarly first (richer), fall back to Semantic Scholar
            papers = []
            if scholar_id:
                papers = _scholarly_get_papers(scholar_id)
            if not papers:
                ss_author = _ss_search_author(row["name"], uni_name)
                if ss_author:
                    papers = _ss_get_recent_papers(ss_author["authorId"])

            research_text = " ".join([
                row.get("name", ""),
                " ".join(p.get("title", "") for p in papers),
                " ".join(p.get("abstract", "") for p in papers),
            ])

            recent_papers = [p for p in papers if (p.get("year") or 0) >= RECENT_YEAR_CUTOFF]

            faculty_list.append({
                "name": row["name"],
                "affiliation": row.get("affiliation", uni_name),
                "scholar_id": scholar_id,
                "homepage": homepage,
                "recent_papers": papers,  # already year-desc sorted
                "research_text": research_text,
                "pillar_score": 0.0,
                "no_recent_work": len(recent_papers) == 0,
                "source": "csrankings",
            })

    # ── Strategy 2: Semantic Scholar fallback (non-CS or CSRankings miss) ──
    if not faculty_list and search_keywords:
        for keyword in search_keywords[:3]:  # limit to top 3 keywords to avoid hammering API
            query = f"{keyword} {uni_name}"
            url = f"{SEMANTIC_SCHOLAR_BASE}/author/search"
            params = {
                "query": query,
                "fields": "name,affiliations,authorId,homepage",
                "limit": 10,
            }
            try:
                time.sleep(1)
                resp = requests.get(url, params=params, timeout=10)
                resp.raise_for_status()
                authors = resp.json().get("data", [])
                for author in authors:
                    # filter to authors actually affiliated with this university
                    affiliations = author.get("affiliations", [])
                    aff_text = " ".join(
                        a.get("name", "") if isinstance(a, dict) else str(a)
                        for a in affiliations
                    ).lower()
                    if uni_name.lower() not in aff_text and uni_slug.replace("_", " ") not in aff_text:
                        continue
                    # skip duplicates
                    if any(f["name"] == author["name"] for f in faculty_list):
                        continue

                    papers = _ss_get_recent_papers(author["authorId"])
                    research_text = " ".join([
                        author.get("name", ""),
                        " ".join(p.get("title", "") for p in papers),
                        " ".join(p.get("abstract", "") for p in papers),
                    ])
                    recent_papers = [p for p in papers if (p.get("year") or 0) >= RECENT_YEAR_CUTOFF]

                    faculty_list.append({
                        "name": author["name"],
                        "affiliation": uni_name,
                        "scholar_id": None,
                        "homepage": author.get("homepage", ""),
                        "recent_papers": papers,
                        "research_text": research_text,
                        "pillar_score": 0.0,
                        "no_recent_work": len(recent_papers) == 0,
                        "source": "semantic_scholar",
                    })
            except Exception:
                continue

    # ── cache raw results ──
    cache_dir.mkdir(parents=True, exist_ok=True)
    raw_cache.write_text(json.dumps(faculty_list, indent=2))

    # ── filter + score ──
    filtered = _broad_filter(faculty_list, search_keywords)
    for f in filtered:
        f["pillar_score"] = _score_against_pillars(f, search_keywords)
    filtered.sort(key=lambda f: f["pillar_score"], reverse=True)

    # ── cache matched results ──
    matched_cache = cache_dir / "faculty_matched.json"
    matched_cache.write_text(json.dumps(filtered[:20], indent=2))

    return filtered
```

### 5. Update `tools/find_email.py` — strategy 1 changes

The first strategy previously scraped broad department pages. Replace it with a targeted scrape of the professor's own homepage URL, which is now returned directly by `scrape_faculty`.

Before (strategy 1 in `find_email.py`):
```python
# Strategy 1: scrape department page and search for email
resp = requests.get(dept_url, timeout=10)
soup = BeautifulSoup(resp.text, "html.parser")
emails = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", soup.get_text())
```

After (strategy 1 in `find_email.py`):
```python
# Strategy 1: scrape the professor's own homepage URL (returned by scrape_faculty)
# This is a targeted single-page scrape — reliable because it is one known URL.
if homepage_url:
    try:
        resp = requests.get(homepage_url, timeout=10)
        soup = BeautifulSoup(resp.text, "html.parser")
        # check mailto links first — most reliable
        for a in soup.find_all("a", href=True):
            if a["href"].startswith("mailto:"):
                email = a["href"].replace("mailto:", "").strip().split("?")[0]
                if email:
                    return {"address": email, "status": "verified", "source": homepage_url}
        # fall back to regex on page text
        emails = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", soup.get_text())
        edu_emails = [e for e in emails if ".edu" in e]
        if edu_emails:
            return {"address": edu_emails[0], "status": "verified", "source": homepage_url}
    except Exception:
        pass
```

Update the `find_email` function signature to accept `homepage_url` as a parameter:

Before:
```python
def find_email(professor_name: str, uni_name: str, domain: str) -> dict:
```

After:
```python
def find_email(professor_name: str, uni_name: str, domain: str, homepage_url: str = "") -> dict:
```

Update the call site in `mcp_server.py` dispatcher to pass `homepage_url` from the faculty dict:

Before:
```python
result = find_email(name, uni_name, domain)
```

After:
```python
result = find_email(name, uni_name, domain, homepage_url=faculty.get("homepage", ""))
```

### 6. Update `mcp_server.py` — remove Stage 3 URL confirmation from `SYSTEM_PROMPT`

The Stage 4 URL confirmation step ("here are 3 candidate URLs, which should I scrape?") no longer exists. Remove it from `SYSTEM_PROMPT`.

Before (in SYSTEM_PROMPT Stage 4 section):
```
Stage 4: Call discover_dept_urls to find faculty directory pages for the
university. Present the top 3 URLs to the user and wait for their selection.
Then call scrape_faculty with the confirmed URL.
```

After:
```
Stage 4: Call scrape_faculty(uni_name, dept_url=None, search_keywords) directly.
Faculty are discovered via CSRankings and Semantic Scholar — no URL confirmation
step is needed. Present the returned shortlist to the user ranked by pillar_score.
Flag any faculty where no_recent_work is True.
```

### 7. Update `data/dept_url_seeds.json`

This file is now unused. Add a deprecation note at the top so it is not confused with active config:

```json
{
  "_deprecated": "dept_url_seeds.json is no longer used. Faculty discovery now uses CSRankings CSV and Semantic Scholar API. This file is kept to avoid breaking any references but is never read or written.",
  "MIT": {
    "cs": "https://www.csail.mit.edu/people"
  }
}
```

### 8. Update `CLAUDE.md`

**Update the tool modules table:**

Before:
```
| `tools/discover_dept_urls.py` | DuckDuckGo HTML search; URL scoring; `dept_url_seeds.json` |
| `tools/scrape_faculty.py` | BeautifulSoup page scraping; `data/faculty_cache/<uni>/` (30-day file TTL); broad keyword filter → pillar score |
```

After:
```
| `tools/scrape_faculty.py` | CSRankings CSV (CS) + Semantic Scholar API (all fields) + scholarly (Google Scholar publications); `data/faculty_cache/<uni>/` (30-day file TTL); broad keyword filter → pillar score. `discover_dept_urls.py` has been removed. |
```

**Replace the Stage 2 produces two files section — add a note on search_keywords source:**

Add after the existing `search_keywords cross-file flow` section:
```
### Faculty data sources (in priority order)

1. CSRankings CSV (`data/csrankings_cache.csv`, 7-day TTL) — CS faculty only,
   includes Google Scholar ID for direct scholarly lookup.
2. scholarly Python library — used when Scholar ID is available from CSRankings.
   Always add time.sleep(2) between scholarly.fill() calls.
3. Semantic Scholar API (api.semanticscholar.org/graph/v1) — all fields,
   no API key, 1 req/sec. Used as fallback when CSRankings returns nothing.

`.edu` page scraping is no longer used for faculty discovery.
`discover_dept_urls.py` has been deleted.
`dept_url_seeds.json` is deprecated and no longer read or written.
```

---

## Summary of all changes

| File | Action | Reason |
|---|---|---|
| `tools/discover_dept_urls.py` | **Delete entirely** | Replaced by CSRankings + Semantic Scholar |
| `tools/scrape_faculty.py` | **Rewrite entirely** | New data sources, same public interface |
| `tools/find_email.py` | **Update strategy 1 + signature** | Targeted homepage scrape instead of dept page |
| `mcp_server.py` | **Remove discover_dept_urls registration + update SYSTEM_PROMPT** | Tool no longer exists; Stage 4 flow changes |
| `data/dept_url_seeds.json` | **Add deprecation note** | No longer read or written |
| `CLAUDE.md` | **Update tool table + add data sources section** | Reflect new architecture |
| `requirements.txt` | **Add `scholarly`** | New dependency |

## What does not change

- The `scrape_faculty` function signature — `(uni_name, dept_url, search_keywords)` — is preserved so the dispatcher in `mcp_server.py` needs only the SYSTEM_PROMPT update, not a signature change.
- The faculty cache structure — `data/faculty_cache/<uni>/faculty_raw.json` and `faculty_matched.json` — is unchanged. Existing cached data from the old scraper is stale and should be deleted (`rm -rf data/faculty_cache/`) before the first run with the new code.
- All other tools — `read_profile`, `list_universities`, `find_email`, `send_email` — are unchanged except the `find_email` signature update above.
- The 30-day cache TTL, `no_recent_work` flagging, `pillar_score` field, and `verified/found/heuristic` email status flags all work identically.

## First run after applying fixes

```bash
# clear stale scraper cache
rm -rf data/faculty_cache/
rm -f data/csrankings_cache.csv  # will re-download fresh on first scrape_faculty call

# confirm scholarly installed
.venv/bin/python -c "from scholarly import scholarly; print('scholarly OK')"

# smoke test
.venv/bin/python -c "
from tools.scrape_faculty import scrape_faculty
results = scrape_faculty('Carnegie Mellon', None, ['machine learning', 'robotics'])
print(f'{len(results)} faculty found')
if results:
    print(results[0]['name'], '|', results[0]['pillar_score'])
    print('recent papers:', [p['title'] for p in results[0]['recent_papers'][:2]])
"
```

Expected output: 10+ faculty found, with real names, scores above 0, and real paper titles from 2024 or 2025. If `scholarly` hits a rate limit on first run, the Semantic Scholar fallback takes over automatically — you will still get results, just without Google Scholar abstracts.
