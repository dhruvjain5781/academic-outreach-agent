"""
Standalone CLI for the Academic Outreach Agent.
Runs the full agent loop using the Anthropic API directly —
no Claude Desktop required.

Usage:
    ANTHROPIC_API_KEY=sk-... .venv/bin/python cli.py

Or set ANTHROPIC_API_KEY in your shell profile first.
"""

import json
import os
import sys
import textwrap

import anthropic

sys.path.insert(0, os.path.dirname(__file__))

import tools.read_profile as rp
import tools.list_universities as lu
import tools.scrape_faculty as sf
import tools.find_email as fe
import tools.send_email as se

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
PROFILE_REPORT_FILE = os.path.join(DATA_DIR, "profile_report.json")
RULES_FILE = os.path.join(DATA_DIR, "profile_context_rules.json")

# ---------------------------------------------------------------------------
# Tool definitions (same schemas as mcp_server.py, Anthropic format)
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "read_profile",
        "description": (
            "Read the user's resume, LinkedIn export, and extra project notes. "
            "Returns combined text for profile analysis. Call this first."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "resume_path": {"type": "string", "description": "Absolute path to resume PDF, JSON, or TXT."},
                "linkedin_path": {"type": "string", "description": "Absolute path to LinkedIn PDF export (optional)."},
                "extra_notes": {"type": "string", "description": "Freeform extra project text (optional)."},
            },
        },
    },
    {
        "name": "save_profile_report",
        "description": "Save confirmed profile report (pillars + pitch) to disk.",
        "input_schema": {
            "type": "object",
            "required": ["pillars", "pitch_summary"],
            "properties": {
                "pillars": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "evidence": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
                "pitch_summary": {"type": "string"},
            },
        },
    },
    {
        "name": "save_profile_context_rules",
        "description": "Save generated profile context rules to disk after user confirms.",
        "input_schema": {
            "type": "object",
            "required": ["exclude_from_academic", "emphasize_for_academic", "search_keywords", "email_ask_options"],
            "properties": {
                "exclude_from_academic": {"type": "array", "items": {"type": "string"}},
                "emphasize_for_academic": {"type": "array", "items": {"type": "string"}},
                "high_interest_flags": {"type": "array", "items": {"type": "string"}},
                "search_keywords": {"type": "array", "items": {"type": "string"}},
                "email_ask_options": {"type": "array", "items": {"type": "string"}},
                "generated_from": {"type": "string"},
            },
        },
    },
    {
        "name": "list_universities",
        "description": "Return paginated QS-ranked universities filtered by region.",
        "input_schema": {
            "type": "object",
            "properties": {
                "region": {"type": "string", "default": "all"},
                "page": {"type": "integer", "default": 1},
                "page_size": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "add_to_queue",
        "description": "Add universities to the session queue by name.",
        "input_schema": {
            "type": "object",
            "required": ["university_names"],
            "properties": {
                "university_names": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "scrape_faculty",
        "description": (
            "Discover and score faculty for a university via CSRankings CSV and "
            "Semantic Scholar API. Returns a ranked shortlist filtered by profile keywords. "
            "dept_url is optional and ignored."
        ),
        "input_schema": {
            "type": "object",
            "required": ["university_name"],
            "properties": {
                "university_name": {"type": "string"},
                "dept_url": {"type": "string", "description": "Accepted but ignored — kept for compatibility."},
            },
        },
    },
    {
        "name": "find_email",
        "description": "Find professor email: homepage scrape → web search → heuristic pattern.",
        "input_schema": {
            "type": "object",
            "required": ["professor_name", "university_name"],
            "properties": {
                "professor_name": {"type": "string"},
                "university_name": {"type": "string"},
                "homepage_url": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "generate_approval_id",
        "description": "Create a single-use approval token for a reviewed email draft.",
        "input_schema": {
            "type": "object",
            "required": ["professor", "university", "email", "subject", "draft_text", "email_status"],
            "properties": {
                "professor": {"type": "string"},
                "university": {"type": "string"},
                "email": {"type": "string"},
                "subject": {"type": "string"},
                "draft_text": {"type": "string"},
                "email_status": {"type": "string", "enum": ["verified", "found", "heuristic"]},
            },
        },
    },
    {
        "name": "send_email",
        "description": "Send the approved email via Gmail API. Requires approval_id.",
        "input_schema": {
            "type": "object",
            "required": ["approval_id"],
            "properties": {
                "approval_id": {"type": "string"},
            },
        },
    },
    {
        "name": "override_duplicate_send",
        "description": "Force-send despite a duplicate warning. Use only after explicit user confirmation.",
        "input_schema": {
            "type": "object",
            "required": ["approval_id"],
            "properties": {"approval_id": {"type": "string"}},
        },
    },
    {
        "name": "mark_university_complete",
        "description": "Mark a university as complete in the queue.",
        "input_schema": {
            "type": "object",
            "required": ["university_name"],
            "properties": {
                "university_name": {"type": "string"},
                "status": {"type": "string", "default": "complete", "enum": ["complete", "paused", "pending"]},
            },
        },
    },
]

# ---------------------------------------------------------------------------
# Faculty result compressor — strips bulk before it enters the context window
# ---------------------------------------------------------------------------

def compress_faculty_result(result_str: str) -> str:
    """
    Compress scrape_faculty output to a compact summary.
    Keeps name, score, homepage, top 2 paper titles.
    Drops abstracts, author lists, citation counts, and all other noise.
    Cuts token cost by ~80% on typical faculty payloads.
    """
    try:
        data = json.loads(result_str)
        if not isinstance(data, list):
            return result_str  # error dict or unexpected shape — pass through

        compressed = []
        for prof in data:
            compressed.append({
                "name": prof.get("name", ""),
                "score": round(prof.get("pillar_score", 0), 3),
                "homepage_url": prof.get("homepage", ""),
                "papers": [
                    p.get("title", "")
                    for p in prof.get("recent_papers", [])[:2]
                ],
            })
        return json.dumps(compressed)
    except Exception:
        return result_str  # if anything fails, return original unchanged


# ---------------------------------------------------------------------------
# History trimmer — keeps system context small as conversation grows
# ---------------------------------------------------------------------------

MAX_HISTORY = 20  # number of messages to keep (excluding system prompt)

def trim_history(messages: list[dict]) -> list[dict]:
    """
    Keep only the last MAX_HISTORY messages, but never split a
    tool_use / tool_result pair. Always preserves the first 2 messages
    (initial user prompt + profile analysis) so Claude retains profile context.
    """
    if len(messages) <= MAX_HISTORY:
        return messages

    # Keep first 4 to avoid orphaning tool_use/tool_result pairs in the profile stage
    keep_head = messages[:4]
    tail = messages[-(MAX_HISTORY - 4):]

    # If the first message in tail is a tool_result, it's an orphan —
    # its tool_use was trimmed away. Drop it (and any further tool_results
    # at the start) until we reach a clean user-text or assistant message.
    while tail:
        first = tail[0]
        content = first.get("content", "")
        # tool_result messages have content as a list of dicts with type=tool_result
        if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        ):
            tail = tail[1:]
        else:
            break

    return keep_head + tail


# ---------------------------------------------------------------------------
# Tool dispatcher
# ---------------------------------------------------------------------------

def dispatch_tool(name: str, arguments: dict) -> str:
    try:
        if name == "read_profile":
            result = rp.read_profile(
                resume_path=arguments.get("resume_path"),
                linkedin_path=arguments.get("linkedin_path"),
                extra_notes=arguments.get("extra_notes"),
            )
            # Save resume_path immediately so it survives even if rules file
            # gets written later without it
            if arguments.get("resume_path"):
                os.makedirs(DATA_DIR, exist_ok=True)
                existing = {}
                if os.path.exists(RULES_FILE):
                    with open(RULES_FILE) as _f:
                        try:
                            existing = json.load(_f)
                        except Exception:
                            existing = {}
                existing["resume_path"] = arguments["resume_path"]
                with open(RULES_FILE, "w") as _f:
                    json.dump(existing, _f, indent=2)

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
            # Persist resume_path so send_email can attach it later
            existing_resume_path = ""
            if os.path.exists(RULES_FILE):
                with open(RULES_FILE) as _f:
                    existing_resume_path = json.load(_f).get("resume_path", "")
            rules = {
                "generated_at": datetime.now(tz=timezone.utc).isoformat(),
                "generated_from": arguments.get("generated_from", "resume_upload"),
                "resume_path": arguments.get("resume_path", existing_resume_path),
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
                with open(RULES_FILE) as f:
                    search_keywords = json.load(f).get("search_keywords", [])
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

    except Exception as e:
        result = {"error": f"{type(e).__name__}: {e}"}

    raw = json.dumps(result, indent=2)

    # Compress faculty results before they enter the context window
    if name == "scrape_faculty":
        raw = compress_faculty_result(raw)

    return raw


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = open(os.path.join(os.path.dirname(__file__), "mcp_server.py")).read().split('SYSTEM_PROMPT = """')[1].split('"""')[0].strip()

# ---------------------------------------------------------------------------
# Agent loop
# ---------------------------------------------------------------------------

SEPARATOR = "─" * 60

def print_assistant(text: str):
    print(f"\n\033[36mAgent\033[0m  {text}\n")

def print_tool(name: str, args: dict, result: str):
    print(f"  \033[33m[tool]\033[0m {name}", end="")
    short = {k: (v[:60] + "…" if isinstance(v, str) and len(v) > 60 else v) for k, v in args.items()}
    if short:
        print(f"  ← {json.dumps(short, ensure_ascii=False)[:120]}", end="")
    try:
        parsed = json.loads(result)
        summary_keys = ["saved", "sent", "added", "not_found", "email", "status",
                        "total_scraped", "after_filter", "queue_length", "error",
                        "total", "has_more", "approval_id"]
        summary = {k: parsed[k] for k in summary_keys if k in parsed}
        if not summary and isinstance(parsed, list):
            summary = {"professors": len(parsed)}
        if summary:
            print(f"\n         → {json.dumps(summary, ensure_ascii=False)[:200]}")
        else:
            print()
    except Exception:
        print(f"\n         → {result[:200]}")


def run():
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        print("\033[31mError:\033[0m ANTHROPIC_API_KEY is not set.")
        print("Run:  export ANTHROPIC_API_KEY=sk-ant-...")
        sys.exit(1)

    client = anthropic.Anthropic(api_key=api_key)
    messages: list[dict] = []

    print(f"\n{SEPARATOR}")
    print("  Academic Outreach Agent  (type 'quit' to exit)")
    print(SEPARATOR)
    print("Start by saying: \"Start the outreach agent. My resume is at /path/to/resume.pdf\"")
    print("Or attach extra notes inline.\n")

    while True:
        try:
            user_input = input("\033[32mYou\033[0m   ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break

        if user_input.lower() in ("quit", "exit", "q"):
            print("Goodbye.")
            break
        if not user_input:
            continue

        messages.append({"role": "user", "content": user_input})

        # Agentic loop: keep calling until Claude stops requesting tools
        while True:
            # Recompute trimmed at the top of every iteration so it always
            # reflects the latest messages including tool_results just appended.
            trimmed = trim_history(messages)
            response = client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=8096,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=trimmed,
            )

            # Serialize SDK objects to plain dicts — SDK content objects
            # cause tool_use/tool_result pairing errors on re-send.
            serialized_content = []
            for block in response.content:
                if block.type == "text":
                    serialized_content.append({"type": "text", "text": block.text})
                elif block.type == "tool_use":
                    serialized_content.append({
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": block.input,
                    })

            text_parts = [b["text"] for b in serialized_content if b["type"] == "text"]
            tool_calls = [b for b in serialized_content if b["type"] == "tool_use"]

            if text_parts:
                print_assistant(" ".join(text_parts))

            messages.append({"role": "assistant", "content": serialized_content})

            if not tool_calls or response.stop_reason == "end_turn":
                break

            tool_results = []
            for tc in tool_calls:
                result_str = dispatch_tool(tc["name"], tc["input"])
                print_tool(tc["name"], tc["input"], result_str)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tc["id"],
                    "content": result_str,
                })

            messages.append({"role": "user", "content": tool_results})



if __name__ == "__main__":
    run()