"""
tools/scrape_faculty.py

Faculty discovery and scoring.

Primary source: CSRankings CSV (CS faculty, includes Scholar IDs) — fast, free, reliable.
Fallback: Semantic Scholar API with aggressive rate-limit handling + retry.
scholarly is NOT used — Google Scholar blocks automated requests too aggressively.

Public interface (unchanged):
    scrape_faculty(uni_name, dept_url, search_keywords) -> list[dict]

dept_url is accepted but ignored — kept for call-site compatibility.
"""

import csv
import io
import json
import pathlib
import re
import time
from datetime import datetime, timedelta

import requests

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

DATA_DIR = pathlib.Path(__file__).parent.parent / "data"
CACHE_DIR = DATA_DIR / "faculty_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

CSRANKINGS_URL = "https://raw.githubusercontent.com/emeryberger/CSRankings/gh-pages/csrankings.csv"
CSRANKINGS_CACHE = DATA_DIR / "csrankings_cache.csv"
CSRANKINGS_TTL_DAYS = 7

SEMANTIC_SCHOLAR_BASE = "https://api.semanticscholar.org/graph/v1"
RECENT_YEAR_CUTOFF = 2024

# ---------------------------------------------------------------------------
# University name aliases
# Short names → substring of the affiliation field in CSRankings
# ---------------------------------------------------------------------------

UNI_ALIASES = {
    "mit": "massachusetts institute of technology",
    "cmu": "carnegie mellon",
    "carnegie mellon": "carnegie mellon",
    "uc berkeley": "university of california, berkeley",
    "berkeley": "university of california, berkeley",
    "georgia tech": "georgia institute of technology",
    "usc": "university of southern california",
    "ucla": "university of california, los angeles",
    "ucsd": "university of california, san diego",
    "uw": "university of washington",
    "uiuc": "university of illinois",
    "nyu": "new york university",
    "columbia": "columbia university",
    "princeton": "princeton university",
    "stanford": "stanford university",
    "harvard": "harvard university",
    "yale": "yale university",
    "cornell": "cornell university",
    "cmu": "carnegie mellon",
    "toronto": "university of toronto",
    "waterloo": "university of waterloo",
    "mcgill": "mcgill university",
    "edinburgh": "university of edinburgh",
    "oxford": "university of oxford",
    "cambridge": "university of cambridge",
    "eth": "eth zurich",
    "epfl": "ecole polytechnique",
    "tum": "technical university of munich",
}


# ---------------------------------------------------------------------------
# CSRankings
# ---------------------------------------------------------------------------

def _get_csrankings() -> list[dict]:
    """Download and cache CSRankings CSV. Returns list of row dicts."""
    if CSRANKINGS_CACHE.exists():
        age = datetime.now() - datetime.fromtimestamp(CSRANKINGS_CACHE.stat().st_mtime)
        if age < timedelta(days=CSRANKINGS_TTL_DAYS):
            text = CSRANKINGS_CACHE.read_text(encoding="utf-8")
            return list(csv.DictReader(io.StringIO(text)))

    print("  [scrape_faculty] Downloading CSRankings CSV...", flush=True)
    resp = requests.get(CSRANKINGS_URL, timeout=20)
    resp.raise_for_status()
    CSRANKINGS_CACHE.write_text(resp.text, encoding="utf-8")
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    print(f"  [scrape_faculty] CSRankings downloaded: {len(rows)} faculty total", flush=True)
    return rows

def _deduplicate_by_name(rows: list[dict]) -> list[dict]:
    """
    Collapse only true name variants of the same person.
    Two rows are considered the same person only if:
      - Same last name AND
      - Same first initial AND
      - Neither name ends in a disambiguation suffix like '0001'
    Keeps the shorter/cleaner name form.
    """
    seen = {}  # (last, first_initial) -> row
    result = []

    for row in rows:
        name = row.get("name", "").strip()
        parts = name.split()

        if not parts:
            continue

        # Skip CSRankings disambiguation suffixes entirely — these are
        # different people who happen to share a name, not duplicates
        if re.match(r'^\d{4}$', parts[-1]):
            result.append(row)
            continue

        last = parts[-1].lower()
        first_initial = parts[0][:3].lower() if parts[0] else ""
        key = (last, first_initial)

        if key not in seen:
            seen[key] = row
            result.append(row)
        else:
            # Same last name + first initial — likely same person
            # Keep the shorter first name (canonical form)
            existing = seen[key]
            existing_name = existing.get("name", "")
            if len(name) < len(existing_name):
                result.remove(existing)
                seen[key] = row
                result.append(row)

    return result

def _search_csrankings(uni_name: str) -> list[dict]:
    """
    Return CSRankings rows whose affiliation matches uni_name.
    Tries alias lookup first, then direct substring match.
    """
    rows = _get_csrankings()
    uni_lower = uni_name.lower().strip()
    search_term = UNI_ALIASES.get(uni_lower, uni_lower)

    matched = [
        r for r in rows
        if search_term in r.get("affiliation", "").lower()
        or uni_lower in r.get("affiliation", "").lower()
    ]

    # Strip \r from values (CSV artifact)
    cleaned = []
    for r in matched:
        cleaned.append({k: v.strip() for k, v in r.items()})

    cleaned = _deduplicate_by_name(cleaned)
    print(f"  [scrape_faculty] CSRankings: {len(cleaned)} faculty after dedup for '{uni_name}'")
    return cleaned


# ---------------------------------------------------------------------------
# Semantic Scholar — with retry and graceful degradation
# ---------------------------------------------------------------------------

# Add this at the top level of your script, under the constants
SS_COOLDOWN = 2.0  # Safe for free tier
LAST_SS_CALL = 0

def _ss_request(url: str, params: dict, retries: int = 10) -> dict | None:
    global LAST_SS_CALL
    for attempt in range(retries):
        try:
            # 1. HARD THROTTLE (Increased to 3.1s)
            now = time.time()
            elapsed = now - LAST_SS_CALL
            if elapsed < 1.1:
                time.sleep(1.1 - elapsed)
            
            resp = requests.get(url, params=params, timeout=15)
            LAST_SS_CALL = time.time()

            if resp.status_code == 200:
                return resp.json()
            
            if resp.status_code == 429:
                # 2. NUCLEAR BACKOFF: Wait a full minute on first hit
                wait = 5 * (attempt + 1)
                print(f"\n  [!] Rate limited! Cooling down for {wait}s...", flush=True)
                time.sleep(wait)
                continue # Try again after the long sleep
                
            return None
        except Exception as e:
            print(f"\n  [!] Request error: {e}", flush=True)
            time.sleep(5) # Small sleep on network error
    return None


def _ss_get_papers_by_author_id(author_id: str) -> list[dict]:
    """Fetch recent papers for a Semantic Scholar author ID."""
    data = _ss_request(
        f"{SEMANTIC_SCHOLAR_BASE}/author/{author_id}/papers",
        {"fields": "title,year,abstract", "limit": 15},
    )
    if not data:
        return []
    papers = data.get("data", [])
    papers.sort(key=lambda p: p.get("year") or 0, reverse=True)
    return papers


def _ss_search_and_get_papers(name: str, uni_name: str) -> tuple[str | None, list[dict]]:
    """
    Dynamically identifies the correct professor by matching 
    returned affiliations against the requested university name.
    """
    # 1. DYNAMIC KEYWORDS: Clean the uni_name to get core search terms
    # Removes common words like 'of', 'the', 'university'
    stop_words = {'university', 'of', 'the', 'institute', 'technology', 'and', 'at'}
    uni_parts = [word.lower() for word in re.split(r'\W+', uni_name) if word.lower() not in stop_words]
    
    # 2. BROAD SEARCH: Search by professor name ONLY
    data = _ss_request(
        f"{SEMANTIC_SCHOLAR_BASE}/author/search",
        {
            "query": name, 
            "fields": "name,affiliations,authorId",
            "limit": 10, # Check more results to ensure we find the right one
        },
    )
    
    if not data or not data.get("data"):
        return None, []

    results = data.get("data", [])
    best_match = None
    
    # 3. DYNAMIC VALIDATION: Check if any returned affiliation matches our uni keywords
    # 3. DYNAMIC VALIDATION
    for r in results:
        # Extract affiliation names whether they are strings or dicts
        raw_affs = r.get("affiliations", [])
        aff_names = []
        for a in raw_affs:
            if isinstance(a, dict):
                aff_names.append(a.get("name", ""))
            else:
                aff_names.append(str(a))
        
        aff_text = " ".join(aff_names).lower()
        
        # Match if any significant part of the uni name exists in the profile
        if any(kw in aff_text for kw in uni_parts):
            best_match = r
            break
            
    # 4. FALLBACK: If no affiliation match, check for exact name match
    if not best_match:
        for r in results:
            if r.get("name", "").lower() == name.lower():
                best_match = r
                break

    # 5. NO MATCH FOUND — return nothing rather than wrong person's papers
    if not best_match:
        return None, []

    author_id = best_match["authorId"]
    return author_id, [] 


# ---------------------------------------------------------------------------
# Scholar ID → Semantic Scholar author ID mapping
# (CSRankings has Google Scholar IDs; SS has its own IDs — bridge via name search)
# ---------------------------------------------------------------------------

def _get_papers_for_faculty(name: str, uni_name: str, scholar_id: str) -> list[dict]:
    """
    Get publications for a faculty member.
    Strategy: Semantic Scholar search by name+uni (Scholar ID not directly usable in SS).
    Falls back to empty list if SS is unavailable — faculty still appears in results,
    just without publication data for scoring.
    """
    author_id, _ = _ss_search_and_get_papers(name, uni_name)
    if not author_id:
        return []
    return _ss_get_papers_by_author_id(author_id)


# ---------------------------------------------------------------------------
# Broad filter
# ---------------------------------------------------------------------------

def _broad_filter(faculty_list: list[dict], search_keywords: list[str]) -> list[dict]:
    if not search_keywords:
        return faculty_list
    keywords_lower = {kw.lower() for kw in search_keywords}
    
    # Split multi-word keywords into individual words for partial matching
    kw_words = {
        word.lower() 
        for kw in search_keywords 
        for word in kw.split() 
        if len(word) > 4  # skip short words
    }
    
    result = []
    for f in faculty_list:
        # Primary: check paper titles only (high signal)
        title_text = " ".join(
            p.get("title", "") for p in f.get("recent_papers", [])
        ).lower()
        
        # Also check name and affiliation (catches field-specific names)
        name_text = f.get("name", "").lower() + " " + f.get("affiliation", "").lower()
        
        check_text = title_text + " " + name_text
        
        # Pass if any full keyword OR any significant keyword word hits
        if (any(kw in check_text for kw in keywords_lower) or
                any(w in check_text for w in kw_words)):
            result.append(f)
    
    return result


# ---------------------------------------------------------------------------
# Pillar scoring
# ---------------------------------------------------------------------------

def _score(faculty: dict, search_keywords: list[str]) -> float:
    score = 0.0

    # Base floor — has any papers
    if faculty.get("recent_papers"):
        score += 0.1

    # Recency bonus — active researcher
    if not faculty.get("no_recent_work"):
        score += 0.15

    if not search_keywords:
        return round(score, 3)

    # Build two separate text targets:
    # title_text = only paper titles (high signal)
    # full_text  = everything including abstracts (lower signal)
    papers = faculty.get("recent_papers", [])
    title_text = " ".join(p.get("title", "") for p in papers).lower()
    full_text = faculty.get("research_text", "").lower()

    title_hits = 0
    abstract_hits = 0

    for kw in search_keywords:
        kw_lower = kw.lower()
        # Split multi-word keywords and check each word independently
        kw_words = [w for w in kw_lower.split() if len(w) > 3]

        # Title match — strong signal, full keyword or majority of words present
        if kw_lower in title_text:
            title_hits += 1
        elif kw_words and sum(1 for w in kw_words if w in title_text) >= len(kw_words) * 0.6:
            title_hits += 0.6

        # Abstract/full text match — weaker signal, only if not already a title hit
        elif kw_lower in full_text:
            abstract_hits += 1
        elif kw_words and sum(1 for w in kw_words if w in full_text) >= len(kw_words) * 0.6:
            abstract_hits += 0.4

    kw_count = len(search_keywords)
    # Title matches worth 0.6, abstract matches worth 0.25
    score += (title_hits / kw_count) * 0.6
    score += (abstract_hits / kw_count) * 0.25

    return round(min(score, 1.0), 3)

# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def scrape_faculty(
    uni_name: str,
    dept_url: str | None = None,   # accepted but ignored
    search_keywords: list[str] | None = None,
) -> list[dict]:
    """
    Discover and score faculty for uni_name.

    Phase 1: CSRankings CSV — fast, structured, no rate limits.
             Gets all CS faculty at the university with homepage URLs.
    Phase 2: For each faculty member, fetch recent papers from Semantic Scholar.
             Gracefully skips on rate limits — faculty still returned, just
             with empty recent_papers (Claude scores on name/homepage text only).
    Phase 3: Broad filter by search_keywords, then sort by pillar_score.

    Returns top 20 matched faculty, each with:
        name, affiliation, scholar_id, homepage,
        recent_papers ([{title, year, abstract}]),
        research_text, pillar_score, no_recent_work, source
    """
    if search_keywords is None:
        search_keywords = []

    # ── Cache check ──────────────────────────────────────────────────────────
    uni_slug = re.sub(r"[^\w]", "_", uni_name.lower())
    cache_dir = CACHE_DIR / uni_slug
    raw_cache = cache_dir / "faculty_raw.json"

    if raw_cache.exists():
        age = datetime.now() - datetime.fromtimestamp(raw_cache.stat().st_mtime)
        if age < timedelta(days=30):
            print(f"  [scrape_faculty] Using cached data for '{uni_name}'", flush=True)
            faculty_list = json.loads(raw_cache.read_text())
            filtered = _broad_filter(faculty_list, search_keywords)
            for f in filtered:
                f["pillar_score"] = _score(f, search_keywords)
            filtered.sort(key=lambda f: f["pillar_score"], reverse=True)
            return filtered[:20]

    # ── Phase 1: CSRankings ──────────────────────────────────────────────────
    cs_rows = _search_csrankings(uni_name)
    faculty_list: list[dict] = []

    if cs_rows:
        print(f"  [scrape_faculty] Processing {len(cs_rows)} faculty via Semantic Scholar...", flush=True)

        for i, row in enumerate(cs_rows):
            name = row.get("name", "").strip()
            homepage = row.get("homepage", "").strip()
            scholar_id = row.get("scholarid", "").strip()

            if not name:
                continue

            # NEW: Print name first without a newline
            print(f"  [scrape_faculty] {i+1}/{len(cs_rows)} | {name}...", end=" ", flush=True)

            # API Call
            papers = _get_papers_for_faculty(name, uni_name, scholar_id)
            recent_papers = [p for p in papers if (p.get("year") or 0) >= RECENT_YEAR_CUTOFF]

            # NEW: Print success message with paper count
            print(f"Success! (Papers: {len(papers)}, Recent: {len(recent_papers)})", flush=True)

            # Build research_text from all available signals
            research_text = " ".join(filter(None, [
                name,
                row.get("affiliation", ""),
                " ".join(p.get("title", "") for p in papers),
                " ".join(p.get("abstract", "") for p in papers if p.get("abstract")),
            ]))

            faculty_list.append({
                "name": name,
                "affiliation": row.get("affiliation", uni_name).strip(),
                "scholar_id": scholar_id,
                "homepage": homepage,
                "recent_papers": papers,
                "research_text": research_text,
                "pillar_score": 0.0,
                "no_recent_work": len(recent_papers) == 0,
                "source": "csrankings",
            })

    # ── Phase 2: Semantic Scholar fallback (non-CS or unrecognised uni) ──────
    if not faculty_list:
        print(f"  [scrape_faculty] No CSRankings results for '{uni_name}' — trying Semantic Scholar search", flush=True)
        for keyword in (search_keywords or ["research"])[:2]:
            data = _ss_request(
                f"{SEMANTIC_SCHOLAR_BASE}/author/search",
                {
                    "query": f"{keyword} {uni_name}",
                    "fields": "name,affiliations,authorId,homepage",
                    "limit": 15,
                },
            )
            if not data:
                continue
            for author in data.get("data", []):
                aff_text = " ".join(
                    a.get("name", "") if isinstance(a, dict) else str(a)
                    for a in author.get("affiliations", [])
                ).lower()
                if uni_name.lower() not in aff_text:
                    continue
                if any(f["name"] == author["name"] for f in faculty_list):
                    continue

                papers = _ss_get_papers_by_author_id(author["authorId"])
                recent_papers = [p for p in papers if (p.get("year") or 0) >= RECENT_YEAR_CUTOFF]
                research_text = " ".join(filter(None, [
                    author.get("name", ""),
                    " ".join(p.get("title", "") for p in papers),
                    " ".join(p.get("abstract", "") for p in papers if p.get("abstract")),
                ]))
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

    # ── Cache raw results ────────────────────────────────────────────────────
    cache_dir.mkdir(parents=True, exist_ok=True)
    raw_cache.write_text(json.dumps(faculty_list, indent=2))
    print(f"  [scrape_faculty] Cached {len(faculty_list)} faculty to {raw_cache}", flush=True)

    # ── Filter + score ───────────────────────────────────────────────────────
    filtered = _broad_filter(faculty_list, search_keywords)
    print(f"  [scrape_faculty] After broad filter: {len(filtered)}/{len(faculty_list)} faculty remain", flush=True)

    # If filter is too aggressive (zero results), return top 20 unfiltered
    # so Claude can do semantic scoring rather than returning nothing
    if not filtered and faculty_list:
        print(f"  [scrape_faculty] Filter returned 0 — returning unfiltered top 20 for Claude to score", flush=True)
        filtered = faculty_list

    for f in filtered:
        f["pillar_score"] = _score(f, search_keywords)
    filtered.sort(key=lambda f: f["pillar_score"], reverse=True)

    matched = filtered[:20]

    # Cache matched shortlist
    matched_cache = cache_dir / "faculty_matched.json"
    matched_cache.write_text(json.dumps(matched, indent=2))

    return matched