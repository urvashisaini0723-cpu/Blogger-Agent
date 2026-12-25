"""Blogger Agent entry point.

Run one blog post and send it to Blogger via Gmail SMTP (Mail-to-Blogger):
    python main.py

Safe local test (no email sent; generated HTML is saved in output/):
    python main.py --dry-run

Verify Gmail login without sending an email:
    python main.py --check-email

GitHub Actions runs `python main.py` every Monday, Wednesday, and Friday at
08:00 IST (02:30 UTC), even when your PC is off.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from blog_writer import BlogPost, write_blog
from config import (
    BASE_DIR,
    OUTPUT_DIR,
    PORTFOLIO_AUTHOR,
    PORTFOLIO_URL,
    POSTED_TOPICS_FILE,
    get_settings,
)
from email_publisher import check_email_login, send_post
from image_fetcher import add_image_to_html
from topic_finder import (
    Topic,
    detect_time_slot,
    find_topic,
    mark_topic_used,
    should_include_portfolio,
)

logger = logging.getLogger(__name__)

MIN_PUBLISH_WORDS = 500

# India has no DST, so a fixed offset is enough and needs no tz database.
IST = timezone(timedelta(hours=5, minutes=30))
SCHEDULED_WEEKDAYS = {0, 2, 4}  # Monday, Wednesday, Friday (IST)


def _is_off_day_scheduled_run() -> bool:
    """True when a GitHub `schedule` event fires on a non-posting day.

    GitHub cron can be delayed and occasionally fires on the next day. Without
    this guard a late Tuesday run of the old daily schedule could publish an
    unwanted post, so scheduled runs are only allowed on Mon/Wed/Fri (IST).
    Manual `workflow_dispatch` runs are never blocked.
    """
    if os.getenv("GITHUB_EVENT_NAME", "").strip().lower() != "schedule":
        return False
    return datetime.now(IST).weekday() not in SCHEDULED_WEEKDAYS


def _already_posted_today() -> bool:
    """True when a scheduled run already published a post today (IST).

    GitHub sometimes delays or retries `schedule` events on the same day.
    Skipping a second scheduled run on the same IST day avoids duplicate blog
    posts, including when a post was already sent manually as a catch-up.
    Manual workflow runs are never blocked by this check.
    """
    if os.getenv("GITHUB_EVENT_NAME", "").strip().lower() != "schedule":
        return False
    if not POSTED_TOPICS_FILE.exists():
        return False
    try:
        entries = json.loads(POSTED_TOPICS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(entries, list):
        return False
    today = datetime.now(IST).date()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_date = str(entry.get("date") or "").strip()
        if not raw_date:
            continue
        try:
            posted_at = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
        except ValueError:
            continue
        if posted_at.tzinfo is None:
            posted_at = posted_at.replace(tzinfo=timezone.utc)
        if posted_at.astimezone(IST).date() == today:
            return True
    return False


def _html_word_count(html_body: str) -> int:
    """Count readable words after removing HTML tags/entities; safety check."""
    text = re.sub(r"<[^>]+>", " ", html_body or "")
    text = html.unescape(text)
    return len(re.findall(r"\b[\w']+\b", text, flags=re.UNICODE))


def _slugify(text: str, max_length: int = 60) -> str:
    """Create a safe short filename slug."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_length].strip("-") or "blog-post"


def _append_portfolio(html_body: str, include_portfolio: bool) -> str:
    """Append name + portfolio link at the very end of every other post."""
    if not include_portfolio:
        return html_body

    author = html.escape(PORTFOLIO_AUTHOR)
    portfolio_url = html.escape(PORTFOLIO_URL, quote=True)
    visible_url = html.escape(PORTFOLIO_URL)
    footer = (
        f'<p>{author} | Portfolio: '
        f'<a href="{portfolio_url}" target="_blank" rel="noopener">{visible_url}</a></p>'
    )
    return html_body.rstrip() + "\n" + footer


def _save_html(title: str, html_body: str) -> Path:
    """Save generated HTML in output/ with date + title in the filename."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    output_path = OUTPUT_DIR / f"{timestamp}-{_slugify(title)}.html"
    output_path.write_text(html_body.strip() + "\n", encoding="utf-8")
    return output_path


def run(dry_run: bool = False) -> Path:
    """Run the complete posting pipeline and return the saved HTML path."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    logger.info("Starting Blogger Agent; dry_run=%s", dry_run)
    logger.info("Niche: %s", settings.niche)
    logger.info("Project folder: %s", BASE_DIR)

    time_slot = detect_time_slot()
    logger.info("Schedule slot: %s", time_slot)

    # 1. Choose a fresh, not-too-similar topic; strict mode fails rather than
    # silently inventing/repeating weak content.
    topic: Topic = find_topic(time_slot=time_slot, strict=True)
    if not topic.title.strip():
        raise RuntimeError("Topic finding returned an empty title.")
    logger.info("Topic selected: %s", topic.title)

    # 2. Write original English title + HTML body + labels + image keyword.
    post: BlogPost = write_blog(topic)
    if not post.title.strip():
        raise RuntimeError("Groq returned an empty blog title.")
    if not post.html_body.strip():
        raise RuntimeError("Groq returned an empty blog body.")
    if not post.labels:
        raise RuntimeError("Groq returned no blog labels.")

    generated_word_count = _html_word_count(post.html_body)
    logger.info("Generated readable word count: %s", generated_word_count)
    if generated_word_count < MIN_PUBLISH_WORDS:
        raise RuntimeError(
            f"Weak/empty blog rejected: {generated_word_count} words; "
            f"minimum is {MIN_PUBLISH_WORDS}. Nothing was posted."
        )
    logger.info("Blog title: %s", post.title)
    logger.info("Labels: %s", ", ".join(post.labels))
    logger.info("Pixabay image keyword: %s", post.image_keyword)

    # 3. Add a relevant landscape image at the top. Failure is not fatal.
    # Dry runs must not consume/record a Pixabay image ID.
    html_with_image = add_image_to_html(
        post.html_body,
        post.image_keyword,
        record_used=not dry_run,
    )

    # 4. On every other post, add author + portfolio link at the very end.
    include_portfolio = should_include_portfolio()
    html_final = _append_portfolio(html_with_image, include_portfolio)
    logger.info("Portfolio footer included: %s", include_portfolio)

    final_word_count = _html_word_count(html_final)
    if final_word_count < MIN_PUBLISH_WORDS:
        raise RuntimeError(
            f"Final content rejected: only {final_word_count} readable words; "
            f"minimum is {MIN_PUBLISH_WORDS}. Nothing was posted."
        )

    # 5. Save every generated post locally, including dry runs.
    output_path = _save_html(post.title, html_final)
    logger.info("Saved generated HTML: %s", output_path)

    if dry_run:
        logger.info("DRY RUN: no email sent; nothing was posted to Blogger.")
        logger.info("Dry run leaves posted_topics.json unchanged.")
        return output_path

    # 6. Send via Gmail SMTP to Blogger's Mail-to-Blogger address.
    # Subject = title, HTML body = post content (including the <img> tag).
    send_post(
        title=post.title,
        content=html_final,
        labels=post.labels,
    )

    # 7. Record the topic only after the email was accepted by Gmail.
    try:
        mark_topic_used(
            topic,
            portfolio_promo=include_portfolio,
            time_slot=time_slot,
        )
        logger.info("Recorded posted topic in posted_topics.json.")
    except Exception as exc:
        # The post is already sent; failing the whole job here could cause a
        # duplicate post on the next run. Make the problem very visible instead.
        logger.error("Post was sent, but saving posted_topics.json failed: %s", exc)
        logger.error("Add this topic manually to posted_topics.json: %s", topic.title)

    logger.info("Successfully sent post to Blogger via Gmail.")
    return output_path


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create and send one English blog post to Blogger via Gmail."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Generate and save output/*.html; do NOT send email or change "
            "posted_topics.json."
        ),
    )
    parser.add_argument(
        "--check-email",
        action="store_true",
        help="Log in to Gmail SMTP to verify credentials; do NOT send an email.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        if args.check_email:
            check_email_login()
            print("Gmail SMTP login successful. No email was sent.")
            return 0

        if not args.dry_run and _is_off_day_scheduled_run():
            logger.info(
                "Scheduled run skipped: today is %s IST. Posts are scheduled "
                "only on Monday, Wednesday, and Friday.",
                datetime.now(IST).strftime("%A"),
            )
            return 0

        if not args.dry_run and _already_posted_today():
            logger.info(
                "Scheduled run skipped: a post was already published today (%s IST).",
                datetime.now(IST).date().isoformat(),
            )
            return 0

        mode = "dry-run" if args.dry_run else "publish via Gmail"
        logger.info("Run mode: %s", mode)
        output_path = run(dry_run=args.dry_run)
        if args.dry_run:
            print(f"Dry run complete. HTML saved to: {output_path}")
        else:
            print(f"Post sent to Blogger via Gmail. Local HTML: {output_path}")
        return 0
    except KeyboardInterrupt:
        logger.error("Stopped by user (Ctrl+C).")
        return 130
    except Exception as exc:
        logger.exception("Blogger Agent failed: %s", exc)
        print(
            "\nCheck GMAIL_ADDRESS, GMAIL_APP_PASSWORD, BLOGGER_EMAIL, "
            "GROQ_API_KEY, PIXABAY_API_KEY, and other .env / GitHub secrets.\n"
            "Run `python main.py --dry-run` to test generation without sending email.\n"
            "Run `python main.py --check-email` to test Gmail login only.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
