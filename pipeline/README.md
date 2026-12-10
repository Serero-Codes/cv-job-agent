# Decoupled scraping + application pipeline

A standalone Python pipeline that sits **beside** the existing Node app (`server.js`, `dbAnalytics.js`).
None of the existing files are modified. The pipeline only *reads* `server.js` and `templates/*.docx`,
calls the running app's existing `/api/preview-cv` endpoint, and writes to the same MongoDB database.

```
 EventBridge (rate 6h)                       SQS (+DLQ)                        Gmail
 ┌───────────────────┐  JobPosting JSON   ┌───────────┐   1 msg/batch   ┌─────────────────┐  draft/send
 │ ScrapeFunction    │ ─────────────────▶ │ JobsQueue │ ──────────────▶ │ ApplyFunction   │ ───────────▶
 │ CareerJunction    │                    └───────────┘                 │ Gemini analyze  │
 │ Careers24 · Pnet  │                     (mongo queue                 │ fit gate (≥60)  │  POST /api/preview-cv
 │ career pages/ATS  │                      locally)                    │ Gemini email    │ ───────────▶ existing
 └───────┬───────────┘                                                  └───────┬─────────┘   Node app (PDF)
         │ scraped_jobs, pipeline_runs, career_pages                            │ applications (dashboard)
         └──────────────────────────────▶ MongoDB Atlas ◀───────────────────────┘ pipeline_jobs (all states)
```

## Layout

| Path | Purpose |
|---|---|
| `config/settings.py` | Every knob, read from env (`pipeline/.env`, then root `.env`) |
| `config/targets.py` | Keywords, seniority filters, Gauteng/Durban/EL/George/PE aliases, discovery queries |
| `config/profile.py` | Reads `MASTER_CV` + `CV_TRACKS` from `server.js` and summaries from the docx templates |
| `common/http_client.py` | Phase 2: rate limits, request budget, robots.txt, proxy pool, header profiles, block handling |
| `scrapers/careerjunction.py` `pnet.py` `careers24.py` | One scraper per board (pure `parse_listing()` + shared loop) |
| `scrapers/career_pages.py` | Web-search discovery of company career pages, plus the Greenhouse/Lever/SmartRecruiters feeds |
| `messaging/` | Queue abstraction: `mongo` (local), `sqs` (serverless), `stdout` (debug) |
| `workers/processor.py` | Apply pipeline: idempotency → Gemini → fit gate → CV PDF → Gmail → Mongo |
| `functions/*_handler.py` | AWS Lambda entry points |
| `infra/template.yaml`, `infra/build.ps1` | AWS SAM stack + Lambda bundle builder |
| `run_scrape.py`, `run_worker.py` | Local CLIs (same code paths as the Lambdas) |
| `common/experience.py` | Reads "0-2 years", "minimum 3 years", "no experience required" and similar phrases from a posting |
| `workers/cv_library.py` | Your ready-made CVs (`cvs/*.pdf`, falling back to `templates/*.docx`) |
| `review_app.py`, `review/index.html` | Local review page: list matched jobs, edit the email, Apply with one click |
| `site_apply/` | Auto-fill on site: opens the job in your browser, clicks Apply, fills the form, attaches the CV |
| `config/applicant.py` | Your form details (name, phone, links), overridable with `APPLICANT_*` in `.env` |

## Quick start (local)

```powershell
.\venv\Scripts\python.exe -m pip install -r pipeline\requirements.txt
Copy-Item pipeline\.env.example pipeline\.env
.\venv\Scripts\python.exe -m unittest discover -s pipeline/tests -t .
```

### Phase 2: verify the parsers one job at a time

```powershell
# 1 job, printed to the terminal, MongoDB untouched
.\venv\Scripts\python.exe -m pipeline.run_scrape --source careerjunction --limit 1 --queue stdout --no-db
.\venv\Scripts\python.exe -m pipeline.run_scrape --source careers24 --limit 1 --queue stdout --no-db
.\venv\Scripts\python.exe -m pipeline.run_scrape --source pnet --limit 1 --queue stdout --no-db
.\venv\Scripts\python.exe -m pipeline.run_scrape --source career_pages --discover --limit 1 --queue stdout --no-db
```

Defaults: up to 8 jobs a run, 3 per board, 20 requests per board (70 in total). Each run continues from the searches where the last run stopped, so repeated runs keep finding new postings. Pass `--limit 1` for single-job parser checks.

### Your CVs

Put the four PDFs in a `cvs/` folder at the repo root, ideally with the same names as the Word files
(for example `cvs/Serero_Immanuel_Mokwena_CV_Cloud_Engineering.pdf`) so each one keeps its "intended for" hint.
Gemini receives the job description plus **all** the PDFs, scores each CV, and the best one is attached unchanged.
Until the PDFs exist, Gemini reads the text of `templates/*.docx`, and the chosen Word CV is turned into a PDF by the Node app.

### Daily use: review page (one click to apply)

```powershell
.\venv\Scripts\python.exe -m pipeline.review_app     # opens on http://127.0.0.1:5055
```

1. **Find jobs** scrapes CareerJunction, Careers24, Pnet and the company career pages into the queue.
2. **Match CVs** has Gemini compare each queued job with every CV, score them, pick the best and write the email.
   Nothing is sent at this point.
3. The **Ready to apply** tab lists the matches, best fit first: fit score, chosen CV, every CV's score, matched and missing skills,
   and the email. Edit the email if you want, then click **Apply**, or tick several and click **Apply to selected**.
   The email is sent from your Gmail with the chosen CV PDF attached and logged to `applications` with `status: submitted`,
   so it appears on your existing dashboard.
4. The **Apply on site** tab lists good matches with no email address (the board's own Apply form).
   **Auto-fill on site** opens the job in a browser window on your computer, clicks the site's Apply button, and fills
   the form: name, email, phone, location, LinkedIn/GitHub, the chosen CV file and a Gemini-written cover letter.
   If the site asks you to log in, log in in that window and filling continues by itself (the window keeps its own profile
   in `pipeline/.browser-profile`, so you log in to each board once). CAPTCHAs, consent boxes and screening questions
   (salary, notice period, yes/no questions) are left for you. Check the form, click Submit on the site, then click
   **I applied on the site** to record it. With `SITE_APPLY_AUTO_SUBMIT=true`, it clicks Submit itself when every required
   field is filled and there is no CAPTCHA, and records the application once the site confirms it.

### Phase 3: end-to-end locally (command line)

```powershell
npm start                                                     # existing app on :3000 (renders the CV PDF)
.\venv\Scripts\python.exe -m pipeline.run_scrape --limit 2    # -> mongo job_queue
.\venv\Scripts\python.exe -m pipeline.run_worker --once --mode dryrun
.\venv\Scripts\python.exe -m pipeline.run_worker --once       # prepares it for the review page (SUBMISSION_MODE=review)
```

### Deploy serverless (AWS SAM)

```powershell
.\pipeline\infra\build.ps1
sam deploy --guided --template-file pipeline\infra\template.yaml
```

## Behaviour notes

* **Seniority and experience (0-2 years):** a title with senior/lead/principal/manager/architect/intermediate/mid-level is rejected.
  Then the description is checked for the years of experience asked ("0-2 years", "minimum of 3 years", "two (2) years",
  "no experience required"). The strictest stated requirement must be ≤ `MAX_EXPERIENCE_YEARS` (2).
  When no number is stated, only titles with junior/graduate/intern/learnership/trainee/entry-level are kept.
  Titles with no level word ("Software Developer") are therefore kept only when the description states 0-2 years.
  Gemini double-checks this and sets `shouldApply=false` above the limit. Matching uses whole words, so "Internal Auditor" is not an intern role.
* **Location:** the region is matched on the job's location text, including suburbs (Bryanston, Fourways, Westville, Gqeberha and others).
  CareerJunction ignores its own location URL parameter, so the post-filter is what enforces location.
  Remote jobs are accepted when `ALLOW_REMOTE=true`.
* **Pnet:** search pages are scraped through robots-allowed path URLs. Detail pages reset connections (bot protection), so Pnet jobs
  carry card-level data only. They usually end up as `needs_manual_apply`.
* **Blocks:** a 403, 429, challenge page or connection reset rotates the proxy and header profile and backs off.
  After `HOST_BLOCK_THRESHOLD` blocks, that host is skipped for the rest of the run. CAPTCHAs are never solved or bypassed.
* **Submission routes:**
  * Recruiter email found → `ready_for_review` (default `SUBMISSION_MODE=review`), sent when you click Apply (capped by `DAILY_SEND_CAP`).
    `draft` and `send` modes still exist for fully automatic runs.
  * No email → `needs_manual_apply` in `pipeline_jobs`, with the apply URL.
  * Board "Apply" buttons (Pnet, CareerJunction, Careers24) need a logged-in human and are against those sites' terms to automate, so the pipeline never automates them.
* **Dashboard:** only real drafts and sends go into `applications`, in the exact shape `dbAnalytics.js` writes. Counts and charts
  pick them up unchanged. Every other state lives in `pipeline_jobs`.

## How the pipeline reaches each site (accounts and credentials)

| Site / service | How it is accessed | Account or credential needed? |
|---|---|---|
| CareerJunction, Careers24, Pnet | Public search and job pages over plain HTTPS, the same pages anyone sees logged out | **No.** No job-board accounts, and none should be given to it |
| Company career pages | Web search, then the public page or the ATS's public JSON feed (Greenhouse, Lever, SmartRecruiters) | No. Optional `GOOGLE_CSE_KEY` + `GOOGLE_CSE_CX` for better search |
| Gemini | Google AI API | `GEMINI_API_KEY` (already in the root `.env`, but currently rejected) |
| Gmail (sending) | Gmail API with your OAuth app | `GOOGLE_CLIENT_ID`/`SECRET` (already there) + `GMAIL_REFRESH_TOKEN` (run `get_gmail_refresh_token` once) |
| MongoDB | Your existing cluster | `MONGODB_URI` (already there) |
| Proxies (optional) | Rotating proxy provider | `PROXY_LIST` / `PROXY_FILE` with the provider's URL |

**Applying on the site** uses a real browser window on your computer (Edge by default, through Playwright). You log in to each
job board yourself in that window, once. The pipeline never sees or stores your board passwords, and it never solves CAPTCHAs.
Note that some boards' terms of use restrict automated applications. Keeping `SITE_APPLY_AUTO_SUBMIT=false`, so you click
Submit yourself, keeps you within the normal use of your account.

## What the existing codebase still needs for a seamless flow

These are the gaps between the current app and the pipeline. Each one is listed here and **not** applied to the existing code.

**Blockers**
1. **The Gemini key in the root `.env` is rejected** (`API_KEY_INVALID`). Rotate it in Google AI Studio. The Node app is affected too.
2. **Headless Gmail auth.** `server.js` keeps OAuth tokens only in `cookie-session`, which a worker cannot use.
   Run `python -m pipeline.scripts.get_gmail_refresh_token` once (stop the Node server first: it reuses the registered
   `localhost:3000/auth/google/callback` redirect). Store the result as `GMAIL_REFRESH_TOKEN`. If the OAuth consent screen is in
   *Testing* mode, Google expires refresh tokens after 7 days, so publish the app.
3. **Public URL for CV rendering (only while you have no PDFs in `cvs/`).** The worker posts to `{CV_RENDER_URL}/api/preview-cv`, so the Node app must be reachable from AWS
   (your Render URL). Render free instances cold-start in about 50 s, which is why `CV_RENDER_TIMEOUT=90`.
4. **MongoDB Atlas network access.** Lambda has no fixed IPs. Either allow `0.0.0.0/0` (with a strong DB password) or run the
   functions in a VPC with a NAT gateway or Elastic IP, and allowlist that.

**Strongly recommended changes to the existing app**

5. **Protect `/api/preview-cv`.** It is unauthenticated, so anyone can make the server run LibreOffice.
   Add a shared-secret check, for example `if (req.get('x-pipeline-key') !== process.env.PIPELINE_KEY) return res.sendStatus(401)`
   (only when the header path is used). Then send the same header from `workers/cv_client.py`.
6. **Show pipeline states on the dashboard.** Add a read-only `GET /api/pipeline` in `dbAnalytics.js` that aggregates
   `pipeline_jobs` by `status` and lists `needs_manual_apply` jobs with their `applyUrl`. Without it, manual-apply jobs are only visible in Mongo.
7. **Draft → submitted sync.** When you click Send in Gmail, the record stays `drafted` until you toggle it (same as today).
   For automatic sync, add the `gmail.readonly` scope and a small job that checks `draftId`s against Sent mail.
8. **Profile drift.** After editing `MASTER_CV`, `CV_TRACKS` or a template summary, re-run `python -m pipeline.scripts.export_profile`
   (`build.ps1` does this). Long term, move the profile into one JSON file that both apps read.

**Housekeeping found while reading the code**

9. `package.json` depends on **`mangodb`**, a separate npm package that looks like a typo next to `mongodb`. Remove it.
10. `.env.example` is missing `MONGODB_URI`, `MONGODB_DB_NAME` and `LIBREOFFICE_BIN`. The root `.gitignore` does not list `venv/`.

**External accounts and keys to obtain**

11. **Proxies:** a rotating residential provider with South African exits. AWS datacentre IPs are often blocked by SA job boards.
    Put the URLs in `PROXY_LIST` or `PROXY_FILE`.
12. **Discovery:** a Google Programmable Search key and engine ID (`GOOGLE_CSE_KEY`, `GOOGLE_CSE_CX`, 100 free queries a day). Without them the
    DuckDuckGo HTML fallback is used, which is slower and fragile.
13. **AWS:** an account plus the AWS SAM CLI. `af-south-1` (Cape Town) gives SA egress but is an opt-in region.

## Compliance

* robots.txt is honoured by default. Pnet disallows query-string search URLs, so the scraper uses path URLs only.
* Keep `SUBMISSION_MODE=draft` until you trust the fit gate. Unsolicited automated emails carry your personal data (POPIA)
  and your reputation with recruiters.
* Proxy rotation and realistic headers help with flaky rate limiting. They are not a licence to ignore a site's terms.
  If a board starts blocking consistently, use its official feeds or job alerts instead.
