"""Snapshot MASTER_CV + CV_TRACKS (server.js) and the docx summaries (templates/) into
pipeline/config/profile.json so the serverless worker can run without the Node repo.

Re-run whenever you edit MASTER_CV, CV_TRACKS or a template's Professional Summary.

  python -m pipeline.scripts.export_profile
"""
from __future__ import annotations

import json

from pipeline.config.profile import PROFILE_JSON, build_profile


def main() -> int:
    profile = build_profile()
    PROFILE_JSON.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
    missing = [t["filename"] for t in profile["tracks"] if not t.get("currentSummary")]
    print(f"Wrote {PROFILE_JSON} with {len(profile['tracks'])} tracks")
    if missing:
        print("WARNING: no summary extracted for:", ", ".join(missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
