"""Find and fill the fields of a job application form (any site, any frame).

Pure-ish helpers around Playwright's sync API: collect fields with one JS call per frame,
classify each by its label / name / placeholder, fill only empty fields, never tick consent
boxes or answer screening questions on your behalf.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

_COLLECT_JS = r"""
() => {
  const out = [];
  const els = [...document.querySelectorAll('input, textarea, select')];
  els.forEach((el, i) => {
    const type = (el.type || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) return;
    const r = el.getBoundingClientRect(), st = getComputedStyle(el);
    const visible = (r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none');
    if (!visible && type !== 'file') return;          // file inputs are often visually hidden
    if (el.disabled || el.readOnly) return;
    let label = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label = l.innerText; }
    if (!label) { const l = el.closest('label'); if (l) label = l.innerText; }
    if (!label) {
      const by = el.getAttribute('aria-labelledby');
      if (by) label = by.split(/\s+/).map(id => (document.getElementById(id) || {}).innerText || '').join(' ');
    }
    if (!label) {
      const box = el.closest('div, li, fieldset, td, p');
      if (box) { const t = box.querySelector('label, legend, .label, span, strong'); if (t && t !== el) label = t.innerText; }
    }
    el.setAttribute('data-cvp', String(i));
    out.push({
      idx: i, tag: el.tagName.toLowerCase(), type,
      name: el.name || '', id: el.id || '', placeholder: el.placeholder || '',
      aria: el.getAttribute('aria-label') || '', label: (label || '').replace(/\s+/g, ' ').trim().slice(0, 200),
      required: !!(el.required || el.getAttribute('aria-required') === 'true'),
      empty: type === 'file' ? el.files.length === 0
             : (type === 'checkbox' || type === 'radio') ? !el.checked : !el.value,
      accept: el.accept || '',
      options: el.tagName === 'SELECT' ? [...el.options].map(o => o.text.trim()).slice(0, 80) : [],
    });
  });
  return out;
}
"""

# (key, pattern on the field's description). Order matters: first match wins.
_RULES: list[tuple[str, str]] = [
    ("cover_letter_file", r"cover.?letter.*(upload|attach|file)|(upload|attach).*cover.?letter"),
    ("cv_file", r"resume|r[ée]sum[ée]|\bcv\b|curriculum|attach|upload"),
    ("first_name", r"first.?name|given.?name|forename|\bfname\b|firstname"),
    ("last_name", r"last.?name|surname|family.?name|\blname\b|lastname"),
    ("middle_name", r"middle.?name"),
    ("email", r"e-?mail"),
    ("phone", r"phone|mobile|cell|contact.?(no|number)|telephone|\btel\b"),
    ("full_name", r"full.?name|^name$|^your name|\bname\b"),
    ("linkedin", r"linked.?in"),
    ("github", r"github"),
    ("website", r"portfolio|website|personal.?(site|url)|\burl\b"),
    ("city", r"\bcity\b|town|suburb|current.?location|^location|where.*(based|live)"),
    ("province", r"province|state|region"),
    ("country", r"country"),
    ("notice_period", r"notice.?period|availability|start.?date|when can you start"),
    ("highest_qualification", r"highest.?qualification|education.?level|qualification"),
    ("cover_letter", r"cover.?letter|motivation|why.*(you|interested|apply)|message|additional.?info|about.?yourself|summary"),
]


@dataclass
class FillReport:
    filled: list[str] = field(default_factory=list)          # labels we filled
    missing_required: list[str] = field(default_factory=list)  # required fields left for you
    cv_attached: bool = False
    fields_seen: int = 0


def describe(f: dict) -> str:
    return " ".join(str(f.get(k, "")) for k in ("label", "aria", "placeholder", "name", "id")).lower()


def classify(f: dict) -> str | None:
    """Which applicant value belongs in this field (None = leave it for the user)."""
    t = f["type"]
    if t in ("checkbox", "radio", "password", "date", "number", "range", "color"):
        return None  # consent boxes, yes/no screening questions: yours to answer
    text = describe(f)
    if t == "file":
        if re.search(_RULES[0][1], text):
            return "cover_letter_file"
        return "cv_file"  # most single-file forms want the CV
    if t == "email":
        return "email"
    if t == "tel":
        return "phone"
    for key, pattern in _RULES[2:]:
        if key == "cover_letter" and f["tag"] != "textarea":
            continue
        if re.search(pattern, text):
            return key
    return None


def collect_fields(frame) -> list[dict]:
    try:
        return frame.evaluate(_COLLECT_JS)
    except Exception as exc:  # noqa: BLE001 - detached / cross-origin frame
        log.debug("collect failed in frame %s: %s", getattr(frame, "url", "?"), exc)
        return []


def _choose_option(options: list[str], wanted: str) -> str | None:
    w = wanted.lower()
    for o in options:
        if o.lower() == w:
            return o
    for o in options:
        if w in o.lower() or (o and o.lower() in w and len(o) > 3):
            return o
    return None


def fill_frame(frame, values: dict, cv_path: str | None, report: FillReport) -> None:
    for f in collect_fields(frame):
        report.fields_seen += 1
        label = f["label"] or f["placeholder"] or f["name"] or f["id"] or f["type"]
        key = classify(f)
        if not f["empty"] or key is None or key == "cover_letter_file":
            if f["required"] and f["empty"] and key != "cover_letter_file":
                report.missing_required.append(label)
            continue
        loc = frame.locator(f'[data-cvp="{f["idx"]}"]').first
        try:
            if key == "cv_file":
                if not cv_path or report.cv_attached:
                    continue
                loc.set_input_files(cv_path)
                report.cv_attached = True
            elif f["tag"] == "select":
                option = _choose_option(f["options"], str(values.get(key, "")))
                if not option:
                    if f["required"]:
                        report.missing_required.append(label)
                    continue
                loc.select_option(label=option)
            else:
                value = values.get(key)
                if not value:
                    continue
                loc.fill(str(value))
            report.filled.append(f"{label} → {key}")
        except Exception as exc:  # noqa: BLE001 - one stubborn field shouldn't stop the rest
            log.info("could not fill %r: %s", label, exc)
            if f["required"]:
                report.missing_required.append(label)


def fill_page(page, values: dict, cv_path: str | None) -> FillReport:
    report = FillReport()
    for frame in page.frames:
        fill_frame(frame, values, cv_path, report)
    return report


# ---- page state ----------------------------------------------------------------------
_CAPTCHA_JS = r"""
() => !!(document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]')
        || /verify (that )?you are (a )?human|i'?m not a robot/i.test(document.body ? document.body.innerText.slice(0, 20000) : ''))
"""
_LOGIN_JS = r"""
() => [...document.querySelectorAll('input[type=password]')].some(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
"""


def _any_frame(page, js: str) -> bool:
    for frame in page.frames:
        try:
            if frame.evaluate(js):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def has_captcha(page) -> bool:
    return _any_frame(page, _CAPTCHA_JS)


def needs_login(page) -> bool:
    return _any_frame(page, _LOGIN_JS)


def has_application_form(page) -> bool:
    """A form worth filling: a file upload, or an email field plus at least one name/phone field."""
    for frame in page.frames:
        fields = collect_fields(frame)
        kinds = {classify(f) for f in fields}
        if "cv_file" in kinds or ("email" in kinds and kinds & {"first_name", "full_name", "phone", "last_name"}):
            return True
    return False


APPLY_BUTTON = re.compile(r"^\s*(apply( now| online| for (this|the) (job|position|role|vacancy))?|quick apply|easy apply|"
                          r"i'?m interested|apply here|start application)\s*[»>→]?\s*$", re.I)
SUBMIT_BUTTON = re.compile(r"^\s*(submit( application| my application)?|send( application)?|apply( now)?|"
                           r"complete application|finish)\s*$", re.I)
CONFIRMATION = re.compile(r"thank you for (your )?appl|application (has been )?(received|submitted|sent)|"
                          r"successfully (applied|submitted)|we('ve| have) received your application", re.I)


def find_button(page, pattern: re.Pattern):
    """First visible link/button (any frame) whose text matches."""
    for frame in page.frames:
        for role in ("button", "link"):
            try:
                loc = frame.get_by_role(role, name=pattern)
                for i in range(min(loc.count(), 5)):
                    item = loc.nth(i)
                    if item.is_visible():
                        return item
            except Exception:  # noqa: BLE001
                continue
    return None


def page_confirms_submission(page) -> bool:
    for frame in page.frames:
        try:
            if CONFIRMATION.search(frame.evaluate("() => document.body ? document.body.innerText.slice(0, 20000) : ''")):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False
