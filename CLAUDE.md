# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Environment

All Python work uses the local venv. Always prefix Python commands with `.venv/bin/python` or `.venv/bin/pip`.

```bash
# First-time setup (creates venv, installs deps, scaffolds data/, prints Claude Desktop config)
bash setup.sh

# Install / sync dependencies manually
.venv/bin/pip install -r requirements.txt

# Run the MCP server directly (for testing outside Claude Desktop)
.venv/bin/python mcp_server.py

# Run the standalone CLI (requires ANTHROPIC_API_KEY)
ANTHROPIC_API_KEY=sk-ant-... .venv/bin/python cli.py

# Smoke-test all tool imports
.venv/bin/python -c "
import sys; sys.path.insert(0, '.')
from tools.read_profile import read_profile
from tools.list_universities import list_universities
from tools.scrape_faculty import scrape_faculty
from tools.find_email import find_email
from tools.send_email import generate_approval_id, send_email
print('OK')
"

# Smoke-test faculty discovery
.venv/bin/python -c "
from tools.scrape_faculty import scrape_faculty
results = scrape_faculty('Carnegie Mellon', None, ['machine learning', 'robotics'])
print(len(results), 'faculty found')
if results: print(results[0]['name'], '|', results[0]['pillar_score'])
"

# Clear stale faculty cache after scraper changes
rm -rf data/faculty_cache/
rm -f data/csrankings_cache.csv
```

There is no test suite and no linter configured. The project has no build step.

## Sensitive files — do not commit

`data/gmail_credentials.json` and `data/gmail_token.json` are OAuth2 secrets. `data/pending_approvals.json` contains draft email text. None of these exist in the repo by default and none should be committed.

## Architecture

This is an **academic cold-email outreach agent** that helps a user email research professors. It has two runtime modes that share the same tool modules:

- **`mcp_server.py`** — MCP server for Claude Desktop (stdio transport). Registers 11 tools and 4 resources. Claude Desktop drives the full workflow.
- **`cli.py`** — Standalone CLI using the Anthropic API directly. Implements the same tool dispatcher as `mcp_server.py`. Run with `ANTHROPIC_API_KEY` set.

**Request flow:**
```
[Claude Desktop or cli.py] → call_tool() dispatcher → tools/<module>.py → data/*.json
```

The `SYSTEM_PROMPT` constant in `mcp_server.py` encodes the full 6-stage workflow. `cli.py` reads it directly from `mcp_server.py` at runtime (`split('SYSTEM_PROMPT = """')`), so the two modes stay in sync automatically.

### Tool modules

| Module | Owns |
|---|---|
| `tools/read_profile.py` | PDF/JSON/TXT parsing via `pdfminer.six` or `pypdf` |
| `tools/list_universities.py` | QS Wikipedia scraper; in-process rankings cache (1 h TTL); `uni_queue.json` |
| `tools/scrape_faculty.py` | CSRankings CSV (CS) + Semantic Scholar API (all fields) + scholarly (Google Scholar publications); `data/faculty_cache/<uni>/` (30-day file TTL); broad keyword filter → pillar score. `discover_dept_urls.py` has been removed. |
| `tools/find_email.py` | 3-strategy cascade: homepage scrape → DDG search → pattern heuristic |
| `tools/send_email.py` | Gmail OAuth2 (token at `data/gmail_token.json`); `pending_approvals.json` for durable approval storage; `sent_log.json` append-only log |

### The 6-stage workflow (encoded in SYSTEM_PROMPT)

1. **Profile ingestion** — `read_profile` parses the resume/LinkedIn PDF.
2. **Profile report + context rules** — Claude derives research pillars and saves two files: `profile_report.json` (pillars + pitch) and `profile_context_rules.json` (exclude/emphasize lists + `search_keywords`). Both are saved together via `save_profile_report` + `save_profile_context_rules`.
3. *(implicit)* **University queue** — `list_universities` + `add_to_queue` populates `uni_queue.json`.
4. **Faculty discovery** — `scrape_faculty(uni_name, dept_url=None, search_keywords)`. No URL confirmation step; faculty come from CSRankings CSV and Semantic Scholar directly.
5. **Email drafting** — per professor: `find_email` → draft → `generate_approval_id` → `send_email`.
6. **Loop** — `mark_university_complete`, move to next university.

### Faculty data sources (in priority order)

1. CSRankings CSV (`data/csrankings_cache.csv`, 7-day TTL) — CS faculty only, includes Google Scholar ID for direct scholarly lookup.
2. scholarly Python library — used when Scholar ID is available from CSRankings. Always `time.sleep(2)` between `scholarly.fill()` calls.
3. Semantic Scholar API (`api.semanticscholar.org/graph/v1`) — all fields, no API key, 1 req/sec. Used as fallback when CSRankings returns nothing.

`.edu` page scraping is no longer used for faculty discovery. `discover_dept_urls.py` has been deleted. `dept_url_seeds.json` is deprecated and no longer read or written.

### search_keywords cross-file flow

```
Stage 2 upload → profile_context_rules.json["search_keywords"]
                         ↓
        mcp_server.call_tool("scrape_faculty")
          loads search_keywords from RULES_FILE at call time
                         ↓
        scrape_faculty(..., search_keywords=...)
                         ↓
        _broad_filter(faculty_list, search_keywords)
          pass-through if list is empty (no filtering)
```

`search_keywords` is derived entirely from the user's resume — never hardcoded. If the filter is too aggressive, regenerate the profile report with more specific pillar descriptions.

### Approval gate

`send_email` is intentionally two-step. `generate_approval_id()` stores a draft in `data/pending_approvals.json` and returns a single-use token. `send_email(approval_id)` pops the token, checks `sent_log.json` for duplicates, then calls Gmail. `pending_approvals.json` survives process restarts. `override_duplicate_send` exists but must only be called after explicit user confirmation.

### Faculty cache structure

```
data/faculty_cache/<university_name_sanitised>/
    faculty_raw.json      # all discovered entries (mtime = cache age, 30-day TTL)
    faculty_matched.json  # filtered + scored shortlist (top 20)
```

Delete a university's folder to force fresh discovery.

### Adding a new university email pattern

Edit `UNI_EMAIL_PATTERNS` in `tools/find_email.py`. Keys are domain strings (e.g. `"usc.edu"`), values are lists of format-string templates using `{first}`, `{last}`, `{f}` (first initial), `{l}` (last initial). The first pattern in the list is used for heuristic construction.

### MCP registration

Every new tool requires three parallel edits: `types.Tool(...)` entry in `list_tools()`, branch in `call_tool()` dispatcher, and the import — all in `mcp_server.py`. The same three edits are also needed in `cli.py` (TOOLS list + `dispatch_tool()`). Resources are registered separately in `list_resources()` / `read_resource()`.
