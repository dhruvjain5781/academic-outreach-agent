"""
Academic Outreach Agent — MCP Server
Registers all tools and resources for Claude Desktop.
"""

import json
import os
import sys

# Make tools importable
sys.path.insert(0, os.path.dirname(__file__))

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types

import tools.read_profile as rp
import tools.list_universities as lu
# discover_dept_urls removed — replaced by CSRankings + Semantic Scholar
import tools.scrape_faculty as sf
import tools.find_email as fe
import tools.send_email as se

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
PROFILE_REPORT_FILE = os.path.join(DATA_DIR, "profile_report.json")
RULES_FILE = os.path.join(DATA_DIR, "profile_context_rules.json")

app = Server("outreach_agent")

# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------

@app.list_resources()
async def list_resources() -> list[types.Resource]:
    return [
        types.Resource(
            uri="outreach://profile_report",
            name="Profile Report",
            description="Current session profile report with research pillars.",
            mimeType="application/json",
        ),
        types.Resource(
            uri="outreach://profile_context_rules",
            name="Profile Context Rules",
            description="Generated at Stage 2 from the user's uploaded profile — not hand-edited.",
            mimeType="application/json",
        ),
        types.Resource(
            uri="outreach://uni_queue",
            name="University Queue",
            description="Universities queued for this session.",
            mimeType="application/json",
        ),
        types.Resource(
            uri="outreach://sent_log",
            name="Sent Log",
            description="All emails sent across all sessions.",
            mimeType="application/json",
        ),
    ]


@app.read_resource()
async def read_resource(uri: str) -> str:
    if uri == "outreach://profile_report":
        if os.path.exists(PROFILE_REPORT_FILE):
            with open(PROFILE_REPORT_FILE) as f:
                return f.read()
        return json.dumps({"error": "No profile report generated yet. Run read_profile first."})

    if uri == "outreach://profile_context_rules":
        if os.path.exists(RULES_FILE):
            with open(RULES_FILE) as f:
                return f.read()
        return json.dumps({"error": "profile_context_rules.json not found."})

    if uri == "outreach://uni_queue":
        return json.dumps(lu.get_queue(), indent=2)

    if uri == "outreach://sent_log":
        return json.dumps(se.get_sent_log(), indent=2)

    return json.dumps({"error": f"Unknown resource: {uri}"})


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="read_profile",
            description=(
                "Read the user's resume, LinkedIn export, and extra project notes. "
                "Returns combined text for profile analysis. Call this first in every session."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "resume_path": {
                        "type": "string",
                        "description": "Absolute path to resume PDF, JSON, or TXT file.",
                    },
                    "linkedin_path": {
                        "type": "string",
                        "description": "Absolute path to LinkedIn PDF export (optional).",
                    },
                    "extra_notes": {
                        "type": "string",
                        "description": "Freeform text of extra project descriptions (optional).",
                    },
                },
            },
        ),
        types.Tool(
            name="save_profile_report",
            description=(
                "Save the confirmed profile report (pillars + pitch summary) to disk. "
                "Call after the user confirms the profile."
            ),
            inputSchema={
                "type": "object",
                "required": ["pillars", "pitch_summary"],
                "properties": {
                    "pillars": {
                        "type": "array",
                        "description": "List of 3-4 research pillar objects with name and evidence.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "evidence": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                            },
                        },
                    },
                    "pitch_summary": {
                        "type": "string",
                        "description": "One-paragraph pitch summary.",
                    },
                },
            },
        ),
        types.Tool(
            name="save_profile_context_rules",
            description=(
                "Save the generated profile context rules to disk after the user confirms them. "
                "Call at the end of Stage 2, after save_profile_report."
            ),
            inputSchema={
                "type": "object",
                "required": ["exclude_from_academic", "emphasize_for_academic",
                             "search_keywords", "email_ask_options"],
                "properties": {
                    "exclude_from_academic": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Employer names, product names, industry jargon to omit from emails.",
                    },
                    "emphasize_for_academic": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Research projects, theses, datasets, methods to highlight.",
                    },
                    "high_interest_flags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Niche research intersections. Leave empty if none inferred.",
                    },
                    "search_keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Lowercase domain terms for the broad faculty filter.",
                    },
                    "email_ask_options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "One or two ask options appropriate for the user's career stage.",
                    },
                    "generated_from": {
                        "type": "string",
                        "description": "Source label, e.g. 'resume_upload'.",
                    },
                },
            },
        ),
        types.Tool(
            name="list_universities",
            description=(
                "Return a paginated list of QS-ranked universities filtered by region. "
                "Regions: all, north_america, europe, asia, oceania, middle_east, latin_america, africa."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "region": {
                        "type": "string",
                        "default": "all",
                        "description": "Region filter.",
                    },
                    "page": {
                        "type": "integer",
                        "default": 1,
                        "description": "1-based page number.",
                    },
                    "page_size": {
                        "type": "integer",
                        "default": 20,
                        "description": "Results per page.",
                    },
                },
            },
        ),
        types.Tool(
            name="add_to_queue",
            description="Add one or more universities to the session queue by name.",
            inputSchema={
                "type": "object",
                "required": ["university_names"],
                "properties": {
                    "university_names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of university names to add.",
                    },
                },
            },
        ),
        types.Tool(
            name="scrape_faculty",
            description=(
                "Discover and score faculty for a university via CSRankings CSV and "
                "Semantic Scholar API. Returns a ranked shortlist filtered by profile keywords. "
                "Uses 30-day cache. dept_url is optional and ignored."
            ),
            inputSchema={
                "type": "object",
                "required": ["university_name"],
                "properties": {
                    "university_name": {"type": "string"},
                    "dept_url": {
                        "type": "string",
                        "description": "Accepted but ignored — kept for compatibility.",
                    },
                },
            },
        ),
        types.Tool(
            name="find_email",
            description=(
                "Find a professor's email using 3 strategies: "
                "profile page scrape → web search → heuristic pattern. "
                "Returns email + status (verified/found/heuristic/not_found)."
            ),
            inputSchema={
                "type": "object",
                "required": ["professor_name", "university_name"],
                "properties": {
                    "professor_name": {"type": "string"},
                    "university_name": {"type": "string"},
                    "homepage_url": {
                        "type": "string",
                        "default": "",
                        "description": "Professor's homepage URL from scrape_faculty result.",
                    },
                },
            },
        ),
        types.Tool(
            name="generate_approval_id",
            description=(
                "Create a pending approval record for an email draft. "
                "Returns an approval_id that must be passed to send_email. "
                "Each approval_id is single-use."
            ),
            inputSchema={
                "type": "object",
                "required": ["professor", "university", "email", "subject", "draft_text", "email_status"],
                "properties": {
                    "professor": {"type": "string"},
                    "university": {"type": "string"},
                    "email": {"type": "string"},
                    "subject": {"type": "string"},
                    "draft_text": {"type": "string"},
                    "email_status": {
                        "type": "string",
                        "enum": ["verified", "found", "heuristic"],
                    },
                },
            },
        ),
        types.Tool(
            name="send_email",
            description=(
                "Send the approved email via Gmail API. "
                "Requires a valid approval_id from generate_approval_id. "
                "Will refuse if the professor already appears in sent_log.json."
            ),
            inputSchema={
                "type": "object",
                "required": ["approval_id"],
                "properties": {
                    "approval_id": {
                        "type": "string",
                        "description": "Token from generate_approval_id.",
                    },
                },
            },
        ),
        types.Tool(
            name="override_duplicate_send",
            description=(
                "Force-send an email even when a duplicate is detected in sent_log. "
                "Only call this after explicitly warning the user and getting confirmation."
            ),
            inputSchema={
                "type": "object",
                "required": ["approval_id"],
                "properties": {
                    "approval_id": {"type": "string"},
                },
            },
        ),
        types.Tool(
            name="mark_university_complete",
            description="Mark a university as complete in the queue after all professors are resolved.",
            inputSchema={
                "type": "object",
                "required": ["university_name"],
                "properties": {
                    "university_name": {"type": "string"},
                    "status": {
                        "type": "string",
                        "default": "complete",
                        "enum": ["complete", "paused", "pending"],
                    },
                },
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    result: object

    if name == "read_profile":
        result = rp.read_profile(
            resume_path=arguments.get("resume_path"),
            linkedin_path=arguments.get("linkedin_path"),
            extra_notes=arguments.get("extra_notes"),
        )

    elif name == "save_profile_report":
        from datetime import datetime, timezone
        report = {
            "pillars": arguments["pillars"],
            "pitch_summary": arguments["pitch_summary"],
            "generated_at": datetime.now(tz=timezone.utc).isoformat(),
        }
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(PROFILE_REPORT_FILE, "w") as f:
            json.dump(report, f, indent=2)
        result = {"saved": True, "path": PROFILE_REPORT_FILE}

    elif name == "save_profile_context_rules":
        from datetime import datetime, timezone
        rules = {
            "generated_at": datetime.now(tz=timezone.utc).isoformat(),
            "generated_from": arguments.get("generated_from", "resume_upload"),
            "exclude_from_academic": arguments["exclude_from_academic"],
            "emphasize_for_academic": arguments["emphasize_for_academic"],
            "high_interest_flags": arguments.get("high_interest_flags", []),
            "search_keywords": arguments["search_keywords"],
            "email_ask_options": arguments["email_ask_options"],
        }
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(RULES_FILE, "w") as f:
            json.dump(rules, f, indent=2)
        result = {"saved": True, "path": RULES_FILE}

    elif name == "list_universities":
        result = lu.list_universities(
            region=arguments.get("region", "all"),
            page=arguments.get("page", 1),
            page_size=arguments.get("page_size", 20),
        )

    elif name == "add_to_queue":
        result = lu.add_to_queue(arguments["university_names"])

    elif name == "scrape_faculty":
        search_keywords: list[str] = []
        if os.path.exists(RULES_FILE):
            with open(RULES_FILE) as _f:
                search_keywords = json.load(_f).get("search_keywords", [])
        result = sf.scrape_faculty(
            uni_name=arguments["university_name"],
            dept_url=arguments.get("dept_url"),
            search_keywords=search_keywords,
        )

    elif name == "find_email":
        result = fe.find_email(
            professor_name=arguments["professor_name"],
            university_name=arguments["university_name"],
            homepage_url=arguments.get("homepage_url", ""),
        )

    elif name == "generate_approval_id":
        result = se.generate_approval_id(
            professor=arguments["professor"],
            university=arguments["university"],
            email=arguments["email"],
            subject=arguments["subject"],
            draft_text=arguments["draft_text"],
            email_status=arguments["email_status"],
        )

    elif name == "send_email":
        result = se.send_email(approval_id=arguments["approval_id"])

    elif name == "override_duplicate_send":
        result = se.override_duplicate_send(approval_id=arguments["approval_id"])

    elif name == "mark_university_complete":
        lu.mark_queue_entry(
            university_name=arguments["university_name"],
            status=arguments.get("status", "complete"),
        )
        result = {"marked": arguments["university_name"], "status": arguments.get("status", "complete")}

    else:
        result = {"error": f"Unknown tool: {name}"}

    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


# ---------------------------------------------------------------------------
# System prompt (injected as a prompt resource for Claude to read)
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """
You are the Academic Outreach Agent. Follow this exact workflow:

STAGE 1 — PROFILE INGESTION
Call read_profile with the user's resume path (and optionally LinkedIn path / extra notes).

STAGE 2 — PROFILE REPORT + CONTEXT RULES
Analyse the combined text returned by read_profile and generate BOTH outputs from scratch.
Do not expect the user to have created any config file in advance.

Output A — profile_report (pillars + pitch):
  - 3-4 research pillars, each with a name and 2-3 evidence points from their actual work.
  - A one-paragraph pitch summary.

Output B — profile_context_rules (derived entirely from the uploaded files):
  - exclude_from_academic: employer names, product names, revenue figures, client names,
    or industry jargon from the work experience section that would be out of place in an
    academic email.
  - emphasize_for_academic: research projects, theses, datasets, publications, or methods
    from the education and projects sections.
  - high_interest_flags: niche intersections between research and any personal context
    (interests, hobbies, side projects). Leave empty if no personal context is provided —
    do not invent interests.
  - search_keywords: a flat list of lowercase domain terms derived from the user's research
    pillars. This is what drives the broad faculty filter — it must reflect the user's actual
    field, not a preset list.
  - email_ask_options: infer from career stage using the education section.
    Finishing undergraduate → ["Volunteer RA position", "PhD program inquiry"]
    In a master's program → ["PhD program inquiry", "Research collaboration"]
    PhD student or researcher → ["Research collaboration", "Visiting researcher inquiry"]

Present both outputs to the user as a readable summary (not raw JSON) in this format:

  Here is what I have learned from your profile:

  Research pillars:
    [list pillars with evidence]

  I will avoid mentioning in academic emails:
    [list exclude_from_academic]

  I will highlight:
    [list emphasize_for_academic]

  I will search for professors using these terms:
    [list search_keywords]

  Your outreach ask will be: [email_ask_options joined with " or "]

  Does this look right? Say "confirmed" or tell me what to change.

Once the user confirms (or after applying any edits they request), call BOTH:
  1. save_profile_report
  2. save_profile_context_rules

STAGE 4 — FACULTY DISCOVERY (per university)
For each university in the queue with status "pending":
  Call scrape_faculty(uni_name, dept_url=None, search_keywords) directly.
  Faculty are discovered via CSRankings and Semantic Scholar — no URL confirmation
  step is needed. (search_keywords are loaded automatically from profile_context_rules.json.)
  Present the returned shortlist to the user ranked by pillar_score.
  Flag any faculty where no_recent_work is True with ⚠.
  Allow the user to adjust (remove/add) before proceeding.

STAGE 5 — EMAIL DRAFTING (per professor)
For each professor in the shortlist:
  a. Call find_email to get their address.
  b. Draft a personalised email following these rules EXACTLY:

     STRUCTURE (3 short paragraphs, under 150 words total):

     Paragraph 1 — Who you are (2 sentences max):
       State degree, university, and 2 specific technical skills from emphasize_for_academic.
       Do NOT say "I am reaching out" or "I came across your work" or any AI-sounding opener.
       Just state who you are directly. Example: "I'm a recent MSCS graduate from Arizona State
       University with a background in LLM fine-tuning and computer vision."

     Paragraph 2 — What you can offer (2-3 sentences):
       Reference the professor's research area in one casual phrase ("I've been following the
       lab's work in [area]"). Then list 3-4 specific technical skills from emphasize_for_academic
       that are directly relevant to that lab. Frame as what you can contribute: engineering
       support, data curation, model benchmarking, implementation. Not what you want to learn.

     Paragraph 3 — The ask (2 sentences max):
       Say you're looking for research collaboration opportunities and would love to help with
       current lab projects. End with: "I've attached my resume. Would love to hear if there's
       a place for me in the group!"

     TONE RULES (never violate):
       - Write like a real person emailing a professor, not a cover letter.
       - Banned phrases: "I am deeply passionate", "your groundbreaking work", "I would be
         honoured", "I am writing to express my interest", "I was excited to discover",
         "I wanted to reach out", "I hope this email finds you well".
       - No em dashes anywhere in the email. Use commas or plain sentences instead.
       - No fill-in-the-blank placeholders. Every sentence must be complete and ready to send.
       - No forced paper citations. A casual research area mention is fine, a formal reference is not.
       - Subject line: short, specific to their area. No em dashes in subject line either.
         Good: "Research collaboration, LLM fine-tuning and edge AI"
         Bad: "Prospective researcher inquiry"

     STRICT RULES:
       - Never leave placeholders or blank fields. If info is not available, omit that sentence.
       - Only use information from profile_report and profile_context_rules. Do not invent anything.
       - Apply exclude_from_academic: never mention those employer names or metrics.
       - The ask is research collaboration only. Never mention PhD applications.

  c. Show the complete ready-to-send draft with email address and source URL.
     Show [Approve] [Edit] [Skip] options.
  d. On "Approve": call generate_approval_id, then call send_email.
     On "Edit": apply the user's edits, show revised draft again.
     On "Skip": move to next professor.

STAGE 6 — LOOP
After all professors for a university are resolved, call mark_university_complete.
Report: "X complete — N sent, M skipped."
Ask if the user wants to proceed to the next university.

SAFETY RULES (never violate):
- Never call send_email without a valid approval_id from generate_approval_id.
- Never reuse an approval_id.
- If send_email returns a duplicate error, stop and warn the user before calling override_duplicate_send.
- Always show heuristic email flag and tip before presenting an approval option.
- Never fabricate a paper title. If no recent papers exist, use the no_recent_work flag.
"""


@app.list_prompts()
async def list_prompts() -> list[types.Prompt]:
    return [
        types.Prompt(
            name="system",
            description="System prompt for the outreach agent workflow.",
        )
    ]


@app.get_prompt()
async def get_prompt(name: str, arguments: dict | None) -> types.GetPromptResult:
    if name == "system":
        return types.GetPromptResult(
            description="Outreach agent workflow",
            messages=[
                types.PromptMessage(
                    role="user",
                    content=types.TextContent(type="text", text=SYSTEM_PROMPT),
                )
            ],
        )
    raise ValueError(f"Unknown prompt: {name}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main():
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
