# Blogger Agent

A simple local Python project that writes **original Hinglish blog posts** and publishes them to **Blogger**. The included GitHub workflow posts **three times a week: Monday, Wednesday, and Friday at 8:00 AM IST**.

The pipeline is:

1. Find a fresh topic related to **AI tools, technology news, and student career tips for an Indian audience**.
2. Write a 700-1000 word, SEO-friendly post with a Hinglish title, intro, 4-6 H2 sections, practical tips/examples, 2-3 question FAQ, conclusion + call to action, 3-5 labels, and an English image keyword.
3. Fetch an optional relevant horizontal/landscape image from **Pixabay** and add it at the top with alt text + `Image from Pixabay`.
4. Save clean HTML in `output/`.
5. Publish to Blogger, create a draft, or stop before Blogger in dry-run mode.

**Hinglish** means Hindi words written in Roman/English script mixed with English. It does not mean Devanagari. Content is original; trending stories are inspiration only.

## Requirements

- Python 3.10+
- A Groq API key and model name
- A Blogger blog + Google Cloud OAuth Desktop app credentials
- Optional Pixabay API key
- Optional Google Custom Search API key + CX

No paid services are required by this code itself; check your API accounts for their current limits/pricing.

## Topic finding

Trending sources checked in priority order:

1. Google Trends daily trending RSS for India (`geo=IN`)
2. Google News RSS for India, English and Hindi
3. Niche keyword search using Google News RSS, **maximum two searches per run**
   - `AI tools for students India`
   - `technology news India`
   - `student career tips internships jobs`
4. Optional Google Custom Search API when `GOOGLE_API_KEY` + `GOOGLE_CX` are set
5. One Groq topic suggestion
6. A small local unused-topic fallback if everything fails

A story must match at least one keyword in `NICHE_KEYWORDS` in `config.py`. You can edit that list. Also edit `NICHE_SEARCH_TERMS`, or set `NICHE` in `.env`.

Topic history is stored in `used_topics.json`, which is auto-created. Both normalized titles and source URLs are checked where available. A topic is saved after a successful published or draft run. `--dry-run` does not modify topic history. Duplicate titles are not intentionally reused.

## Alternating author / portfolio footer

Every **other** successfully created published post or draft ends with:

```text
Urvashi | Portfolio: https://portfolio-urvashi11.vercel.app/
```

The portfolio URL is a clickable link at the **end** of the post. The other posts do not include it. `used_topics.json` records `portfolio_promo: true/false`, so scheduled runs continue alternating across days. No portfolio footer is added to `--dry-run` history because dry runs do not create a Blogger post; generated local HTML still shows which footer that run would use.

Set `AUTHOR_NAME=Urvashi` and `PORTFOLIO_URL=https://portfolio-urvashi11.vercel.app/` in `.env`, or rely on those defaults. GitHub Actions can read `AUTHOR_NAME` / `PORTFOLIO_URL` secrets or variables if you want to override them.

## How to run the UI

After installing `requirements.txt`, creating `.env`, and (for Blogger posting) configuring OAuth, run from this folder:

```bash
streamlit run app.py
```

Open the local URL Streamlit prints (usually `http://localhost:8501`). This UI does **not** replace `main.py`; scheduled posts can continue using `python main.py` or `python main.py --draft`.

In the interface you can:

- See **Niche**, **Language**, and previously used topics in the sidebar. Set `NICHE=...` and `LANGUAGE=Hinglish` in `.env`.
- Click **Find trending topics** for up to five suggestions, choose one from the dropdown, or enter a custom topic.
- Click **Generate blog**.
- Edit the **Title**, **HTML body**, comma-separated **labels**, and **image keyword**.
- See rendered HTML + inserted image in a live preview.
- Click **Regenerate** with extra instructions such as `make it simpler`, `add FAQ`, or `shorter`. Current edits + your instructions are sent back to Groq.
- Click **Change image** for another Pixabay image for the same keyword. If no image is found, current content is preserved.
- Click **Save as Draft on Blogger**, or tick the public-post confirmation checkbox and click **Publish on Blogger**.
- See clear errors and the final Blogger post URL after posting.
- Reload/rerun without losing edits while `st.session_state` is preserved; a full restart starts a new session.

### Local setup

```bash
cd "Blogger Agent"
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

On Windows PowerShell, activate with:

```powershell
.\venv\Scripts\Activate.ps1
```

On Windows Command Prompt:

```bat
venv\Scripts\activate.bat
```

Create your private environment file:

```bash
cp .env.example .env
```

Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Windows Command Prompt:

```bat
copy .env.example .env
```

Fill in `.env`:

```dotenv
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b
PIXABAY_API_KEY=your_pixabay_api_key_optional
BLOG_ID=your_blogger_blog_id
NICHE=AI tools, technology news, student career tips for an Indian audience

# Optional
GOOGLE_API_KEY=
GOOGLE_CX=
```

- **Groq:** create `GROQ_API_KEY` in the Groq Console. Change `GROQ_MODEL` to any model available to your account.
- **Pixabay:** create `PIXABAY_API_KEY`. If it is blank or no image is found, the post is still created without an image.
- **Blogger BLOG_ID:** open Blogger → your blog → Settings, or check the numeric ID in your Blogger dashboard URL. It is not your Google account ID.
- **Google Custom Search:** optional. `GOOGLE_CX` is your Programmable Search Engine ID; restrict/configure it in Google if you want India/web results.

## Blogger OAuth 2.0 setup (Desktop app)

1. Go to [Google Cloud Console](https://console.cloud.google.com/).
2. Create/select a project.
3. Enable **Blogger API v3** (search for “Blogger API” under APIs & Services → Library).
4. Configure the OAuth consent screen for your use. While testing, add your Google account as a test user.
5. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
6. Choose **Application type: Desktop app**.
7. Download the JSON file and save it as `client_secret.json` in this project folder. Do not rename fields inside it.
8. Put your Blogger `BLOG_ID` in `.env`.
9. Run `python main.py --draft`.
10. A browser opens on first run. Sign in with the Google account that owns/admins the Blogger blog and approve access.
11. OAuth tokens are saved in `token.json`. Access tokens refresh automatically; keep `client_secret.json` and `token.json` private.
    **Important:** if the Google Cloud OAuth consent screen is left in **Testing** mode, Google expires refresh tokens after **7 days**, causing scheduled runs to fail with `invalid_grant`. Set the consent screen publishing status to **In production** (or reauthorize every week). Also update the GitHub secret `BLOGGER_TOKEN_JSON` whenever `token.json` is regenerated.

### Optional: use an existing OAuth refresh token

Instead of `client_secret.json` + `token.json`, set all three in `.env`:

```dotenv
GOOGLE_CLIENT_ID=your_desktop_app_client_id
GOOGLE_CLIENT_SECRET=your_desktop_app_client_secret
GOOGLE_REFRESH_TOKEN=your_refresh_token_with_blogger_scope
```

The refresh token must include `https://www.googleapis.com/auth/blogger`. You still must enable **Blogger API** in the Google Cloud project that owns the OAuth client. A `403 accessNotConfigured` error means Blogger API is disabled in that project; enable it at `https://console.cloud.google.com/apis/library/blogger.googleapis.com`, select your project, click **Enable**, wait a few minutes, and retry. OAuth refresh can succeed even when this API access check fails.

## Commands

Safe local test; generate title/HTML/image output, save HTML, but do **not** post or change `used_topics.json`:

```bash
python main.py --dry-run
```

Create an unpublished Blogger draft:

```bash
python main.py --draft
```

Publish one post publicly:

```bash
python main.py
```

Combining `--dry-run --draft` still only saves HTML; `--dry-run` wins.

Generated files are named like:

```text
output/YYYY-MM-DD-HHMMSS-your-title.html
```

The saved HTML includes the optional Pixabay image block. Blogger receives the same HTML content. Every run prints timestamped logs. On Blogger success it prints the final post URL if Blogger returns one.

## Schedule three posts per week (Mon/Wed/Fri)

With your virtual environment activated, run `python main.py`. For automatic scheduling, use your OS scheduler, or use the included GitHub Actions workflow.

GitHub Actions schedules use **UTC**. The included workflow posts **three times a week at 08:00 AM IST**:

- `30 2 * * 1,3,5` — Monday, Wednesday, Friday at 08:00 AM IST

Scheduled runs use the **morning** topic set (tech/AI news). A different fresh topic is required every run; exact + similar titles in the last 30 are rejected. Posts are always `--publish` unless a CLI flag overrides `POST_MODE`.

## GitHub Actions: unattended

Ready workflow: `.github/workflows/blog.yml`; it is the only workflow. It reads keys from **GitHub repository secrets**, never from committed `.env`, `client_secret.json`, or `token.json`.

### 1. Prepare local OAuth first

```bash
python main.py --draft
```

Approve Blogger access in the browser on this first local run. Then verify `token.json` exists. **Do not commit it.**

### 2. Push repository

Never commit `.env`, `client_secret.json`, `token.json`, `venv/`, `output/`, or private keys. The `.gitignore` excludes them. `used_topics.json` and `used_images.json` **should be committed**; scheduled runs update and push them.

```bash
git add app.py main.py *.py requirements.txt README.md .gitignore used_topics.json used_images.json .github
git commit -m "Set up scheduled Blogger Agent"
git push
```

### 3. Add GitHub repository secrets

Under **Settings → Secrets and variables → Actions**, add:

**Required**

- `GROQ_API_KEY` — Groq API key
- `PIXABAY_API_KEY` — Pixabay API key (omit only if no images are wanted)
- `BLOG_ID` — Blogger blog ID
- `BLOGGER_TOKEN_JSON` — **complete contents** of local `token.json`, including `refresh_token`, `client_id`, `client_secret`, `token_uri`, and `scopes`; it must contain `https://www.googleapis.com/auth/blogger`

**Optional configuration**

- `GROQ_MODEL` — change model name; blank uses project default
- `NICHE` — blog niche; blank uses default
- `BLOG_LANGUAGE` — `Hinglish` (the current renderer targets Hinglish)
- `TREND_REGION` — e.g. `IN`, `US`; default `IN`
- Other optional Custom Search settings (`GOOGLE_API_KEY`, `GOOGLE_CX`) are supported by the topic finder but are not required

### 4. Modes

- Scheduled runs: `POST_MODE=publish`; one **published** post per run, three per week (Mon/Wed/Fri).
- **Actions → Blogger Agent - Mon Wed Fri 8 AM IST → Run workflow**: no mode choice; manual runs also `POST_MODE=publish`.
- Every scheduled or manually triggered GitHub run **publishes publicly**; it never creates a Blogger draft.
- Local CLI separately supports `--publish`, `--draft`, `--dry-run`, or `POST_MODE=publish|draft`; explicit CLI mode wins. `--dry-run` creates local output only and does not call Blogger or change used history.

### Schedule

```yaml
schedule:
  # 02:30 UTC = 8:00 AM IST, Monday / Wednesday / Friday.
  - cron: "30 2 * * 1,3,5"
```

Scheduled runs use the **morning** topic set (tech/AI news). Time slot can be explicitly set with `TIME_SLOT=morning|evening` for local/manual runs; otherwise it is inferred from UTC time.

### Safety + persistence

- Topic finding, blog generation, validation, image handling, or Blogger errors log clearly and make the job **exit non-zero**.
- Content under **500 words** is rejected and nothing is published; the normal writer targets 700-1000 words.
- Content is not published if topic selection cannot produce a fresh non-repeat topic.
- Failed runs do not mark a topic as used. Check Blogger for a possible server-side ambiguity before retrying a network failure after Blogger accepted a request.
- `used_topics.json` checks exact + too-similar topics against the last 30 successful runs.
- `used_images.json` stores Pixabay image IDs; up to 10 candidates are checked, already-used IDs are skipped, and the best unused tag match is selected.
- A `concurrency` lock prevents simultaneous runs; `cancel-in-progress: false` queues rather than cancelling.
- After success, updated `used_topics.json` + `used_images.json` are committed with message `update used topics [skip ci]`, only if changed.
- OAuth uses only `BLOGGER_TOKEN_JSON` in GitHub; access tokens auto-refresh in memory. No `BLOGGER_CLIENT_SECRET_JSON`, browser, `client_secret.json`, or committed `token.json` is needed in GitHub. Local file-based OAuth still works when `BLOGGER_TOKEN_JSON` is absent.
- Scheduled runs need Blogger API enabled, OAuth consent/scope `https://www.googleapis.com/auth/blogger`, and permission to post to `BLOG_ID`.

## Safety / troubleshooting

- `GROQ_API_KEY is missing`: add it to `.env` or GitHub Secrets.
- `Unknown model`: check `GROQ_MODEL` against models available in your Groq account.
- `client_secret.json was not found`: download a **Desktop app** OAuth client and save it in the project root.
- `BLOG_ID is missing`: check `.env`.
- OAuth `403`: enable Blogger API, add yourself as a test user, verify blog ownership/admin access, and check `BLOG_ID`.
- OAuth token problems: stop the script, move/delete local `token.json`, and authorize again. Never delete `client_secret.json` unless you have a replacement.
- `No matching trending topic found`: broaden `NICHE_KEYWORDS`, `MORNING_KEYWORDS`, or `EVENING_KEYWORDS` in `config.py`, or check internet/RSS access. Scheduled runs fail rather than publishing a repeat/weak topic.
- No image: check `PIXABAY_API_KEY`, try a simpler English keyword, or continue without image.
- Bad JSON: blog generation retries up to three times. No malformed model output is sent to Blogger.
- Repeated title: check `used_topics.json`. Normalized titles/URLs are checked before selection. You can back up and reset this file to `[]` only if you intentionally want repeats.

## Files

```text
app.py                Optional Streamlit local web interface; streamlit run app.py
main.py               CLI + daily pipeline; --publish / --draft / --dry-run
config.py             .env loading, settings, editable niche keywords
topic_finder.py       RSS/search discovery, slot filtering, similarity, history
blog_writer.py        Groq prompt, JSON validation/retries, Hinglish HTML
image_fetcher.py      Pixabay landscape image + attribution + used-image IDs
blogger_publisher.py  Blogger API v3 + OAuth 2.0 + draft/publish
used_topics.json      Topic history (auto-created; commit for scheduling)
used_images.json      Pixabay image IDs (auto-created; commit for scheduling)
output/               Generated HTML (not required in git)
requirements.txt      Python dependencies
.env.example          Safe template for private .env
.gitignore            Excludes secrets, token, venv, generated output
.github/workflows/blog.yml  Mon/Wed/Fri 8 AM IST scheduled GitHub Actions workflow
```
