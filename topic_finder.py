"""Find one fresh, niche-related topic for today's blog post.

Primary trending sources:
  * SerpAPI Google Trends Trending Now (when SERPAPI_API_KEY is set)
  * Google Trends daily trending RSS for India (geo=IN)
  * Google News RSS for India in English and Hindi

Optional fallbacks:
  * Google News RSS keyword searches (maximum two requests per run)
  * Google Custom Search API, if GOOGLE_API_KEY and GOOGLE_CX are set
  * Groq, asked for one original topic idea
  * A small local topic list, only if everything else fails

Already used topics are read from `posted_topics.json`. This module never marks a
topic as used; `main.py` calls `mark_topic_used()` only after a successful run.
"""

from __future__ import annotations

import difflib
import html
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote_plus

import requests

from config import (
    EVENING_KEYWORDS,
    EVENING_SEARCH_TERMS,
    MORNING_KEYWORDS,
    MORNING_SEARCH_TERMS,
    NICHE_KEYWORDS,
    NICHE_SEARCH_TERMS,
    POSTED_TOPICS_FILE,
    Settings,
    get_settings,
)

logger = logging.getLogger(__name__)

GOOGLE_TRENDS_RSS = "https://trends.google.com/trending/rss?geo=IN"
GOOGLE_NEWS_EN_RSS = "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"
GOOGLE_NEWS_HI_RSS = "https://news.google.com/rss?hl=hi&gl=IN&ceid=IN:hi"
GOOGLE_NEWS_SEARCH_RSS = "https://news.google.com/rss/search"
GOOGLE_CUSTOM_SEARCH_URL = "https://www.googleapis.com/customsearch/v1"
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
SERPAPI_SEARCH_URL = "https://serpapi.com/search.json"

RSS_HEADERS = {
    "User-Agent": "BloggerAgent/1.0 (daily personal blog; RSS reader)",
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
}

@dataclass
class Topic:
    """A trending story or generated idea that can inspire a blog post."""

    title: str
    source: str = ""
    url: str = ""
    published: str = ""
    snippet: str = ""
    matched_keyword: str = ""


# ---------------------------------------------------------------------------
# Small network and parsing helpers
# ---------------------------------------------------------------------------

def _requests_get(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
    attempts: int = 3,
) -> requests.Response:
    """GET a URL with short retries for temporary network/server failures."""
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(
                url,
                params=params,
                headers={**RSS_HEADERS, **(headers or {})},
                timeout=timeout,
            )
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_error = exc
            status = exc.response.status_code if exc.response is not None else None
            # Do not retry permanent errors such as 400/403/404.
            if status is not None and 400 <= status < 500 and status != 429:
                raise
            if attempt == attempts:
                raise
            wait_seconds = 1.5 * attempt
            logger.warning(
                "Network request failed (attempt %s/%s): %s; retrying in %.1fs",
                attempt,
                attempts,
                exc,
                wait_seconds,
            )
            time.sleep(wait_seconds)
    # Keep type checkers happy; requests.get either returns or raises above.
    raise RuntimeError(f"Request failed: {last_error}")


def _requests_post(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout: int = 60,
    attempts: int = 3,
) -> requests.Response:
    """POST JSON with retries for transient failures."""
    for attempt in range(1, attempts + 1):
        try:
            response = requests.post(url, json=payload, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status is not None and 400 <= status < 500 and status != 429:
                raise
            if attempt == attempts:
                raise
            wait_seconds = 1.5 * attempt
            logger.warning(
                "Request failed (attempt %s/%s): %s; retrying in %.1fs",
                attempt,
                attempts,
                exc,
                wait_seconds,
            )
            time.sleep(wait_seconds)
    raise RuntimeError("Request failed after retries")  # pragma: no cover


def _strip_html(value: str | None) -> str:
    """Convert simple HTML in RSS descriptions to plain text."""
    text = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _clean_headline(value: str | None) -> str:
    """Trim whitespace and remove a trailing ' - Publisher' from RSS titles."""
    title = re.sub(r"\s+", " ", html.unescape(value or "")).strip()
    if " - " in title:
        head, tail = title.rsplit(" - ", 1)
        if head.strip() and len(tail.strip()) <= 60:
            title = head.strip()
    return title


def _text(item: ET.Element, name: str) -> str:
    """Return text from an RSS child element, including simple namespaces."""
    node = item.find(name)
    if node is None:
        for child in item.iter():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == name:
                node = child
                break
    if node is None:
        return ""
    return (node.text or "").strip()


def _parse_rss(xml_text: str, source_name: str) -> list[Topic]:
    """Parse normal RSS 2.0 items into Topic objects."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("Could not parse RSS from %s: %s", source_name, exc)
        return []

    topics: list[Topic] = []
    for item in root.iter("item"):
        title = _clean_headline(_text(item, "title"))
        if not title:
            continue

        link = _text(item, "link")
        published = (
            _text(item, "pubDate")
            or _text(item, "published")
            or _text(item, "updated")
            or _text(item, "date")
        )
        snippet = _strip_html(_text(item, "description") or _text(item, "summary"))
        if not snippet:
            # Google Trends often puts related-news snippets in namespaced tags.
            for child in item.iter():
                tag = child.tag.rsplit("}", 1)[-1]
                if tag in {"news_item_snippet", "snippet"} and child.text:
                    snippet = _strip_html(child.text)
                    break

        item_source = _text(item, "source") or source_name
        topics.append(
            Topic(
                title=title,
                source=item_source,
                url=link,
                published=published,
                snippet=snippet[:700],
            )
        )
    return topics


def _fetch_rss(
    url: str,
    source_name: str,
    *,
    params: dict[str, Any] | None = None,
) -> list[Topic]:
    """Fetch one RSS feed; return an empty list instead of stopping the run."""
    try:
        response = _requests_get(url, params=params)
        return _parse_rss(response.text, source_name)
    except Exception as exc:  # A broken trending source should not kill the post.
        logger.warning("Could not read %s RSS feed: %s", source_name, exc)
        return []


def _published_timestamp(topic: Topic) -> float:
    """Best-effort timestamp used to prefer the freshest story."""
    raw = topic.published.strip()
    if not raw:
        return 0.0

    try:
        parsed = parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        pass

    # A few Google/CSE variants use ISO-8601 timestamps.
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _dedupe(topics: list[Topic]) -> list[Topic]:
    """Remove duplicate headlines/URLs while preserving freshness order."""
    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    unique: list[Topic] = []
    for topic in topics:
        title_key = _normalize_topic(topic.title)
        url_key = topic.url.strip().lower()
        if title_key and title_key in seen_titles:
            continue
        if url_key and url_key in seen_urls:
            continue
        if title_key:
            seen_titles.add(title_key)
        if url_key:
            seen_urls.add(url_key)
        unique.append(topic)
    return unique


# ---------------------------------------------------------------------------
# Niche matching
# ---------------------------------------------------------------------------

def match_niche_keyword(value: str, keywords: list[str] | None = None) -> str | None:
    """Return the first configured keyword found in `value`, if any."""
    haystack = value.lower()
    keyword_list = NICHE_KEYWORDS if keywords is None else keywords
    for keyword in keyword_list:
        keyword = keyword.strip().lower()
        if not keyword:
            continue
        # Word boundaries prevent 'AI' from matching words such as 'said'.
        pattern = r"\b" + re.escape(keyword) + r"\b"
        if re.search(pattern, haystack, flags=re.IGNORECASE):
            return keyword
    return None


def detect_time_slot(time_slot: str | None = None) -> str:
    """Return `morning` or `evening`, honoring explicit/env schedule hints.

    The GitHub schedule runs at 02:30 UTC (08:00 AM IST), so scheduled runs
    always use `morning`. UTC hour 12 splits other/manual runs sensibly.
    """
    explicit = (time_slot or os.getenv("TIME_SLOT") or "").strip().lower()
    if explicit in {"morning", "evening"}:
        return explicit
    return "morning" if datetime.now(timezone.utc).hour < 12 else "evening"


def _slot_keywords(time_slot: str | None) -> list[str]:
    slot = detect_time_slot(time_slot)
    return MORNING_KEYWORDS if slot == "morning" else EVENING_KEYWORDS


def _slot_description(time_slot: str | None) -> str:
    if detect_time_slot(time_slot) == "morning":
        return "morning tech/AI news"
    return "evening student career tips or free AI tools"


def _matching_unused(
    topics: list[Topic], used_entries: list[Any], time_slot: str | None = None
) -> list[Topic]:
    """Filter to slot-related, not-previously-used topics; freshest first."""
    matching: list[Topic] = []
    keywords = _slot_keywords(time_slot)
    for topic in _unused(topics, used_entries):
        # Require a niche keyword in the actual headline. Matching only a
        # snippet can accidentally pick an unrelated story from a news cluster.
        match = match_niche_keyword(topic.title, keywords)
        if match:
            topic.matched_keyword = match
            matching.append(topic)
    matching.sort(key=_published_timestamp, reverse=True)
    return matching


def _unused(topics: list[Topic], used_entries: list[Any]) -> list[Topic]:
    recent_titles = _recent_used_titles(used_entries, limit=30)
    return [
        topic
        for topic in topics
        if not _is_used(topic.title, used_entries, url=topic.url)
        and not _is_too_similar(topic.title, recent_titles)
    ]


def _recent_used_titles(entries: list[Any], limit: int = 30) -> list[str]:
    """Return the last N saved topic titles (supports old string history)."""
    titles = [_entry_title(entry) for entry in entries if _entry_title(entry)]
    return titles[-max(1, int(limit)) :]


def _topic_tokens(value: str) -> set[str]:
    """Meaningful normalized tokens used for lightweight similarity matching."""
    stop_words = {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
        "how", "in", "is", "it", "of", "on", "or", "the", "to", "with",
        "you", "your", "this", "that", "what", "kya", "aur", "ke", "ki",
        "ka", "ko", "mein", "me", "se", "hai", "hain",
    }
    return {
        token
        for token in _normalize_topic(value).split()
        if len(token) > 2 and token not in stop_words
    }


def _is_too_similar(title: str, old_titles: list[str], threshold: float = 0.55) -> bool:
    """Reject exact/near duplicates and strong token overlap with recent posts."""
    title_normalized = _normalize_topic(title)
    if not title_normalized:
        return False
    title_tokens = _topic_tokens(title)

    for old_title in old_titles[-30:]:
        old_normalized = _normalize_topic(old_title)
        if not old_normalized:
            continue
        if title_normalized == old_normalized:
            return True

        old_tokens = _topic_tokens(old_title)
        if not title_tokens or not old_tokens:
            continue
        intersection = title_tokens & old_tokens
        union = title_tokens | old_tokens
        jaccard = len(intersection) / len(union)
        containment = len(intersection) / min(len(title_tokens), len(old_tokens))
        sequence_ratio = difflib.SequenceMatcher(None, title_normalized, old_normalized).ratio()
        if max(jaccard, containment, sequence_ratio) >= threshold:
            return True
        # Catch reworded headlines about the same event when several distinctive
        # words remain but synonyms lower every full-string score just below
        # `threshold`. Require both shared volume and half containment to avoid
        # rejecting unrelated topics that share only one or two common words.
        if len(intersection) >= 4 and containment >= 0.50:
            return True
    return False


def _is_used_or_similar(title: str, used_entries: list[Any]) -> bool:
    """Check exact duplicate + similarity against the last 30 used topics."""
    if _is_used(title, used_entries):
        return True
    return _is_too_similar(title, _recent_used_titles(used_entries, limit=30))


def _normalize_topic(value: Any) -> str:
    """Normalize punctuation/case/spacing so repeated headlines are detected."""
    text = html.unescape(str(value or "")).casefold().strip()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _entry_title(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        for key in ("topic", "title", "headline", "name", "text"):
            value = entry.get(key)
            if value:
                return str(value)
    return ""


def _entry_url(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("url") or entry.get("link") or "").strip()
    return ""


def _is_used(title: str, used_entries: list[Any], url: str = "") -> bool:
    """Check both normalized title and source URL against saved history."""
    title_fold = title.casefold().strip()
    title_normalized = _normalize_topic(title)
    title_cleaned = _normalize_topic(_clean_headline(title))

    for entry in used_entries:
        old_title = _entry_title(entry)
        old_fold = old_title.casefold().strip()
        old_normalized = _normalize_topic(old_title)
        old_cleaned = _normalize_topic(_clean_headline(old_title))

        if title_fold and title_fold == old_fold:
            return True
        if title_normalized and title_normalized == old_normalized:
            return True
        if title_cleaned and title_cleaned == old_cleaned:
            return True
        if url and _entry_url(entry) and url.strip() == _entry_url(entry).strip():
            return True
    return False


# ---------------------------------------------------------------------------
# Used-topic history
# ---------------------------------------------------------------------------

def load_used_topics() -> list[Any]:
    """Load history; auto-create `posted_topics.json` as an empty list."""
    if not POSTED_TOPICS_FILE.exists():
        POSTED_TOPICS_FILE.parent.mkdir(parents=True, exist_ok=True)
        POSTED_TOPICS_FILE.write_text("[]\n", encoding="utf-8")
        return []

    try:
        data = json.loads(POSTED_TOPICS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning(
            "Could not read %s (%s); treating history as empty for matching. "
            "The file will not be overwritten until a topic is saved.",
            POSTED_TOPICS_FILE,
            exc,
        )
        return []

    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("topics"), list):
        return data["topics"]
    logger.warning("%s should contain a JSON list; treating it as empty.", POSTED_TOPICS_FILE)
    return []


def should_include_portfolio(used_entries: list[Any] | None = None) -> bool:
    """Return True for every other post, remembering prior promotion state."""
    entries = load_used_topics() if used_entries is None else used_entries
    if not entries:
        return True

    # Prefer explicitly saved `portfolio_promo` values. Legacy history without
    # this field simply starts alternation from the current number of posts.
    for entry in reversed(entries):
        if isinstance(entry, dict) and "portfolio_promo" in entry:
            return not bool(entry.get("portfolio_promo"))

    if isinstance(entries[-1], dict):
        return not bool(entries[-1].get("portfolio_promo", False))
    return len(entries) % 2 == 0


def mark_topic_used(
    topic: Topic | str,
    *,
    source: str = "",
    url: str = "",
    portfolio_promo: bool = False,
    time_slot: str | None = None,
) -> None:
    """Append a successfully used topic to `posted_topics.json` without duplicates."""
    if isinstance(topic, Topic):
        title = topic.title
        source = source or topic.source
        url = url or topic.url
    else:
        title = str(topic).strip()

    title = _clean_headline(title)
    if not title:
        logger.warning("Cannot save an empty topic.")
        return

    # Recover safely from a damaged history file instead of crashing a post
    # that has already been created. Preserve a backup rather than losing data.
    if POSTED_TOPICS_FILE.exists():
        try:
            existing = json.loads(POSTED_TOPICS_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            backup = POSTED_TOPICS_FILE.with_suffix(".json.bak")
            try:
                backup.write_text(
                    POSTED_TOPICS_FILE.read_text(encoding="utf-8"), encoding="utf-8"
                )
                logger.warning("Backed up unreadable topic history to %s", backup)
            except OSError:
                logger.warning("Could not back up unreadable topic history.")
            existing = []
    else:
        existing = []

    if not isinstance(existing, list):
        if isinstance(existing, dict) and isinstance(existing.get("topics"), list):
            existing = existing["topics"]
        else:
            existing = []

    if _is_used(title, existing, url=url):
        logger.info("Topic already present in used history; not adding duplicate.")
        return
    if _is_too_similar(title, _recent_used_titles(existing, limit=30)):
        logger.info("Topic too similar to a recently used topic; not adding duplicate.")
        return

    existing.append(
        {
            "topic": title,
            "title": title,  # Alias for simple external scripts/readers.
            "source": source,
            "url": url,
            "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "portfolio_promo": bool(portfolio_promo),
            "time_slot": detect_time_slot(time_slot),
        }
    )
    POSTED_TOPICS_FILE.parent.mkdir(parents=True, exist_ok=True)
    POSTED_TOPICS_FILE.write_text(
        json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    logger.info("Saved topic in %s: %s", POSTED_TOPICS_FILE, title)


# ---------------------------------------------------------------------------
# Fallbacks
# ---------------------------------------------------------------------------

def _fallback_search_terms(settings: Settings, time_slot: str | None = None) -> list[str]:
    """Choose slot-specific queries; at most two will be requested per run."""
    slot = detect_time_slot(time_slot)
    if slot == "morning":
        terms = list(MORNING_SEARCH_TERMS)
    else:
        terms = list(EVENING_SEARCH_TERMS or NICHE_SEARCH_TERMS)

    unique: list[str] = []
    for term in terms:
        term = term.strip()
        if term and term.lower() not in {t.lower() for t in unique}:
            unique.append(term)
    return unique


def _fetch_google_news_search(query: str) -> list[Topic]:
    """One Google News RSS keyword search; TREND_REGION controls region."""
    region = _trend_region()
    hl = "en-IN" if region == "IN" else "en-US"
    return _fetch_rss(
        GOOGLE_NEWS_SEARCH_RSS,
        f"Google News search: {query}",
        params={
            "q": query,
            "hl": hl,
            "gl": region,
            "ceid": f"{region}:en",
        },
    )


def _extract_cse_published(item: dict[str, Any]) -> str:
    """Try common Custom Search date fields, returning an empty string if none."""
    for key in ("publishedDate", "pubDate", "datePublished", "date"):
        if item.get(key):
            return str(item[key])
    pagemap = item.get("pagemap") or {}
    for meta in pagemap.get("metatags") or []:
        if not isinstance(meta, dict):
            continue
        for key in (
            "article:published_time",
            "datePublished",
            "pubdate",
            "publishdate",
            "dc.date",
        ):
            if meta.get(key):
                return str(meta[key])
    return ""


def _google_custom_search(query: str, settings: Settings) -> list[Topic]:
    """Optional Google Custom Search API fallback (one request)."""
    region = _trend_region()
    hl = "en-IN" if region == "IN" else "en-US"
    response = _requests_get(
        GOOGLE_CUSTOM_SEARCH_URL,
        params={
            "key": settings.google_api_key,
            "cx": settings.google_cx,
            "q": query,
            "num": 5,
            "gl": region.lower(),
            "hl": hl,
        },
    )
    data = response.json()
    topics: list[Topic] = []
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        title = _clean_headline(str(item.get("title") or ""))
        if not title:
            continue
        topics.append(
            Topic(
                title=title,
                source="Google Custom Search",
                url=str(item.get("link") or ""),
                published=_extract_cse_published(item),
                snippet=str(item.get("snippet") or "")[:700],
            )
        )
    return topics


def _clean_suggestion(content: str) -> str:
    """Clean a plain-text/Groq title suggestion without inventing details."""
    text = (content or "").strip()
    text = re.sub(r"^```(?:json|text)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()

    # If a model ignores 'plain text' and returns JSON, safely recover `title`.
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                text = str(data.get("title") or data.get("topic") or "")
        except json.JSONDecodeError:
            pass

    text = text.splitlines()[0].strip() if text else ""
    text = re.sub(r"^(?:title|topic)\s*:\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", text).strip()
    return text.strip(" \t\n\r\"'“”‘’")[:180].strip()


def _unique_generated_topic(suggestion: str, used_entries: list[Any]) -> str:
    """Best-effort unique title for non-strict local callers."""
    suggestion = suggestion.strip() or "Fresh AI tools and career tips for Indian students"
    if not _is_used_or_similar(suggestion, used_entries):
        return suggestion
    return _local_fallback(used_entries)


def _groq_suggest_topic(
    settings: Settings,
    used_entries: list[Any],
    time_slot: str | None = None,
    strict: bool = False,
) -> Topic:
    """Ask Groq for one original slot-specific topic if searches found none."""
    slot = detect_time_slot(time_slot)
    recent_titles = _recent_used_titles(used_entries, limit=30)
    avoid = "\n".join(f"- {title}" for title in recent_titles) or "- None yet"
    kind = _slot_description(slot)

    prompt = f"""
Suggest ONE fresh blog topic for this niche: {settings.niche}
Audience: young Indians, especially students.
Required kind for this schedule slot: {kind}.
Morning slot = tech/AI news. Evening slot = student career tips or free AI tools.
Prefer something practical, original, and useful today.
Do not suggest any topic already used, or anything too similar to any recently
used title. Return only a short title, no markdown, no explanation, no Devanagari.
The eventual article will be in English, so this topic title must also be in simple English.

Last 30 used topics to avoid:
{avoid}
""".strip()

    if not settings.groq_api_key:
        message = "GROQ_API_KEY is missing; cannot find a fresh topic."
        if strict:
            raise RuntimeError(message)
        logger.warning(message + " Using a local unused topic idea.")
        return Topic(title=_local_fallback(used_entries, slot), source="Local fallback")

    payload = {
        "model": settings.groq_model,
        "messages": [
            {
                "role": "system",
                "content": "You suggest one original niche blog topic. Reply with only the title.",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.8,
        "max_tokens": 80,
    }
    headers = {
        "Authorization": f"Bearer {settings.groq_api_key}",
        "Content-Type": "application/json",
    }

    try:
        response = _requests_post(GROQ_CHAT_URL, payload, headers=headers, timeout=45)
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        suggestion = _clean_suggestion(str(content))
        if not suggestion:
            raise ValueError("Groq returned an empty topic")
    except Exception as exc:
        if strict:
            raise RuntimeError(f"Could not find a fresh topic with Groq: {exc}") from exc
        logger.warning("Groq topic suggestion failed: %s; using local fallback.", exc)
        return Topic(title=_local_fallback(used_entries, slot), source="Local fallback")

    if _is_used_or_similar(suggestion, used_entries):
        message = f"Groq suggested a repeated or too-similar topic: {suggestion}"
        if strict:
            raise RuntimeError(message)
        title = _local_fallback(used_entries, slot)
    else:
        title = suggestion

    logger.info("Groq generated fallback topic: %s", title)
    return Topic(title=title, source="Groq topic suggestion")


def _local_fallback(used_entries: list[Any], time_slot: str | None = None) -> str:
    """Deterministic last resort for non-strict callers; checks last-30 similarity."""
    slot = detect_time_slot(time_slot)
    morning_ideas = [
        "New AI tools and technology news useful for Indian students",
        "Simple AI apps launched recently for everyday productivity",
        "Technology news stories worth watching for students in India",
        "Practical updates in AI tools and tech for Indian learners",
    ]
    evening_ideas = [
        "Free AI tools Indian students can use for study and projects",
        "Career tips for students entering technology jobs in India",
        "Internship ideas for students learning AI tools",
        "Free online tools that improve a student's job applications",
    ]
    ideas = morning_ideas if slot == "morning" else evening_ideas
    for idea in ideas:
        if not _is_used_or_similar(idea, used_entries):
            return idea
    raise ValueError("No fresh unused topic remains in local fallback.")


# ---------------------------------------------------------------------------
# Main public API
# ---------------------------------------------------------------------------

def _trend_region() -> str:
    """Google Trends/News region; TREND_REGION defaults to India (IN)."""
    return ((os.getenv("TREND_REGION") or "IN").strip().upper() or "IN")


def _redact_secret(text: str, secret: str) -> str:
    """Keep API keys out of logs and error messages."""
    if secret:
        text = text.replace(secret, "***")
    return text


def _parse_serpapi_trending(data: dict[str, Any], region: str) -> list[Topic]:
    """Convert SerpAPI Google Trends Trending Now results into Topic objects."""
    raw_items = data.get("trending_searches")
    if not isinstance(raw_items, list):
        return []

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    topics: list[Topic] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        query = _clean_headline(str(item.get("query") or ""))
        if not query:
            continue
        # Skip fully non-Latin queries (Hindi/Telugu etc.); the blog is English.
        if not re.search(r"[A-Za-z]", query):
            continue
        key = _normalize_topic(query)
        if not key or key in seen:
            continue
        seen.add(key)

        categories: list[str] = []
        for category in item.get("categories") or []:
            if isinstance(category, dict) and category.get("name"):
                categories.append(str(category["name"]))
        snippet_parts: list[str] = []
        if item.get("search_volume") is not None:
            snippet_parts.append(f"Search volume: {item['search_volume']}")
        if item.get("increase_percentage") is not None:
            snippet_parts.append(f"Increase: {item['increase_percentage']}%")
        if categories:
            snippet_parts.append("Categories: " + ", ".join(categories))
        snippet = "; ".join(snippet_parts)[:700]

        topics.append(
            Topic(
                title=query,
                source="Google Trends (SerpAPI)",
                url=(
                    "https://trends.google.com/trends/explore"
                    f"?geo={quote_plus(region)}&q={quote_plus(query)}"
                ),
                published=now_iso,
                snippet=snippet,
            )
        )
    return topics


def _fetch_serpapi_trending(settings: Settings) -> list[Topic]:
    """Fetch current Google Trends trending searches for the configured region."""
    api_key = (settings.serpapi_api_key or "").strip()
    if not api_key:
        logger.info("SERPAPI_API_KEY is not set; skipping SerpAPI trending topics.")
        return []

    region = _trend_region()
    params = {
        "engine": "google_trends_trending_now",
        "geo": region,
        "hl": "en",
        "hours": "24",
        "api_key": api_key,
    }
    headers = {
        "User-Agent": "BloggerAgent/1.0 (trending topic finder)",
        "Accept": "application/json",
    }
    attempts = 3
    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(
                SERPAPI_SEARCH_URL,
                params=params,
                headers=headers,
                timeout=25,
            )
            if response.status_code >= 400:
                body = _redact_secret(response.text[:300], api_key)
                message = f"HTTP {response.status_code}: {body}"
                if 400 <= response.status_code < 500 and response.status_code != 429:
                    logger.warning("SerpAPI trending request failed: %s", message)
                    return []
                raise RuntimeError(message)

            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("SerpAPI returned non-object JSON")
            if data.get("error"):
                logger.warning(
                    "SerpAPI trending error: %s",
                    _redact_secret(str(data["error"]), api_key),
                )
                return []

            topics = _parse_serpapi_trending(data, region)
            logger.info(
                "SerpAPI Google Trends returned %s trending search(es) for %s.",
                len(topics),
                region,
            )
            return topics
        except Exception as exc:
            message = _redact_secret(str(exc), api_key)
            if attempt == attempts:
                logger.warning("SerpAPI trending topics failed: %s", message)
                return []
            wait_seconds = 1.5 * attempt
            logger.warning(
                "SerpAPI trending request failed (attempt %s/%s): %s; retrying in %.1fs",
                attempt,
                attempts,
                message,
                wait_seconds,
            )
            time.sleep(wait_seconds)
    return []


def _fetch_trending_candidates() -> list[Topic]:
    """Fetch SerpAPI trends + Google Trends/News (English/Hindi); tolerate bad feeds."""
    settings = get_settings()
    region = _trend_region()
    hl = "en-IN" if region == "IN" else "en-US"
    trending: list[Topic] = []

    # SerpAPI Google Trends Trending Now is checked first. Its topics get the
    # current timestamp so matching SerpAPI trends are preferred over RSS items.
    trending.extend(_fetch_serpapi_trending(settings))
    trending.extend(
        _fetch_rss(
            f"https://trends.google.com/trending/rss?geo={region}",
            f"Google Trends {region}",
        )
    )
    trending.extend(
        _fetch_rss(
            f"https://news.google.com/rss?hl={hl}&gl={region}&ceid={region}:en",
            f"Google News {region} (English)",
        )
    )
    trending.extend(
        _fetch_rss(
            f"https://news.google.com/rss?hl=hi&gl={region}&ceid={region}:hi",
            f"Google News {region} (Hindi)",
        )
    )
    return _dedupe(trending)


def find_trending_topic_suggestions(
    limit: int = 5, time_slot: str | None = None
) -> list[Topic]:
    """Return up to `limit` fresh niche topics for a UI dropdown."""
    try:
        safe_limit = max(1, min(int(limit), 50))
    except (TypeError, ValueError):
        safe_limit = 5

    used_entries = load_used_topics()
    trending = _fetch_trending_candidates()
    matching = _matching_unused(trending, used_entries, time_slot=time_slot)
    logger.info("Found %s matching trending suggestion(s).", len(matching))
    return matching[:safe_limit]


def find_topic(time_slot: str | None = None, strict: bool = False) -> Topic:
    """Return one fresh slot-specific topic; `strict` disables soft fallbacks."""
    settings = get_settings()
    used_entries = load_used_topics()
    slot = detect_time_slot(time_slot)
    logger.info("Topic time slot: %s; required kind: %s", slot, _slot_description(slot))

    # Gather independent trending sources. One unavailable feed never blocks
    # the others. These are RSS reads, not keyword-search API requests.
    trending = _fetch_trending_candidates()
    logger.info("Fetched %s trending stories; filtering for slot keywords.", len(trending))

    matching = _matching_unused(trending, used_entries, time_slot=slot)
    if matching:
        chosen = matching[0]
        logger.info(
            "Chosen trending topic: %s (source=%s, keyword=%s)",
            chosen.title,
            chosen.source,
            chosen.matched_keyword,
        )
        return chosen

    logger.info("No matching trending topic found; trying niche keyword searches.")
    search_results: list[Topic] = []
    searches_used = 0
    search_terms = _fallback_search_terms(settings, slot)

    # Optional Google Custom Search. If it fails or finds nothing, normal
    # Google News RSS search can still use one or two requests. Total: max 2.
    if settings.google_api_key and settings.google_cx:
        query = search_terms[0] if search_terms else settings.niche
        searches_used += 1
        try:
            custom_results = _google_custom_search(query, settings)
            search_results.extend(custom_results)
            logger.info("Google Custom Search returned %s results.", len(custom_results))
        except Exception as exc:
            logger.warning("Google Custom Search failed: %s", exc)

        currently_matching = _matching_unused(search_results, used_entries, time_slot=slot)
        if currently_matching:
            chosen = currently_matching[0]
            logger.info("Chosen Custom Search topic: %s", chosen.title)
            return chosen

    for term in search_terms:
        if searches_used >= 2:
            break
        searches_used += 1
        logger.info("Google News niche search %s/2: %s", searches_used, term)
        search_results.extend(_fetch_google_news_search(term))

    search_results = _dedupe(search_results)
    matching = _matching_unused(search_results, used_entries, time_slot=slot)
    if matching:
        matching.sort(key=_published_timestamp, reverse=True)
        chosen = matching[0]
        logger.info("Chosen niche-search topic: %s (freshest available)", chosen.title)
        return chosen

    return _groq_suggest_topic(settings, used_entries, time_slot=slot, strict=strict)
