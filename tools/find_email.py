"""
Finds professor email addresses.
NEVER constructs or guesses emails — only returns addresses found online.

Strategy 1: Scrape homepage URL directly (from scrape_faculty).
Strategy 2: ddgs search -> pick best .edu or personal page -> scrape for email.
Strategy 3: Return not_found with best URL found for manual lookup.
"""

import re
import time
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
    )
}

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")

JUNK_EMAILS = {
    "noreply", "webmaster", "info@", "admin@", "support@",
    "example", "privacy", "contact@", "help@", "no-reply"
}

# Sites that never have a professor's personal email — skip these entirely
SKIP_DOMAINS = {
    "scholar.google.com", "linkedin.com", "ratemyprofessors.com",
    "researchgate.net", "dl.acm.org", "youtube.com", "twitter.com",
    "facebook.com", "semanticscholar.org", "dblp.org", "wikipedia.org",
    "arxiv.org", "springer.com", "ieee.org", "acm.org",
}


def _is_skippable(url: str) -> bool:
    """Return True if this URL is from a site that won't have a personal email."""
    domain = urlparse(url).netloc.lower().lstrip("www.")
    return any(skip in domain for skip in SKIP_DOMAINS)


def _scrape_email_from_page(url: str, professor_name: str = "") -> str | None:
    """
    Scrape email from a page. Tries mailto links first, then plain text.
    If professor_name is given, prefers emails that contain part of their name.
    """
    if not url:
        return None

    # Extract last name for loose matching
    last_name = professor_name.strip().split()[-1].lower() if professor_name else ""

    try:
        time.sleep(0.5)
        resp = requests.get(url, headers=HEADERS, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        candidates = []

        # Collect mailto links
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("mailto:"):
                email = href[7:].split("?")[0].strip()
                if EMAIL_RE.match(email) and not any(j in email.lower() for j in JUNK_EMAILS):
                    candidates.append(email)

        # Collect plain text .edu / .ac. addresses
        for match in EMAIL_RE.findall(resp.text):
            if any(d in match for d in [".edu", ".ac."]):
                if not any(j in match.lower() for j in JUNK_EMAILS):
                    candidates.append(match)

        if not candidates:
            return None

        if professor_name:
            parts = professor_name.strip().split()
            first_initial = parts[0][0].lower() if parts else ""
            last = parts[-1].lower() if parts else ""

            # Tier 1: last name + first initial in local part (e.g. jcaverlee, caverlee_j)
            tier1 = [e for e in candidates
                     if last in e.lower().split("@")[0]
                     and first_initial in e.lower().split("@")[0]]
            if tier1:
                return tier1[0]

            # Tier 2: last name in local part, but only from a .edu domain
            # and NOT matching another first name (e.g. reject luke.caverlee for James)
            first = parts[0].lower()
            tier2 = []
            for e in candidates:
                local = e.lower().split("@")[0]
                if last not in local:
                    continue
                # Reject if another first name is clearly present in the local part
                # e.g. "luke.caverlee" — "luke" != "james" first name
                local_names = re.split(r"[.\-_]", local)
                has_wrong_first = any(
                    n != last and n != first_initial and len(n) > 1 and n != first[:len(n)]
                    for n in local_names
                )
                if not has_wrong_first:
                    tier2.append(e)
            if tier2:
                return tier2[0]

            # Tier 3: single email on page with no name match — only trust if one result
            if len(candidates) == 1:
                return candidates[0]

            return None

        # No professor name given — only return if exactly one candidate
        if len(candidates) == 1:
            return candidates[0]

        return None

    except Exception:
        pass
    return None


def _rank_url(url: str) -> int:
    """
    Score a URL by how likely it is to be the professor's own faculty page.
    Lower score = higher priority.
    """
    domain = urlparse(url).netloc.lower()
    path = urlparse(url).path.lower()

    # Best: official university faculty/people/profile page
    if domain.endswith(".edu"):
        if any(kw in path for kw in ["faculty", "people", "profile", "staff", "directory", "~"]):
            return 0
        return 1  # .edu page but not obviously a profile

    # Good: personal academic site (github.io, personal domain)
    if "github.io" in domain:
        return 2

    # Acceptable: any other non-skip domain
    return 3


def _ddg_search(professor_name: str, university_name: str) -> list[str]:
    """
    Search via ddgs and return candidate URLs ranked by usefulness.
    Skips known useless domains entirely.
    """
    try:
        from ddgs import DDGS
    except ImportError:
        raise RuntimeError("ddgs not installed. Run: pip install ddgs")

    query = f"{professor_name} {university_name} faculty"
    results = []

    try:
        with DDGS() as ddgs:
            hits = list(ddgs.text(query, max_results=10))
        for r in hits:
            url = r.get("href", "")
            if not url.startswith("http"):
                continue
            if _is_skippable(url):
                continue
            results.append(url)
    except Exception:
        pass

    # Sort by rank score so we try the most promising pages first
    results.sort(key=_rank_url)
    return results[:5]


def find_email(
    professor_name: str,
    university_name: str,
    homepage_url: str = "",
) -> dict:
    """
    Find the professor's email using real online sources only.
    Never constructs or guesses an address.

    Args:
        professor_name:  Full name e.g. "James Caverlee"
        university_name: e.g. "Texas A&M University"
        homepage_url:    Direct URL from scrape_faculty (optional but preferred).

    Returns:
        {
          "email": str | null,
          "status": "verified" | "not_found",
          "strategy": str,
          "source_url": str | null,
          "tip": str | null
        }
    """
    # Strategy 1: scrape provided homepage directly
    if homepage_url and not _is_skippable(homepage_url):
        email = _scrape_email_from_page(homepage_url, professor_name)
        if email:
            return {
                "email": email,
                "status": "verified",
                "strategy": "homepage_scrape",
                "source_url": homepage_url,
                "tip": None,
            }

    # Strategy 2: DDG search -> ranked pages -> scrape each
    candidate_urls = _ddg_search(professor_name, university_name)
    best_url = candidate_urls[0] if candidate_urls else None

    for url in candidate_urls:
        email = _scrape_email_from_page(url, professor_name)
        if email:
            return {
                "email": email,
                "status": "verified",
                "strategy": "search_then_scrape",
                "source_url": url,
                "tip": None,
            }

    # Nothing found
    return {
        "email": None,
        "status": "not_found",
        "strategy": "all_failed",
        "source_url": best_url,
        "tip": (
            f"Check manually: {best_url}"
            if best_url else
            "Search Google for their name + university to find their faculty page."
        ),
    }