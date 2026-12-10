"""Gemini steps for scraped (text) job posts.

Mirrors the two "Gems" in server.js, but takes job text instead of a screenshot and adds
a fit score so weak matches are skipped before anything is drafted.
"""
from __future__ import annotations

import json
from functools import lru_cache

from pathlib import Path

from pipeline.config import settings
from pipeline.config.profile import load_profile
from pipeline.workers.cv_library import list_cvs

FALLBACK_SUBJECT = "Application for {role} - Serero Immanuel Mokwena"


class GeminiConfigError(RuntimeError):
    """The key is missing or rejected: a setup problem, retrying the job will not help."""


GEMINI_KEY_HELP = ("Gemini rejected the API key (GEMINI_API_KEY in .env). Create a new key at "
                   "https://aistudio.google.com/apikey, paste it into .env, then click Match CVs again.")
_CONFIG_MARKERS = ("API_KEY_INVALID", "API key not valid", "API key expired", "PERMISSION_DENIED",
                   "API_KEY_SERVICE_BLOCKED", "SERVICE_DISABLED")


def is_config_error(exc: BaseException) -> bool:
    return isinstance(exc, GeminiConfigError) or any(m in str(exc) for m in _CONFIG_MARKERS)


@lru_cache(maxsize=4)
def _client_for(key: str):
    from google import genai

    return genai.Client(api_key=key)


def _client():
    key = settings.current("GEMINI_API_KEY") or settings.GEMINI_API_KEY
    if not key:
        raise GeminiConfigError("GEMINI_API_KEY is not set in .env")
    return _client_for(key)


def _generate(system_instruction: str, prompt, schema: dict) -> dict:
    from google.genai import types

    resp = _client().models.generate_content(
        model=settings.GEMINI_MODEL,
        contents=prompt if isinstance(prompt, list) else [prompt],
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.4,
        ),
    )
    return json.loads(resp.text)


def _job_block(job: dict) -> str:
    fields = ["title", "company", "location", "employment_type", "salary", "posted", "url",
              "recipient_email", "description"]
    return "\n".join(f"{f}: {job.get(f) or ''}" for f in fields)


ANALYZE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "fitScore": {"type": "INTEGER", "description": "0-100 match between the chosen CV and the role"},
        "shouldApply": {"type": "BOOLEAN"},
        "fitReason": {"type": "STRING"},
        "selectedCvFile": {"type": "STRING"},
        "selectionReason": {"type": "STRING"},
        "cvScores": {
            "type": "ARRAY",
            "description": "One entry per attached CV",
            "items": {"type": "OBJECT",
                      "properties": {"file": {"type": "STRING"}, "score": {"type": "INTEGER"}},
                      "required": ["file", "score"]},
        },
        "experienceRequiredYears": {"type": "NUMBER",
                                    "description": "Minimum years of experience the posting asks for; 0 if none"},
        "roleTitle": {"type": "STRING"},
        "companyName": {"type": "STRING"},
        "location": {"type": "STRING"},
        "recipientEmail": {"type": "STRING"},
        "requiredSubjectLine": {"type": "STRING"},
        "requiredDocuments": {"type": "ARRAY", "items": {"type": "STRING"}},
        "matchedKeywords": {"type": "ARRAY", "items": {"type": "STRING"}},
        "missingKeywords": {"type": "ARRAY", "items": {"type": "STRING"}},
        "updatedProfessionalSummary": {"type": "STRING"},
    },
    "required": ["fitScore", "shouldApply", "fitReason", "selectedCvFile", "selectionReason", "cvScores",
                 "experienceRequiredYears", "roleTitle", "companyName", "recipientEmail",
                 "requiredSubjectLine", "requiredDocuments", "matchedKeywords", "missingKeywords",
                 "updatedProfessionalSummary"],
}


def _cv_parts() -> tuple[list, list[str]]:
    """The candidate's CVs as Gemini content parts: PDFs as files, Word files as text."""
    from google.genai import types

    cvs = list_cvs()
    if not cvs:
        raise RuntimeError(f"No CVs found in {settings.CV_DIR} or {settings.TEMPLATES_DIR}")
    focus = {Path(t["filename"]).stem: t.get("focus", "") for t in load_profile()["tracks"]}
    parts: list = []
    for i, cv in enumerate(cvs, 1):
        hint = focus.get(cv.path.stem, "")
        parts.append(f"CV {i} - file name: {cv.filename}" + (f" (intended for: {hint})" if hint else ""))
        if cv.is_pdf:
            parts.append(types.Part.from_bytes(data=cv.read_bytes(), mime_type="application/pdf"))
        else:
            parts.append(cv.text())
    return parts, [c.filename for c in cvs]


def analyze_job(job: dict) -> dict:
    profile = load_profile()
    cv_parts, filenames = _cv_parts()
    max_years = settings.MAX_EXPERIENCE_YEARS
    system = f"""
You are an expert Technical Recruiter matching job postings to Serero Immanuel Mokwena's ready-made CVs.

You receive one job posting followed by {len(filenames)} complete CVs (each labelled with its file name).

STRICT RULES:
1. Read every CV in full and compare each one with the posting's requirements (skills, tools, duties, qualifications).
   Give every CV a 0-100 score in "cvScores" and set "selectedCvFile" to the EXACT file name of the closest match.
   Explain the choice in "selectionReason" (1-2 sentences).
2. "fitScore" is the score of the selected CV. Be honest: a generic or thin posting cannot score above 70.
3. Set "experienceRequiredYears" to the minimum years of experience the posting asks for (0 if not stated or none required).
4. Set shouldApply=false if: the posting asks for more than {max_years:g} years of experience; the role is not
   junior / graduate / intern / entry level; it is outside software, cloud, data or IT; it requires a qualification
   or certification the candidate clearly lacks; or the posting is too thin to judge.
5. Extract role title, company name, location, recipient email (only if one is explicitly written in the posting,
   otherwise ""), required subject line / reference number (otherwise ""), and required documents.
6. "matchedKeywords": requirements the candidate actually meets. "missingKeywords": important requirements he lacks.
7. "updatedProfessionalSummary": a 3-4 sentence version of the selected CV's Professional Summary with matching
   skills woven in. Never claim a tool, language or certification that is not in the Master CV.

MASTER CV (ground truth for what the candidate has done):
{profile["masterCv"]}
"""
    contents = ["JOB POSTING (scraped text):\n" + _job_block(job), *cv_parts]
    result = _generate(system, contents, ANALYZE_SCHEMA)
    if result.get("selectedCvFile") not in filenames:
        # Model returned a near-miss name: take its highest-scored valid file, else the first CV
        scored = [s for s in result.get("cvScores") or [] if s.get("file") in filenames]
        result["selectedCvFile"] = max(scored, key=lambda s: s["score"])["file"] if scored else filenames[0]
    try:
        years = float(result.get("experienceRequiredYears") or 0)
    except (TypeError, ValueError):
        years = 0.0
    if years > max_years:
        result["shouldApply"] = False
        result["fitReason"] = f"Asks for {years:g} years of experience (limit {max_years:g}). " + (
            result.get("fitReason") or "")
    # Trust the scraped email over a model-guessed one
    if job.get("recipient_email"):
        result["recipientEmail"] = job["recipient_email"]
    return result


EMAIL_SCHEMA = {
    "type": "OBJECT",
    "properties": {"to": {"type": "STRING"}, "subject": {"type": "STRING"}, "body": {"type": "STRING"}},
    "required": ["to", "subject", "body"],
}

# Same rules as gem2SystemInstruction in server.js so pipeline emails read the same.
EMAIL_SYSTEM = """
You are an executive career communications specialist writing job application emails on behalf of Serero Immanuel Mokwena.

STRICT RULES:
1. Subject Line: If requiredSubjectLine is provided and non-empty, use it verbatim. Otherwise, ALWAYS use this exact format: "Application for [Role Title] - Serero Immanuel Mokwena".
2. Length: Keep the email body concise (120-160 words), direct, and professional. Never use cliches like "I hope this email finds you well."
3. Required Structure & Paragraph Spacing (ALWAYS separate every section with a blank line \\n\\n):
  - Greeting: "Dear Hiring Team," (or "Dear [Company Name] Recruitment Team," if company name is known).
  - Opening Paragraph: 1-2 sentences stating the exact role applied for and Serero's core qualification.
  - Alignment Paragraph: 2-3 sentences connecting Serero's relevant experience (TNG Solutions, UVU Africa/Capaciti, Kion Consulting) and projects directly to the job requirements.
  - Attached Documents: Briefly list the attached CV (and any other requested documents using "- " bullets).
  - Conclusion: 1-2 polite closing sentences confirming availability, inviting an interview, and thanking the reader.
  - Signature Block (separated by a blank line before "Kind regards,"):

Kind regards,

Serero Immanuel Mokwena
Johannesburg, Gauteng
Phone: (+27) 76 533 4475
Email: sereroemmanuel4@gmail.com
LinkedIn: linkedin.com/in/serero-mokwena | GitHub: github.com/Serero-Codes

4. Output plain text only for the email body (no Markdown). Separate every paragraph with \\n\\n.
"""


def write_email(job_details: dict, selected_cv: str, approved_summary: str) -> dict:
    # Refer to the attachment by a readable name, never the raw .docx/.pdf file name
    cv_name = "Serero Immanuel Mokwena CV (PDF)"
    details = {k: v for k, v in job_details.items() if k not in ("selectedCvFile", "cvScores", "selectionReason")}
    prompt = (f"Job Details: {json.dumps(details, ensure_ascii=False)}\n"
              f"Attached CV (refer to it exactly as): {cv_name}\nApproved CV Summary: {approved_summary}\n")
    draft = _generate(EMAIL_SYSTEM, prompt, EMAIL_SCHEMA)
    subject = (job_details.get("requiredSubjectLine") or "").strip() or FALLBACK_SUBJECT.format(
        role=job_details.get("roleTitle") or "the Position")
    draft["subject"] = subject  # same deterministic subject rule as server.js
    draft["to"] = job_details.get("recipientEmail") or draft.get("to", "")
    return draft
