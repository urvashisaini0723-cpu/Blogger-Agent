# Blogger Agent

A Python project that writes **original English blog posts** and publishes them to **Blogger** through **Gmail SMTP + Blogger Mail-to-Blogger**. The included GitHub Actions workflow posts **every Monday, Wednesday, and Friday at 9:00 AM IST**, even when your laptop is off.

**No Blogger API, OAuth, refresh token, `token.json`, or `client_secret.json` is used anymore.**

## Pipeline

1. Find a fresh topic related to **AI tools, technology news, and student career tips for an Indian audience**, avoiding repeats from `posted_topics.json`. Trending topics come from **SerpAPI Google Trends Trending Now** first, with RSS feeds as fallback.
2. Write a 700-1000 word **English** post with a title, intro, H2 sections, practical tips, FAQ, conclusion, labels, and an English image keyword using Groq.
3. Fetch an optional relevant landscape image from **Pixabay** and insert it at the top with an `<img>` tag + `Image from Pixabay` credit.
4. Add the author + portfolio footer to every other post.
5. Save the final HTML locally in `output/`.
6. Send an HTML email through Gmail SMTP (`smtp.gmail.com`, port `465`, `SMTP_SSL`) to your Blogger Mail-to-Blogger address:
   - **Email subject** = blog title
   - **HTML email body** = blog post content, including the `<img>` tag
7. Save the topic in `posted_topics.json` only after Gmail accepts the email.

**Language:** Every post is written in clear English only — no Hinglish, no Hindi words mixed into English sentences, and no Devanagari script. Trending stories are inspiration only; content is original.

## How Mail-to-Blogger works

Blogger has a built-in **Mail-to-Blogger** feature. Every blog gets a private email address like:

```text
yourname.secretword@blogger.com
```

When Gmail sends an email to that address, Blogger creates a post automatically:

- Subject becomes the post title.
- HTML body becomes the post content.
- Mail-to-Blogger publishes immediately (when "Publish immediately" is enabled in Blogger settings).
- Drafts and labels are **not supported** by Mail-to-Blogger. Labels are still generated and kept in local metadata, but only the title + HTML content are sent.

## Requirements

- Python 3.10+
- A Gmail account with **2-Step Verification** and a **Gmail App Password**
- A Blogger blog with its **Mail-to-Blogger** address
- Groq API key and model name
- SerpAPI key for Google Trends Trending Now topics (RSS fallback works if SerpAPI fails)
- Optional: Pixabay API key for images
- Optional: Google Custom Search API key + CX for topic search

## 1. Blogger Mail-to-Blogger setup

1. Open [Blogger](https://www.blogger.com/) and select your blog.
2. Go to **Settings → Email** (or **Settings → Posts, comments and sharing** depending on Blogger's current UI).
3. Find **Mail-to-Blogger** / **Post using email**.
4. Create or copy the private Blogger email address (looks like `username.secretword@blogger.com`). Save it as `BLOGGER_EMAIL`.
5. Enable **Publish immediately** so emails are published instead of saved as drafts.
6. Keep this address private. Anyone who knows it may be able to post to your blog.

## 2. Gmail App Password setup

1. Open your Google Account → **Security**.
2. Enable **2-Step Verification** if it is not already on.
3. Go to **2-Step Verification → App passwords** (or Google Account → Security → App passwords).
4. Create an app password named `Blogger Agent`.
5. Copy the 16-character password. Save it as `GMAIL_APP_PASSWORD` (spaces are okay; the code removes them).
6. `GMAIL_ADDRESS` is the Gmail address sending the email.

**Do not use your normal Gmail password.** It will not work with SMTP login.

## 3. Local setup

```bash
cd "Blogger Agent"
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

On Windows PowerShell:

```powershell
.\venv\Scripts\Activate.ps1
Copy-Item .env.example .env
```

Fill in `.env`:

```dotenv
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b
SERPAPI_API_KEY=your_serpapi_key
PIXABAY_API_KEY=your_pixabay_key_optional

GMAIL_ADDRESS=you@gmail.com
GMAIL_APP_PASSWORD=your_16_char_app_password
BLOGGER_EMAIL=yourname.secretword@blogger.com

NICHE=AI tools, technology news, student career tips for an Indian audience
TREND_REGION=IN

# Optional Google Custom Search fallback
GOOGLE_API_KEY=
GOOGLE_CX=
```

`.env` is git-ignored. **Never commit it.** `.env.example` is only a safe template.

## 4. Local test commands

Safe generation test (no email sent, `posted_topics.json` unchanged):

```bash
python main.py --dry-run
```

Generated HTML is saved in `output/`. Check that the title, content, image `<img>` tag, and footer look correct.

Gmail login test (logs in to `smtp.gmail.com:465` but sends **no email**):

```bash
python main.py --check-email
```

Send a real post to Blogger:

```bash
python main.py
```

The script prints clear timestamped logs. If anything fails, it prints a clear error and exits non-zero, so GitHub Actions shows the problem in the log.

## 5. GitHub Actions automation

The workflow is `.github/workflows/blog.yml`.

### Schedule

```yaml
on:
  schedule:
    # GitHub Actions cron is UTC. 03:30 UTC = 09:00 AM IST.
    # 1,3,5 = Monday, Wednesday, Friday.
    - cron: "30 3 * * 1,3,5"
  workflow_dispatch:
    inputs:
      mode:
        default: "dry-run"
        type: choice
        options: [dry-run, publish, check-email]
```

- Runs **every Monday, Wednesday, and Friday at 9:00 AM IST** (`30 3 * * 1,3,5` in UTC).
- Runs in the cloud, so your PC can be **on or off** — GitHub starts the job.
- GitHub cron can be delayed by a few minutes during busy periods. If a `schedule` event fires late on another day, `main.py` skips it automatically (manual `publish` runs are never blocked).
- Scheduled workflows only run from the repository's **default branch**.
- `workflow_dispatch` lets you test manually from the **Actions** tab.

### Push the project

```bash
git add app.py main.py config.py topic_finder.py blog_writer.py image_fetcher.py email_publisher.py requirements.txt README.md .env.example .gitignore posted_topics.json used_images.json .github
git commit -m "Switch to Gmail SMTP Mail-to-Blogger automation"
git push
```

Do **not** add `.env`, `token.json`, `client_secret.json`, `venv/`, or `output/`. They are already in `.gitignore`.

### Add GitHub repository secrets

Go to **GitHub repo → Settings → Secrets and variables → Actions → New repository secret**.

**Required**

- `GMAIL_ADDRESS` — sender Gmail address
- `GMAIL_APP_PASSWORD` — 16-character Gmail App Password
- `BLOGGER_EMAIL` — private Blogger Mail-to-Blogger address
- `GROQ_API_KEY` — Groq API key
- `SERPAPI_API_KEY` — SerpAPI key for Google Trends Trending Now topics

**Optional**

- `PIXABAY_API_KEY` — for images; without it posts are sent without an image
- `GROQ_MODEL` — blank uses project default `openai/gpt-oss-120b`
- `NICHE` — blog niche; blank uses project default
- `TREND_REGION` — default `IN`
- `GOOGLE_API_KEY` + `GOOGLE_CX` — optional Google Custom Search fallback
- `AUTHOR_NAME` — default `Urvashi`
- `PORTFOLIO_URL` — default `https://portfolio-urvashi11.vercel.app/`

The workflow passes secrets through environment variables using `${{ secrets.NAME }}`. Nothing is hardcoded in the script.

### Workflow test steps

1. Push the repo.
2. Open the repo on GitHub → **Actions**.
3. Select **Blogger Agent - Mon/Wed/Fri 9 AM IST**.
4. Click **Run workflow**.
5. First choose **`dry-run`** → Run. This checks topic finding, Groq writing, Pixabay image, and content validation without sending email.
6. Then choose **`check-email`** → Run. This checks Gmail SMTP login without sending a post.
7. Finally choose **`publish`** → Run. Check Blogger after a minute for the new post.
8. Confirm the workflow's final step committed `posted_topics.json` (and `used_images.json` if an image was used) and pushed it to the repo.

### Permissions

The workflow has:

```yaml
permissions:
  contents: write
```

This is required to commit and push the updated `posted_topics.json` and `used_images.json` after a successful post. If your branch has protection rules, allow GitHub Actions to push to the default branch or the last step will fail.

### Concurrency

```yaml
concurrency:
  group: blogger-agent-${{ github.ref }}
  cancel-in-progress: false
```

Only one run updates history at a time. Queued runs wait instead of cancelling each other.

## Topic history and no repeats

`posted_topics.json` is the record of already posted topics. Each entry stores:

```json
{
  "topic": "...",
  "title": "...",
  "source": "...",
  "url": "...",
  "date": "...",
  "portfolio_promo": true,
  "time_slot": "morning"
}
```

- Exact titles, normalized titles, source URLs, and too-similar titles (last 30 posts) are rejected.
- `--dry-run` and `check-email` never change `posted_topics.json` or `used_images.json`.
- The topic is saved only after Gmail accepts the email.
- The workflow commits and pushes `posted_topics.json` and `used_images.json` after each successful publish.
- If all feeds fail to produce a fresh topic, the script fails instead of posting a repeat.

`used_images.json` stores previously used Pixabay image IDs so the same image is not reused.

## Portfolio footer

Every **other** successful post ends with a clickable author + portfolio line:

```html
<p>Urvashi | Portfolio: <a href="https://portfolio-urvashi11.vercel.app/" target="_blank" rel="noopener">https://portfolio-urvashi11.vercel.app/</a></p>
```

`posted_topics.json` records `portfolio_promo: true/false` so alternation continues across scheduled days.

## Streamlit UI (optional)

```bash
streamlit run app.py
```

The UI lets you find topics, generate and edit a post, preview HTML, regenerate with instructions, change the Pixabay image, and click **Send via Gmail**. The sidebar shows the previously posted topics from `posted_topics.json`.

The UI always sends immediately via Gmail; Blogger drafts are not available through Mail-to-Blogger.

## Troubleshooting

- **`Missing required secret: ...`** in Actions: add that secret under Settings → Secrets and variables → Actions.
- **Gmail authentication failed (535)**: `GMAIL_APP_PASSWORD` is wrong, the account does not have 2-Step Verification, or you used the normal Gmail password. Create a fresh 16-character App Password.
- **Could not connect to `smtp.gmail.com:465`**: outbound port 465 is blocked or there is no internet access. The script retries transient network errors up to 3 times.
- **Workflow succeeds, email sent, but no Blogger post**:
  - Gmail SMTP accepts mail even for a wrong `@blogger.com` address and only bounces it later, so a green workflow does not prove the address is correct.
  - Check `BLOGGER_EMAIL` (in GitHub Secrets **and** local `.env`) is the exact Mail-to-Blogger address copied from Blogger **Settings → Email → Post using email**. It looks like `username.secretword@blogger.com` (it has a dot before the secret part). Your normal Gmail or just `username@blogger.com` will not work.
  - Confirm **Publish immediately** is enabled in Blogger's email settings; otherwise posts are saved under Blogger **Posts → Drafts**.
  - Check the sender Gmail's **Sent** folder and **Inbox** for a bounce ("Address not found" / "Delivery incomplete").
  - Wait a few minutes; Blogger sometimes delays email publishing.
- **`GROQ_API_KEY is missing`** or **`GROQ_API_KEY` model errors**: check the key/model in `.env` or GitHub secrets.
- **SerpAPI fails**: the script logs a clear warning (API key is redacted) and continues with Google Trends/Google News RSS. Check `SERPAPI_API_KEY` and your SerpAPI plan/quota.
- **No image in the post**: check `PIXABAY_API_KEY`; the post is still sent without an image.
- **No fresh topic**: all matching trending stories may already be used. Broaden `NICHE_KEYWORDS` / slot keywords in `config.py` or wait for fresh news.
- **Weak content rejected**: content under 500 readable words is never sent. Groq retries malformed/short output automatically.
- **Repeat topic**: check `posted_topics.json`. Reset it to `[]` only if you intentionally want repeats.
- **Push rejected in Actions**: branch protection is blocking the workflow; allow `contents: write` pushes from Actions or merge the history manually.

## Security

- `.env` and `.env.*` are git-ignored (except `.env.example`).
- `token.json`, `client_secret*.json`, `*.json.bak`, and `.streamlit/secrets.toml` are git-ignored.
- No OAuth secrets or Blogger API credentials are needed or read.
- GitHub secrets are only exposed as environment variables inside the workflow run.
- This project previously stored `used_topics.json`; it has been renamed to `posted_topics.json` with the history preserved.

## Files

```text
app.py                      Optional Streamlit local interface
main.py                     Entry point; --dry-run / --check-email / publish
config.py                   .env loading, settings, keyword pools
topic_finder.py             RSS/search discovery, similarity checks, topic history
blog_writer.py              Groq prompt, JSON validation, English HTML
image_fetcher.py            Pixabay image fetch + attribution + used image IDs
email_publisher.py          Gmail SMTP (SMTP_SSL 465) -> Blogger Mail-to-Blogger
posted_topics.json          Record of posted topics (committed by workflow)
used_images.json            Record of used Pixabay image IDs (committed)
output/                     Generated local HTML (git-ignored)
requirements.txt            Python dependencies
.env.example                Safe template for private .env
.gitignore                  Excludes secrets and generated output
.github/workflows/blog.yml  Mon/Wed/Fri 9 AM IST workflow + manual dispatch
```
