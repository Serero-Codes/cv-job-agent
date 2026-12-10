"""The ready-made CVs that Gemini chooses between.

Looks for PDFs in CV_DIR (default ``<repo>/cvs``), then ``pipeline/cvs`` (bundled into the
Lambda by build.ps1), then TEMPLATES_DIR. When no PDF exists anywhere, the Word files in
TEMPLATES_DIR are used instead: Gemini gets their text, and the chosen one is rendered to PDF
by the existing Node app as before.
"""
from __future__ import annotations

import html
import re
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pipeline.config import settings

PIPELINE_DIR = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class CvFile:
    filename: str
    path: Path

    @property
    def is_pdf(self) -> bool:
        return self.path.suffix.lower() == ".pdf"

    @property
    def label(self) -> str:
        """Readable track name, e.g. 'Cloud Engineering' from ..._CV_Cloud_Engineering.pdf."""
        stem = self.path.stem
        tail = stem.split("_CV_", 1)[-1] if "_CV_" in stem else stem
        return tail.replace("_", " ").replace("-", " ").strip()

    def read_bytes(self) -> bytes:
        return self.path.read_bytes()

    def text(self) -> str:
        """Plain text, used only for Word files (Gemini reads PDFs directly)."""
        return docx_text(self.path) if self.path.suffix.lower() == ".docx" else ""


def _dirs() -> list[Path]:
    return [Path(settings.CV_DIR), PIPELINE_DIR / "cvs", Path(settings.TEMPLATES_DIR)]


@lru_cache(maxsize=1)
def list_cvs() -> tuple[CvFile, ...]:
    for d in _dirs():
        pdfs = sorted(d.glob("*.pdf")) if d.is_dir() else []
        if pdfs:
            return tuple(CvFile(p.name, p) for p in pdfs)
    tdir = Path(settings.TEMPLATES_DIR)
    docx = sorted(p for p in tdir.glob("*.docx") if not p.name.startswith("~$")) if tdir.is_dir() else []
    return tuple(CvFile(p.name, p) for p in docx)


def get_cv(filename: str) -> CvFile | None:
    return next((c for c in list_cvs() if c.filename == filename), None)


def docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml").decode("utf-8")
    paras = []
    for p in re.findall(r"<w:p[ >][\s\S]*?</w:p>", xml):
        text = "".join(html.unescape(t) for t in re.findall(r"<w:t[^>]*>([\s\S]*?)</w:t>", p))
        if text.strip():
            paras.append(text.strip())
    return "\n".join(paras)
