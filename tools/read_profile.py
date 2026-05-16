"""
Reads resume (PDF or JSON), LinkedIn PDF export, and freeform project notes.
Returns raw text concatenated for profile analysis.
"""

import json
import os
import re


def _extract_pdf_text(path: str) -> str:
    """Extract text from PDF using pdfminer if available, else pypdf."""
    try:
        from pdfminer.high_level import extract_text
        return extract_text(path)
    except ImportError:
        pass
    try:
        import pypdf
        reader = pypdf.PdfReader(path)
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except ImportError:
        pass
    raise RuntimeError(
        "No PDF library found. Install pdfminer.six or pypdf:\n"
        "  pip install pdfminer.six"
    )


def read_profile(
    resume_path: str | None = None,
    linkedin_path: str | None = None,
    extra_notes: str | None = None,
) -> dict:
    """
    Read all profile sources and return combined raw text plus source list.

    Args:
        resume_path:   Absolute path to resume PDF or JSON.
        linkedin_path: Absolute path to LinkedIn PDF export (optional).
        extra_notes:   Freeform text of extra project descriptions (optional).

    Returns:
        {
          "sources": [...],
          "combined_text": "...",
          "char_count": N
        }
    """
    parts: list[str] = []
    sources: list[str] = []

    if resume_path:
        if not os.path.exists(resume_path):
            raise FileNotFoundError(f"Resume not found: {resume_path}")
        ext = os.path.splitext(resume_path)[1].lower()
        if ext == ".pdf":
            text = _extract_pdf_text(resume_path)
        elif ext == ".json":
            with open(resume_path) as f:
                data = json.load(f)
            text = json.dumps(data, indent=2)
        elif ext in (".txt", ".md"):
            with open(resume_path) as f:
                text = f.read()
        else:
            raise ValueError(f"Unsupported resume format: {ext}")
        parts.append(f"=== RESUME ===\n{text}")
        sources.append(f"resume:{os.path.basename(resume_path)}")

    if linkedin_path:
        if not os.path.exists(linkedin_path):
            raise FileNotFoundError(f"LinkedIn export not found: {linkedin_path}")
        text = _extract_pdf_text(linkedin_path)
        parts.append(f"=== LINKEDIN ===\n{text}")
        sources.append(f"linkedin:{os.path.basename(linkedin_path)}")

    if extra_notes and extra_notes.strip():
        parts.append(f"=== EXTRA NOTES ===\n{extra_notes.strip()}")
        sources.append("extra_notes")

    if not parts:
        raise ValueError("No profile sources provided.")

    combined = "\n\n".join(parts)
    # Collapse runs of blank lines
    combined = re.sub(r"\n{3,}", "\n\n", combined)

    return {
        "sources": sources,
        "combined_text": combined,
        "char_count": len(combined),
    }
