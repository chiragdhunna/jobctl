<div align="center">

<a id="top"></a>

![jobctl · Local job search](docs/jobctl.svg)

**A local workspace for finding jobs, building one-page CVs and tracking every application.**

[Get started](#get-started) · [Run controls](#run-controls) · [Job sources](#job-sources) · [My CV](#my-cv) · [AI providers](#ai-providers) · [Outreach](#outreach) · [Troubleshooting](#troubleshooting)

**Python 3.11+**  ·  **FastAPI**  ·  **SQLite**  ·  **Ollama optional**

</div>

> [!TIP]
> **Start without API keys.** Discovery, résumé matching, one-page PDFs, cover letters, outreach templates and board profile drafts work without a language model. Public feeds require internet access.

| Tab | What to do here |
| --- | --- |
| **Jobs** | Start here. Review matches, see the skills behind each score and open the posting. Select a job to build or download documents, draft outreach, skip it or record a manual application. |
| **Applications** | Review submitted applications, undo a manual entry or check a portal when an attempt needs review. |
| **My CV** | Confirm your details, explore the strongest roles for your experience, paste a job description or draft job board profile updates. |

The top bar shows what is running, whether applications can be submitted and the next search in your local time. Use the sliders at the top right to change the match threshold, search schedule or sources and check the optional AI provider.

<p align="center">
  <img src="docs/dashboard.png" alt="Jobs with search-only status, three example matches, fit scores and the CV ready indicator" width="850">
  <br><sub>Dashboard preview with sample postings</sub>
</p>

## Get started

Use Python 3.11 or newer. Run these commands from the repository root. If you already have a virtual environment named `venv`, use that name in place of `.venv`.

### Windows · PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe jobctl.py
```

<details>
<summary><b>macOS and Linux</b></summary>

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
test -f .env || cp .env.example .env
python jobctl.py
```

</details>

Open the [dashboard](http://127.0.0.1:8501) and keep the terminal running. The [API reference](http://127.0.0.1:8000/docs) is local too. On first launch jobctl creates missing tables and upgrades existing databases in place. Back up your local data before upgrading.

**The first run**

1. Open **My CV → Review profile**. Check the prefilled facts carefully. The tracked files in `config/` may describe another person. Save an unconfirmed draft or check the confirmation box when everything is accurate.
2. Expand **Why these roles?** to see the evidence behind your recommended roles. Discovery and scoring share the same role list. Software development experience expands the search to Software Engineer, Software Developer, SDE and SWE titles, even when specializations rank first. Edit [keywords.yaml](config/keywords.yaml) for locations, employers and fallback titles.
3. Choose **Jobs → Start search → Find and rank jobs only**. Open a match and select **Build CV and letter**. Jobs with saved PDFs show **CV ready**.
4. To prepare a batch, click **Stop**, then **Start search → Find jobs and prepare CVs and letters**. Preview skips matches with a saved version. It never opens an application form or uploads a document.

> [!IMPORTANT]
> **Live submission is a separate action.** Install the browser with `python -m playwright install chromium`, confirm your profile, set `AUTOMATION_DRY_RUN=false` in your local `.env` and restart jobctl. Stop any active run. Choose **Start search → Auto-apply to matching jobs**, select portals, review the age, batch limit and repeat setting, authorize this session and click **Start auto-apply**. Live mode may immediately transmit personal data. By default approval ends with the session. To keep a continuous search active across launches, also select **Resume auto-apply when I reopen jobctl.py until I click Stop**. This stores approval in the local database for this verified applicant and these run options. **Stop** revokes it.

## Run controls

Run the following commands in a second terminal with the same Python environment. For an existing Windows installation you can replace `python` with `.\venv\Scripts\python.exe`.

| Command | Effect |
| --- | --- |
| `python jobctl.py` | Launch the local API and dashboard. The worker starts idle. |
| `python jobctl.py start` | Start continuous discovery and ranking via the running API. |
| `python jobctl.py preview` | Continuously prepare missing PDFs for matches with a confirmed profile. |
| `python jobctl.py status` | Print mode, stage, counts, source results and next cycle. |
| `python jobctl.py stop` | Request a stop. Check status until `running` is false. |
| `python -m scheduler.runner --once` | Run a separate discovery and ranking pass without starting the API. |
| `python -m backend.llm.advisor` | Check machine resources, installed models and current model sizes. |

**Keep running** waits for the configured interval after each cycle. The default is 60 minutes. Uncheck it for one pass. The computer must be awake with the API running. Jobctl does not install an operating system startup task. With restart approval, launching `python jobctl.py` restores the live search for the same verified name and email, provided live mode is still enabled. Database lock contention delays a continuous worker by five minutes. Closing the dashboard tab leaves the worker running. Ctrl+C in the launch terminal shuts down the server. A separate `python -m scheduler.runner` loop uses its own terminal and stops with Ctrl+C. Run only one coordinator at a time.

The dashboard checks status every six seconds while visible. **Details → Last search** shows source counts after a completed cycle. **Stop** prevents subsequent actions after the current operation returns. A network call may take time to finish. An already transmitted form cannot be recalled.

If an employer asks for a verification code after submission, complete the check in the visible employer tab. Jobctl leaves detected challenges open for up to ten minutes as it works through the batch. It never reads verification codes. A missing receipt stays in **Applications → Needs review** and blocks automatic retries.

**Why jobs missed the queue** shows overlapping reasons from the last search. Saved jobs include historical listings. The queue counts jobs still waiting, while **Applications** holds submitted and review cases. The match score gives up to 30 points for title, 15 for location, 45 for verified technologies and 10 for a matching skill in the title. Two verified technologies contribute 25 points. Broad labels like backend no longer become skills just because they helped identify a role. A high score cannot override a hard exclusion.

**List filters only change what you see.** Best matches shows all dates initially. Select a posting age in **Start search** to set a separate limit for a batch. The estimate counts saved matches under those rules. A fresh search can change the count. For example, three matches older than seven days will display in Jobs while zero qualify for the default batch.

### What qualifies for submission?

| Check | Default behavior |
| --- | --- |
| Fit | At least 70 out of 100, a matching role and location, at least two skill matches and a description. |
| Constraints | Excluded employers, apparent seniority or experience gaps, graduation restrictions and unclear UK sponsorship can block automatic queuing. |
| Freshness | Last 7 days. Choose a preset from 24 hours to 90 days or any date. Undated jobs require a separate opt-in. Live mode also requires the listing to appear in this cycle. |
| Capacity | Up to 10 attempts per cycle across selected supported portals by default. Adjust **Maximum per run** before starting. Highest scores go first. |
| Submission | Each attempt is saved before form interaction. A newly visible success message is required for automatic confirmation. |

The score is a keyword-based ranking aid. It cannot verify work authorization, salary eligibility, an employer’s exact requirements or your chance of getting an interview. Open the JD to check these points. Age filtering uses source dates when provided, including creation dates or approximate relative ages from some feeds. Discovery time never substitutes for a missing posting date.

**Needs review** means the system encountered an unsupported form, unknown required answer, sign-in, CAPTCHA, attestation, missing confirmation or other uncertainty. Check the employer site and email, then record the outcome under **Applications** between searches. The previous record is retained. Only select retry after verifying that nothing was submitted. Duplicate checks operate on source IDs and URLs. Cross-postings under different IDs can still occur.

<details>
<summary><b>Prepare Greenhouse forms for manual completion</b></summary>

For queued Greenhouse matches you want to finish yourself, use `python -m automation.review_forms JOB_ID [JOB_ID ...]`. Replace the arguments with local job IDs from `/jobs/recommended?scope=matches`. The command requires a confirmed profile, live mode enabled in `.env` and a local browser. Run it before starting auto-apply for those matches.

This command opens real job applications. It rechecks the posting with Greenhouse, reserves each job under **Applications**, fills verified answers and attaches the CV and letter. This can share information with the employer before you click Submit. Jobctl leaves personal selections, agreements, verification and final submission to you. Keep the command running until you finish using the tabs.

For a failed prefill only, check that nothing was submitted, close the partial session, then use `python -m automation.review_forms --resume-partial JOB_ID`. This reuses the pending record. The worker will skip it while it is under review.

</details>

## Job sources

| Source | Discovery | Application path |
| --- | --- | --- |
| Greenhouse, Lever, Ashby | Configured public company boards | Visible Playwright session for recognized hosted forms |
| Workday | Employer-specific CxS endpoints, with Adobe, Mastercard and Cisco examples | Supported signed-in steps only. Complex tenant questions go to review. |
| SmartRecruiters, Recruitee | Public company postings | Prepare documents and open the original posting |
| Remotive, Remote OK, Arbeitnow, Jobicy | Public job feeds | Manual submission on the linked site |
| Adzuna | Optional [developer credentials](https://developer.adzuna.com/) | Manual submission |
| Other company career pages | Configured pages containing [JobPosting structured data](https://developers.google.com/search/docs/appearance/structured-data/job-posting) | Manual submission |
| LinkedIn, Indeed, Naukri, Instahyre | Manual posting import under **Jobs → Add job** | Prepare documents, then submit on the board |

The Muse adapter is disabled by default after its public endpoint returned HTTP 404. Board availability, country coverage and form layouts change. Sources can return zero results. There is no universal internet index or guarantee of portal coverage. Only run form automation where the employer and platform permit it. [LinkedIn's automation rules](https://www.linkedin.com/help/linkedin/answer/a1341543) and [Indeed’s terms](https://www.indeed.com/legal?hl=en_US) restrict third-party bots.

<details>
<summary><b>Configure a search and add employers</b></summary>

Edit the corresponding entries in [config/keywords.yaml](config/keywords.yaml). Keep a single copy of each YAML key. Set `use_resume_roles: false` if you want only your explicit target titles.

```yaml
use_resume_roles: true
target_roles: ["Backend Developer", "Full Stack Developer"]
locations: ["India", "Remote"]
exclude_companies: []
career_pages:
  - https://careers.example.org/jobs
ats_companies:
  greenhouse: ["gitlab", "mongodb"]
  lever: ["coupa"]
  ashby: ["notion"]
  workday:
    - name: Adobe
      site_url: https://adobe.wd5.myworkdayjobs.com/en-US/external_experienced
      cxs_url: https://adobe.wd5.myworkdayjobs.com/wday/cxs/adobe/external_experienced/jobs
```

Replace the example career URL with the employer’s actual public page. The career crawler reads static HTTPS pages, checks robots rules, follows one level of same-host job links and limits a scan to eight pages per host and 32 overall. Workday reads up to eight search terms per tenant. For the first two terms it pages through up to 80 geographically filtered results when the tenant supplies location filters. It checks up to 12 new detail pages per tenant per pass. Recently discovered details may be reused for 24 hours when a listing is still present.

</details>

<details>
<summary><b>Workday sign-in and account creation</b></summary>

Stop the worker first so the browser profile is available. Use the exact configured employer name.

```bash
python -m automation.workday_account list
python -m automation.workday_account login "Adobe"
python -m automation.workday_account create "Adobe"
```

Use **login** for an existing account. Use **create** only when you want a new account on that tenant. The command opens a visible browser and asks before filling or submitting. You can log in manually. A generated password is stored in the native OS keyring under `jobctl-workday:<tenant-host>` with the profile email. Saving a password does not prove the account was created. Complete consent, OTP, CAPTCHA and verification in the browser. The assistant checks for the profile email and a sign-out control. It never reads your inbox for codes.

</details>

## My CV

### Keep your original PDF and add missing skills

Open **My CV → Choose master PDF → Use as master PDF**. Choose your approved one-page résumé. The original is stored locally. Download it or replace it in **My CV**. Once selected, this master applies to pasted JDs, saved jobs, form preparation and the live worker.

| Locked | Permitted edit |
| --- | --- |
| All existing skills, categories and their order | Append a confirmed skill explicitly mentioned in the job description or title |
| Summary, contacts, experience, dates, bullets, projects and education | None |
| Every certification, link target and clickable area | None |
| Page size, section positions and number of pages | None |

Each job starts with the original. There is no carryover from earlier jobs. A JD or model cannot supply applicant facts. With no additions, the downloaded file is identical to the master. When adding a skill, jobctl reopens the result and checks the text and links. Missing or changed master files block generation. See the [complete CV rules](docs/CV_RULES.md).

Use a one-page, text-based PDF up to 3 MB with your verified name and email on the first two lines. For editable rows, use a **SKILLS** heading and a category followed by two spaces and comma-separated skills in a separate text run. Complex layouts may only support returning the original. The build result lists any additions and skills that could not be placed safely. **Applications** keeps the original attempt separate from later drafts.

### Profile and review

- Open **My CV → Projects and certifications → Manage entries**. Keep all your verified projects and credentials here. Add one credential per entry with its issuing organization and optional keywords. Keywords help with ranking only. They never become new skills or text on the CV.
- For each project, add its name, optional short subtitle, technologies, a description, a link and separate bullets about your own contribution and results. These facts help job matching and cover letters. To change the master’s projects, dates or credentials, upload the approved replacement.
- **Without a master PDF** the template generator selects experience and up to two projects and credentials from the profile. Those limits apply only to generated templates.
- **CV evidence check** compares the final page with the posting. It separates examples from listed skills, flags omitted evidence and identifies possible gaps in required and preferred technologies. A related tool can make a skill relevant without proving a different technology. For example, Docker can support container knowledge while Kubernetes remains a gap.
- Experience totals count each calendar month once across dated professional roles and exclude internships and apprenticeships. With a master PDF these totals come from your profile, which may group roles differently from the PDF. Check both records before applying.
- The local check uses keyword patterns and can miss context. The optional review prompt includes the rendered CV body and saved public facts for a second opinion. Inspect it before sharing. The 8/10 target is a review goal. Employer screening decisions and scores are unknown.
- Review the selected entries before downloading. The same rules apply to pasted descriptions, saved jobs and future automated applications. A previously submitted PDF remains attached to its original application.
- Import a selectable-text PDF up to 10 pages or UTF-8 text up to 3 MB. Review extracted contact details and recognized skills, then complete any missing history, qualifications or projects.
- Add experience bullets, employment dates, education, technologies, links and certifications. Record exact screening questions and approved answers separately. Leave unknown values blank.
- Paste a JD or choose a saved job. The output is verified as one page. No TeX installation is required.
- The cover letter uses selected evidence. Review its text or download the PDF when it fits. Open a saved job for the latest files and earlier versions. Standalone documents from a pasted description are available to download during that session.
- Optional AI ranking accepts only valid IDs of your supplied achievements. With a master PDF, this affects the separate letter only. Invalid model responses fall back to local ranking. Private screening answers stay outside this prompt.

## AI providers

| `LLM_PROVIDER` | Behavior |
| --- | --- |
| `ollama` | Use local Ollama for model requests. No hosted LLM key required. |
| `auto` | Local Ollama only, even if hosted keys are present. Set a hosted provider explicitly to enable it. |
| `gemini` | Use `GEMINI_API_KEY` and `GEMINI_MODEL`. Check [free-tier availability and data use](https://ai.google.dev/gemini-api/docs/pricing). |
| `openai` | Explicit opt-in with `OPENAI_API_KEY` and `OPENAI_MODEL`. API charges may apply. |
| `anthropic` | Explicit opt-in with `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL`. API charges may apply. |

Every hosted provider falls back to local Ollama after a request failure, quota error or unusable JSON response. The API waits at least `LLM_COOLDOWN_SECONDS` before trying that provider again. The default is 300 seconds. **Settings** shows the next provider, last successful provider, cooldown and Ollama connection. Keep secrets in [your local environment](.env.example). Restart the API after changes.

**For local-only inference**, use `LLM_PROVIDER=ollama` or `auto`. Both ignore saved hosted keys. An explicit hosted provider can bill its project and receive job descriptions and selected résumé information. The app cannot see your provider’s billing plan.

### Choose a local model

```bash
python -m backend.llm.advisor
python -m backend.llm.advisor --offline
python -m backend.llm.advisor --json
```

The advisor reads RAM, CPU, NVIDIA VRAM where available, the local model inventory and current size metadata for a curated [Ollama library](https://ollama.com/library/qwen3/tags) shortlist. It separates what can fit now from what might fit after closing other applications. It estimates memory use and never downloads a model. It does not measure writing quality or tokens per second.

After installing [Ollama](https://ollama.com/download), run `ollama pull <suggested-tag>` if needed. For a resource-conscious setup, use the following settings.

```dotenv
LLM_PROVIDER=ollama
OLLAMA_HOST=http://127.0.0.1:11434
OLLAMA_MODEL=auto
OLLAMA_NUM_CTX=3072
OLLAMA_NUM_THREAD=2
OLLAMA_TIMEOUT=90
LOCAL_LETTER_RANKING=true
```

`OLLAMA_HOST=auto` can find a single local Ollama process listening on IPv4 loopback, including a nonstandard port. Set an explicit host if more than one daemon runs. Automatic selection reuses a loaded model first, then checks available memory before loading a recognized installed model. Cloud-backed Ollama models are rejected. See [Ollama’s local-only settings](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).

`LOCAL_LETTER_RANKING=true` enables optional local evidence ranking for shortlisted jobs with a master PDF. The worker skips inference for the rest of the batch if the first ranking fails. Search, job scoring, skills-only CVs and rule-based letters work even if Ollama stops. This option never enables a hosted provider. For long interactive prompts you may need a larger context window.

**Chat subscriptions** · My CV includes a copyable review prompt for ChatGPT or Claude. Check the prompt before pasting. [ChatGPT Plus](https://help.openai.com/en/articles/6950777-what-is-chatgpt-plus) and [Claude subscription access](https://code.claude.com/docs/en/legal-and-compliance) are separate from this app’s direct API integrations. Jobctl never asks for a chat session cookie.

## Outreach

Select a posting in **Jobs**, then **Outreach → Recruiter details** to see email addresses and LinkedIn URLs found in the posting. You can inspect supported public ATS pages, search for people at the employer, or add a contact manually. Confirm the recipient and role. An address in a job listing may be for support or accessibility.

Save a reusable template, add context about the recipient and prepare a connection request, LinkedIn message or cold email with a five-minute call request. Optional AI drafts require your review. **My CV → Draft job board profiles** prepares a professional headline, summary, relevant experience and post copy for selected boards. Publish social messages and profile updates yourself.

### Optional Gmail connection

1. Follow [Google’s Gmail API setup](https://developers.google.com/workspace/gmail/api/quickstart/python). Enable Gmail, configure consent and create a Desktop OAuth client. Add your account as a test user if required.
2. Put the client file in `data/gmail-client.json`. On the backend computer, run the following commands.

```bash
python -m backend.outreach.gmail connect
python -m backend.outreach.gmail status
```

3. Open **Outreach**. Save edits before creating a Gmail draft. To enable direct delivery, set `GMAIL_ALLOW_SEND=true` and restart. Each email requires confirmation of the sender, recipient, subject and exact contents.

The OAuth refresh token lives in the OS keyring. Gmail authorization includes draft management and sending. No scheduled task sends mail. Check Gmail before taking further action after an uncertain delivery. Disconnect with `python -m backend.outreach.gmail disconnect`.

## How it runs

```mermaid
flowchart LR
    A[Public boards] --> B[Discovery workers]
    C[Career pages] --> B
    B --> D[(Local SQLite)]
    E[Confirmed profile] --> F[Fit and CV selection]
    D --> F
    F --> G[Preview PDFs]
    F --> H{Live authorized?}
    H -->|Yes| I[Visible form agent]
    I --> J[Receipt or review]
    J --> D
    F --> K[Outreach drafts]
    K -->|Personal review| L[Gmail]
```

One FastAPI process serves the dashboard and API on both local ports. The dashboard uses plain HTML, CSS and JavaScript. It fetches one page of results at a time and loads posting details when opened. There is no frontend build step.

Three concurrent feed readers share a single database writer per batch. Indexed SQLite queries and write-ahead logging keep the dashboard responsive. The coordinator runs one visible browser session at a time. Bulk scoring never calls a model. Optional inference is serialized to limit memory spikes.

The workflow uses small Python agents with explicit inputs and persisted results. At this scale, SQL filters and direct evidence matching keep the decision trace readable without an embedding service, vector database or LangChain dependency.

| Local data | Purpose |
| --- | --- |
| `data/jobs.db` | Jobs, matches, attempts, settings, drafts, agent activity and review history |
| `data/profile.json` | Your private edited profile and exact screening answers |
| `data/cv_import.json` | Optional local suggestions for projects, credentials and skills. Review and confirm them under My CV before they are used. |
| `data/form_answers/` | Optional answers for individual manual forms, matched to the owner email, job ID, employer, posting URL, title and location |
| `data/masters/` | Private approved résumé PDFs. Back these up with the profile. |
| `data/resumes/` | Generated CVs and letters |
| `browser_profiles/` | Dedicated browser session cookies |
| `.env` | Provider credentials and local controls |

**Privacy** · Local files may contain personal data in plain text. Restrict access to your account. Keep this unauthenticated app on loopback. Never expose either port publicly. The bundled `config/base_resume_data.json` and `config/base_resume.tex` are tracked by Git. Use My CV for private edits. Back up the data directory while the app is stopped. Clearing history removes duplicate protection.

<details>
<summary><b>Development, tests and Docker</b></summary>

```bash
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest -q
python -m compileall -q backend automation scheduler jobctl.py
```

Tests use temporary databases, local HTML fixtures, synthetic profiles and simulated provider responses. Browser tests may skip if Chromium is missing. To use Docker for the dashboard and API, create your `.env` and run `docker compose up --build`. Live browser submissions are disabled in Compose. Use the host for Workday setup and Gmail.

</details>

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| **Search stopped** | Click **Start search**. Only a previously authorized continuous run can automatically resume when launching jobctl.py. |
| Many listings and no applications | Check the mode, confirmation, active sources, location, experience gaps, age and undated setting. A recommendation can be too old for live submission. |
| Form is stuck in review | Check the original site. Add missing exact questions in My CV. Verify the outcome before choosing retry. Resolve attempts between searches without stopping the worker. |
| Ollama is slow or unavailable | Run the advisor, close memory-heavy applications and check the daemon port. Leave optional AI selection off while resources are tight. |
| Dashboard cannot connect | Check [API health](http://127.0.0.1:8000/health) and ensure only one launcher owns ports 8000 and 8501. |
| A source is empty | Check employer slugs, public availability, search criteria and **Details → Last search**. An employer may have changed systems. |

<div align="center">

[Back to top](#top) · [Configuration](config/keywords.yaml) · [Environment example](.env.example) · [Tests](tests/)

</div>
