"""Blogger Agent entry point.

Run one daily post:
    python main.py

Safe local test (no Blogger post; generated HTML is saved in output/):
    python main.py --dry-run

Create an unpublished Blogger draft:
    python main.py --draft

Publish publicly (same as no mode flag, or explicitly):
    python main.py --publish

Unattended GitHub mode:
    POST_MODE=publish|draft  (CLI mode flags override POST_MODE)
    --dry-run always wins and sends nothing to Blogger.
"""

from __future__ import annotations

import argparse
import html
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from blogger_publisher import publish_post
from blog_writer import BlogPost, write_blog
from config import (
    BASE_DIR,
    OUTPUT_DIR,
    PORTFOLIO_AUTHOR,
    PORTFOLIO_URL,
    get_settings,
)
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


def run(dry_run: bool = False, draft: bool = False) -> Path:
    """Run the complete daily pipeline and return the saved HTML path."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    logger.info("Starting Blogger Agent; dry_run=%s draft=%s", dry_run, draft)
    logger.info("Niche: %s", settings.niche)
    logger.info("Project folder: %s", BASE_DIR)

    time_slot = detect_time_slot()
    logger.info("Schedule slot: %s", time_slot)

    # 1. Choose a fresh, not-too-similar topic; strict mode fails rather than
    # silently inventing/repeating weak content. Slot controls morning/evening.
    topic: Topic = find_topic(time_slot=time_slot, strict=True)
    if not topic.title.strip():
        raise RuntimeError("Topic finding returned an empty title.")
    logger.info("Topic selected: %s", topic.title)

    # 2. Write original Hinglish title + HTML body + labels + image keyword.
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
    html_with_image = add_image_to_html(post.html_body, post.image_keyword)

    # 4. On every other post, add Urvashi + portfolio link at the very end.
    include_portfolio = should_include_portfolio()
    html_final = _append_portfolio(html_with_image, include_portfolio)
    logger.info("Portfolio footer included: %s", include_portfolio)

    final_word_count = _html_word_count(html_final)
    if final_word_count < MIN_PUBLISH_WORDS:
        raise RuntimeError(
            f"Final content rejected: only {final_word_count} readable words; "
            f"minimum is {MIN_PUBLISH_WORDS}. Nothing was posted."
        )

    # 5. Save every generated post locally, including dry runs and drafts.
    output_path = _save_html(post.title, html_final)
    logger.info("Saved generated HTML: %s", output_path)

    if dry_run:
        logger.info("DRY RUN: no Blogger API call; nothing was posted.")
        logger.info("Dry run leaves used_topics.json unchanged.")
        return output_path

    # 6. Publish or create draft. `publish_post` prints the final URL on success.
    publish_post(
        title=post.title,
        content=html_final,
        labels=post.labels,
        draft=draft,
    )

    # Record only after writing + optional Pixabay + Blogger all succeeded.
    mark_topic_used(topic, portfolio_promo=include_portfolio, time_slot=time_slot)
    logger.info("Successfully completed %s post.", "draft" if draft else "published")
    return output_path


def _resolve_mode(args: argparse.Namespace) -> str:
    """CLI mode > POST_MODE; GitHub scheduled/manual runs default safely to draft."""
    # Explicit command-line choice always wins, including accidental combinations.
    if getattr(args, "dry_run", False):
        return "dry-run"
    if getattr(args, "draft", False):
        return "draft"
    if getattr(args, "publish", False):
        return "publish"

    requested = (os.getenv("POST_MODE") or "").strip().lower().replace("_", "-")
    in_github = (os.getenv("GITHUB_ACTIONS") or "").strip().lower() == "true"

    if not requested:
        return "draft" if in_github else "publish"
    if requested in {"dry-run", "draft", "publish"}:
        return requested
    raise ValueError(
        f"Invalid POST_MODE={requested!r}; use 'publish' or 'draft' "
        "(local also supports 'dry-run')."
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create and publish one daily Hinglish blog post."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate and save output/*.html; do NOT call Blogger or change topic history.",
    )
    parser.add_argument(
        "--draft",
        action="store_true",
        help="Create an unpublished Blogger draft instead of publishing publicly.",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish publicly; equivalent to no mode flag, but explicit.",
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
        mode = _resolve_mode(args)
        logger.info("Run mode: %s", mode)
        output_path = run(dry_run=mode == "dry-run", draft=mode == "draft")
        if mode == "dry-run":
            print(f"Dry run complete. HTML saved to: {output_path}")
        return 0
    except KeyboardInterrupt:
        logger.error("Stopped by user (Ctrl+C).")
        return 130
    except Exception as exc:
        logger.error("Blogger Agent failed: %s", exc)
        logger.debug("Traceback:", exc_info=True)
        print(
            "\nCheck .env keys, internet connection, OAuth setup, and logs above. "
            "Run `python main.py --dry-run` to test without posting.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
