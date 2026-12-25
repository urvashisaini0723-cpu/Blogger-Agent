"""Fetch one relevant landscape image from Pixabay (optional, failure-safe).

Pixabay API docs: https://pixabay.com/api/docs/
Images are inserted at the top with alt text and the credit line
"Image from Pixabay". If no key/image/image request is available, the original
HTML body is returned unchanged.
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
from typing import Any

import requests

from config import USED_IMAGES_FILE, get_settings

logger = logging.getLogger(__name__)

PIXABAY_API_URL = "https://pixabay.com/api/"
CREDIT_TEXT = "Image from Pixabay"
MAX_ATTEMPTS = 3
DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
IMAGE_HEADERS = {"User-Agent": "BloggerAgent/1.0"}

def _pick_image_url(hit: dict[str, Any]) -> str | None:
    """Prefer an image URL that actually returns HTTP 200, smallest first.

    Pixabay full-size URLs can occasionally be rate-limited. A smaller relevant
    image is better than a broken image; if checks fail, retain a Pixabay URL
    and let the browser try rather than blocking the post.
    """
    fields = ("previewURL", "webformatURL", "largeImageURL", "fullHDURL")
    candidates = [str(hit.get(field)).strip() for field in fields if hit.get(field)]
    if not candidates:
        return None

    for url in candidates:
        response = None
        try:
            response = requests.get(
                url, headers=IMAGE_HEADERS, timeout=15, stream=True
            )
            if response.status_code == 200:
                content_type = response.headers.get("Content-Type", "")
                if not content_type or content_type.lower().startswith("image/"):
                    return url
        except requests.RequestException:
            pass
        finally:
            if response is not None:
                response.close()

    return candidates[0]

def _get_json_with_retries(
    url: str, params: dict[str, Any], timeout: int = 20, attempts: int = MAX_ATTEMPTS
) -> dict[str, Any]:
    """GET JSON with retries; caller decides whether failure is fatal."""
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(url, params=params, timeout=timeout)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("Pixabay returned non-object JSON")
            return data
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            status = None
            if isinstance(exc, requests.RequestException) and exc.response is not None:
                status = exc.response.status_code
            if status is not None and 400 <= status < 500 and status != 429:
                raise
            if attempt == attempts:
                raise
            wait_seconds = 1.5 * attempt
            logger.warning(
                "Pixabay request failed (attempt %s/%s): %s; retrying in %.1fs",
                attempt,
                attempts,
                exc,
                wait_seconds,
            )
            time.sleep(wait_seconds)
    raise RuntimeError(f"Pixabay request failed: {last_error}")  # pragma: no cover


def _image_id_string(value: Any) -> str:
    """Normalize scalar or dictionary history entries to a Pixabay ID string."""
    if isinstance(value, dict):
        value = value.get("id") or value.get("image_id") or value.get("pixabay_id") or ""
    return str(value or "").strip()


def _json_image_id(value: Any) -> int | str:
    """Store numeric Pixabay IDs as integers; tolerate non-numeric IDs."""
    text = _image_id_string(value)
    try:
        return int(text)
    except ValueError:
        return text


def _read_used_image_entries() -> list[Any]:
    """Read used_images.json; auto-create it and recover readable history safely."""
    if not USED_IMAGES_FILE.exists():
        USED_IMAGES_FILE.parent.mkdir(parents=True, exist_ok=True)
        USED_IMAGES_FILE.write_text("[]\n", encoding="utf-8")
        return []

    try:
        data = json.loads(USED_IMAGES_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read %s (%s); checking only newly selected IDs.", USED_IMAGES_FILE, exc)
        return []
    return data if isinstance(data, list) else []


def _record_used_image_id(image_id: Any) -> None:
    """Append one Pixabay ID once; never reuse it in later runs."""
    id_text = _image_id_string(image_id)
    if not id_text:
        return
    existing = _read_used_image_entries()
    used_ids = {_image_id_string(entry) for entry in existing if _image_id_string(entry)}
    if id_text in used_ids:
        return
    existing.append(_json_image_id(id_text))
    USED_IMAGES_FILE.parent.mkdir(parents=True, exist_ok=True)
    USED_IMAGES_FILE.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")


def _keyword_tokens(value: str) -> set[str]:
    """Simple words used to score a Pixabay `tags` string against the keyword."""
    stop_words = {"a", "an", "and", "for", "in", "of", "on", "the", "to", "with"}
    return {
        token
        for token in re.findall(r"[a-z0-9]+", value.lower())
        if len(token) > 1 and token not in stop_words
    }


def _tag_match_score(hit: dict[str, Any], keyword: str) -> int:
    """Score candidate tags; ties keep Pixabay's original order (`max` picks first)."""
    tag_text = str(hit.get("tags") or "")
    keyword_tokens = _keyword_tokens(keyword)
    tag_tokens = _keyword_tokens(tag_text.replace(",", " "))
    if not keyword_tokens:
        return 0

    matches = keyword_tokens & tag_tokens
    score = len(matches)
    if keyword.lower().strip() in tag_text.lower():
        score += len(keyword_tokens)
    return score


def _is_landscape(hit: dict[str, Any]) -> bool:
    """Pixabay orientation is requested; real dimensions break ties when known."""
    try:
        width = int(hit.get("imageWidth") or hit.get("webformatWidth") or 0)
        height = int(hit.get("imageHeight") or hit.get("webformatHeight") or 0)
    except (TypeError, ValueError):
        return True
    return not (width and height) or width >= height


def fetch_image(keyword: str, record_used: bool = True) -> dict[str, str] | None:
    """Return one unused horizontal Pixabay photo for `keyword`, or None.

    Fetch up to ten candidates. Skip Pixabay IDs in used_images.json and choose
    the first unused landscape candidate with the best tag match. Selected IDs
    are appended once unless `record_used=False` (used by dry runs). Returned
    keys include `url`, `alt`, `page_url`, `keyword`, `id`. A missing
    key/image/accessible URL simply means no image.
    """
    keyword = re_safe_keyword(keyword)
    if not keyword:
        logger.info("No image keyword; continuing without an image.")
        return None

    settings = get_settings()
    if not settings.pixabay_api_key:
        logger.info("PIXABAY_API_KEY is not set; continuing without an image.")
        return None

    params = {
        "key": settings.pixabay_api_key,
        "q": keyword[:100],
        "image_type": "photo",
        "orientation": "horizontal",  # Pixabay calls this landscape layout.
        "safesearch": "true",
        "page": 1,
        # Ask for more than the top 10 so older posts do not exhaust a keyword.
        "per_page": 50,
    }

    try:
        data = _get_json_with_retries(PIXABAY_API_URL, params=params)
        raw_hits = [hit for hit in (data.get("hits") or [])[:50] if isinstance(hit, dict)]
        if not raw_hits:
            logger.info("No Pixabay image found for %r; continuing without image.", keyword)
            return None

        used_ids = {_image_id_string(entry) for entry in _read_used_image_entries() if _image_id_string(entry)}
        unused: list[dict[str, Any]] = []
        for hit in raw_hits:
            image_id = _image_id_string(hit.get("id"))
            if not image_id:
                logger.info("Skipping Pixabay candidate without an ID.")
                continue
            if image_id in used_ids:
                logger.info("Skipping already-used Pixabay image ID %s.", image_id)
                continue
            unused.append(hit)

        if not unused:
            logger.info("All matching Pixabay candidates were already used; continuing without image.")
            return None

        landscape = [hit for hit in unused if _is_landscape(hit)]
        pool = landscape or unused
        # `max` returns the first best-scoring candidate, preserving Pixabay order.
        hit = max(pool, key=lambda candidate: _tag_match_score(candidate, keyword))
        image_id = _image_id_string(hit.get("id"))
        image_url = _pick_image_url(hit)
        if not image_url:
            logger.info("Pixabay hit had no usable image URL; continuing without image.")
            return None

        tags = str(hit.get("tags") or "").strip()
        alt = keyword or tags  # Concise alt, not Pixabay's long tag list.
        if DEVANAGARI_RE.search(alt):
            alt = keyword

        if record_used:
            _record_used_image_id(image_id)
        else:
            logger.info("Dry run: not saving Pixabay image ID %s.", image_id)
        logger.info("Selected unused Pixabay image ID %s (tag score %s).", image_id, _tag_match_score(hit, keyword))
        return {
            "url": str(image_url),
            "alt": alt[:180],
            "page_url": str(hit.get("pageURL") or ""),
            "keyword": keyword,
            "id": image_id,
        }
    except Exception as exc:  # Images are optional; never block the blog post.
        logger.warning("Could not fetch Pixabay image for %r: %s", keyword, exc)
        return None


def re_safe_keyword(keyword: str) -> str:
    """Normalize whitespace in an image query; keep it short and harmless."""
    return " ".join(str(keyword or "").replace("\n", " ").split()).strip()[:100]


def image_html(image: dict[str, str], alt_override: str | None = None) -> str:
    """Render safe image markup + the required credit line."""
    src = html.escape(image["url"], quote=True)
    alt = html.escape(alt_override or image.get("alt") or image.get("keyword") or "Blog image", quote=True)
    return (
        f'<p><img src="{src}" alt="{alt}"></p>\n'
        f"<p>{CREDIT_TEXT}</p>\n"
    )


def add_image_to_html(html_body: str, keyword: str, record_used: bool = True) -> str:
    """Insert a Pixabay image at the top when one can be found."""
    image = fetch_image(keyword, record_used=record_used)
    if not image:
        return html_body
    logger.info("Inserting Pixabay image for keyword %r.", keyword)
    return image_html(image, alt_override=image.get("alt")) + html_body
