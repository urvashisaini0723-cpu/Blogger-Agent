"""Generate an original 700-1000 word Hinglish blog post with Groq.

The model returns structured JSON. This module validates that JSON, renders
clean HTML itself (p / h2 / ul / li), removes markdown formatting, rejects
Devanagari script, and retries malformed or incomplete responses.

Hinglish means Hindi words written in Roman/English script mixed with English;
it does NOT mean Devanagari Hindi. Original, general content is requested; no
facts, statistics, quotes, or article wording should be invented or copied.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any

import requests

from config import Settings, get_settings

logger = logging.getLogger(__name__)

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
MAX_ATTEMPTS = 3  # Content correction attempts.
API_MAX_ATTEMPTS = 4  # Transient Groq API retry attempts.
MIN_WORDS = 700
MAX_WORDS = 1000
# Keep prompt + max_tokens small enough that two attempts can fit inside
# Groq's lower-tier 8,000 tokens-per-minute limit.
GROQ_MAX_TOKENS = 2600

# Remaining token budget reported by Groq's rate-limit headers for the last
# response. Used to pause before the next call when another retry is needed.
_rate_limit_remaining: int | None = None
_rate_limit_reset_at: float = 0.0

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

@dataclass
class BlogPost:
    """Validated post ready for image insertion and email publishing."""

    title: str
    html_body: str
    labels: list[str]
    image_keyword: str


# ---------------------------------------------------------------------------
# Groq API
# ---------------------------------------------------------------------------

def _parse_reset_seconds(value: str | None) -> float | None:
    """Parse Groq duration headers such as '26.797s' or '1m26.797s'."""
    if not value:
        return None
    text = str(value).strip().lower()
    total = 0.0
    matched = False
    units = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
    for number, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", text):
        matched = True
        total += float(number) * units[unit]
    if matched:
        return total
    try:
        return float(text)
    except ValueError:
        return None


def _update_rate_limit_headers(headers: Any) -> None:
    """Remember Groq's remaining token budget and reset time."""
    global _rate_limit_remaining, _rate_limit_reset_at
    remaining = headers.get("x-ratelimit-remaining-tokens")
    reset = _parse_reset_seconds(headers.get("x-ratelimit-reset-tokens"))
    if remaining is not None:
        try:
            _rate_limit_remaining = int(float(remaining))
        except (TypeError, ValueError):
            pass
    if reset is not None:
        _rate_limit_reset_at = time.monotonic() + reset


def _wait_for_rate_limit(estimated_tokens: int) -> None:
    """Wait for the token window to reset before another Groq call if needed."""
    global _rate_limit_remaining
    if _rate_limit_remaining is None or _rate_limit_remaining >= estimated_tokens:
        return
    wait_seconds = _rate_limit_reset_at - time.monotonic()
    if wait_seconds > 0:
        logger.info(
            "Groq token budget low (%s remaining); waiting %.1fs for reset.",
            _rate_limit_remaining,
            wait_seconds + 0.5,
        )
        time.sleep(wait_seconds + 0.5)
    _rate_limit_remaining = None


def _estimate_tokens(text: str) -> int:
    """Rough cheap estimate; no tokenizer dependency needed."""
    return max(1, len(text) // 4)


def _retry_delay(exc: requests.RequestException, attempt: int) -> float:
    """Honor Retry-After/reset headers when supplied; otherwise use backoff."""
    if exc.response is not None:
        candidates: list[float] = []
        retry_after = exc.response.headers.get("Retry-After")
        if retry_after:
            try:
                candidates.append(max(0.0, float(str(retry_after).strip())))
            except (TypeError, ValueError):
                pass
        reset = _parse_reset_seconds(
            exc.response.headers.get("x-ratelimit-reset-tokens")
        )
        if reset is not None:
            candidates.append(max(0.0, reset))
        if candidates:
            return min(120.0, max(candidates) + 0.5)
    return min(60.0, float(2**attempt))


def _call_groq(prompt: str, settings: Settings) -> str:
    """Call Groq's OpenAI-compatible chat API and return message content."""
    global _rate_limit_remaining
    if not settings.groq_api_key:
        raise RuntimeError(
            "GROQ_API_KEY is missing. Add it to .env before running. "
            "You can create a key in the Groq Console."
        )
    if not settings.groq_model:
        raise RuntimeError("GROQ_MODEL is missing. Add a model name to .env.")

    system_message = (
        "You are a careful Hinglish writer. Follow the requested "
        "JSON schema exactly. Respond with valid JSON only."
    )
    prompt_text = prompt
    payload = {
        "model": settings.groq_model,
        "messages": [
            {"role": "system", "content": system_message},
            {"role": "user", "content": prompt_text},
        ],
        "temperature": 0.7,
        # A 700-1000 word JSON article needs far fewer than 5000 output tokens;
        # avoid unnecessarily tripping token-per-minute rate limits.
        "max_tokens": GROQ_MAX_TOKENS,
    }
    # gpt-oss models spend tokens on hidden reasoning. Low effort keeps the
    # answer inside max_tokens and avoids intermittent empty content.
    if "gpt-oss" in settings.groq_model.lower():
        payload["reasoning_effort"] = "low"
    headers = {
        "Authorization": f"Bearer {settings.groq_api_key}",
        "Content-Type": "application/json",
    }
    estimated_tokens = (
        _estimate_tokens(system_message) + _estimate_tokens(prompt_text) + GROQ_MAX_TOKENS
    )

    for attempt in range(1, API_MAX_ATTEMPTS + 1):
        _wait_for_rate_limit(estimated_tokens)
        try:
            response = requests.post(
                GROQ_CHAT_URL, json=payload, headers=headers, timeout=90
            )
            _update_rate_limit_headers(response.headers)
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("Groq returned empty message content")
            return content
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else None
            detail = ""
            if exc.response is not None:
                detail = exc.response.text[:500]
            # Permanent API problems (bad key, unknown model, invalid request)
            # should fail immediately with a useful explanation.
            if status is not None and 400 <= status < 500 and status != 429:
                hint = "Check GROQ_API_KEY, GROQ_MODEL, and your Groq account."
                raise RuntimeError(
                    f"Groq API rejected the request (HTTP {status}). {hint} {detail}"
                ) from exc
            if attempt == API_MAX_ATTEMPTS:
                raise RuntimeError(
                    f"Could not reach Groq after {API_MAX_ATTEMPTS} attempts: {exc}"
                ) from exc
            wait_seconds = _retry_delay(exc, attempt)
            logger.warning(
                "Groq network/server error (attempt %s/%s): %s; retrying in %.1fs",
                attempt,
                API_MAX_ATTEMPTS,
                exc,
                wait_seconds,
            )
            time.sleep(wait_seconds)
            if status == 429:
                _rate_limit_remaining = None
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            # A malformed/empty API response is retried; JSON validation of
            # article content happens separately in write_blog.
            if attempt == API_MAX_ATTEMPTS:
                raise RuntimeError(
                    f"Groq returned an unusable response after "
                    f"{API_MAX_ATTEMPTS} attempts: {exc}"
                ) from exc
            wait_seconds = min(10.0, 1.5 * attempt)
            logger.warning(
                "Unexpected Groq response (attempt %s/%s); retrying in %.1fs: %s",
                attempt,
                API_MAX_ATTEMPTS,
                wait_seconds,
                exc,
            )
            time.sleep(wait_seconds)

    raise RuntimeError("Groq request failed")  # pragma: no cover


# ---------------------------------------------------------------------------
# JSON extraction and validation
# ---------------------------------------------------------------------------

def _extract_json(text: str) -> dict[str, Any]:
    """Safely extract one JSON object from plain output or a code fence."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty model response; expected JSON")

    cleaned = text.strip()
    # Remove only an outer markdown code fence. No markdown is emitted in HTML.
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json|JSON)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```\s*$", "", cleaned).strip()

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("No JSON object found in model response")

    json_text = cleaned[start : end + 1]
    data = json.loads(json_text)  # JSONDecodeError is a subclass of ValueError.
    if not isinstance(data, dict):
        raise ValueError("Top-level JSON value must be an object")
    return data


def _plain_text(value: Any) -> str:
    """Convert a model value to clean plain text, stripping simple markdown."""
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""

    # Convert markdown links to their readable label, remove emphasis/fences,
    # and strip accidental markdown heading/list prefixes.
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^```(?:\w+)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", text)
    for marker in ("**", "__", "`"):
        text = text.replace(marker, "")
    text = text.replace("*", "")
    return text.strip()


def _clean_inline(value: Any, field: str, *, required: bool = True) -> str:
    text = re.sub(r"\s+", " ", _plain_text(value)).strip()
    if required and not text:
        raise ValueError(f"Missing required field: {field}")
    return text


def _string_list(value: Any, field: str) -> list[str]:
    """Normalize a list of short strings; tolerate one string from Groq."""
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = [value] if value.strip() else []
    elif isinstance(value, list):
        raw_items = value
    else:
        raw_items = [value]

    items: list[str] = []
    for raw in raw_items:
        item = _plain_text(raw)
        if item:
            items.append(item)
    return items


def _paragraphs(value: Any, field: str) -> list[str]:
    """Return one or more clean paragraphs; reject an empty section if needed."""
    if isinstance(value, list):
        paragraphs = _string_list(value, field)
    else:
        text = _plain_text(value or "")
        if not text:
            paragraphs = []
        else:
            paragraphs = [
                _plain_text(part).strip()
                for part in re.split(r"\n\s*\n", text)
                if _plain_text(part).strip()
            ]
    return [p for p in paragraphs if p]


def _escape(value: str) -> str:
    """HTML-escape all model-provided text before rendering."""
    return html.escape(value, quote=False)


def _word_count(rendered_html: str) -> int:
    text = re.sub(r"<[^>]+>", " ", rendered_html)
    text = html.unescape(text)
    return len(re.findall(r"\b[\w']+\b", text, flags=re.UNICODE))


def _render_paragraph(text: str) -> str:
    return f"<p>{_escape(_plain_text(text))}</p>"


def _render_html(data: dict[str, Any]) -> BlogPost:
    """Validate structured JSON and render a clean HTML body."""
    title = _clean_inline(data.get("title"), "title")
    intro = _paragraphs(data.get("intro"), "intro")
    if not intro:
        raise ValueError("Missing required field: intro")

    raw_sections = data.get("sections")
    if not isinstance(raw_sections, list):
        raise ValueError("Field `sections` must be a list")
    if not 4 <= len(raw_sections) <= 6:
        raise ValueError(
            f"Field `sections` must contain 4-6 H2 sections; got {len(raw_sections)}"
        )

    sections: list[dict[str, Any]] = []
    for index, raw_section in enumerate(raw_sections, start=1):
        if not isinstance(raw_section, dict):
            raise ValueError(f"Section {index} must be an object")
        heading = _clean_inline(
            raw_section.get("heading") or raw_section.get("title"),
            f"sections[{index}].heading",
        )
        paragraphs = _paragraphs(
            raw_section.get("paragraphs")
            or raw_section.get("content")
            or raw_section.get("body"),
            f"sections[{index}].paragraphs",
        )
        bullets = _string_list(
            raw_section.get("bullets")
            or raw_section.get("points")
            or raw_section.get("tips"),
            f"sections[{index}].bullets",
        )
        if not paragraphs and not bullets:
            raise ValueError(f"Section {index} has no paragraphs or bullets")
        sections.append({"heading": heading, "paragraphs": paragraphs, "bullets": bullets})

    raw_faq = data.get("faq") or data.get("FAQ") or []
    if not isinstance(raw_faq, list):
        raise ValueError("Field `faq` must be a list")
    if not 2 <= len(raw_faq) <= 3:
        raise ValueError(f"Field `faq` must contain 2-3 questions; got {len(raw_faq)}")

    faqs: list[dict[str, str]] = []
    for index, raw_faq_item in enumerate(raw_faq, start=1):
        if not isinstance(raw_faq_item, dict):
            raise ValueError(f"FAQ item {index} must be an object")
        question = _clean_inline(
            raw_faq_item.get("question") or raw_faq_item.get("q"),
            f"faq[{index}].question",
        )
        answer = _plain_text(raw_faq_item.get("answer") or raw_faq_item.get("a") or "")
        if not answer:
            raise ValueError(f"faq[{index}].answer is required")
        faqs.append({"question": question, "answer": answer})

    conclusion = _plain_text(data.get("conclusion") or "")
    if not conclusion:
        raise ValueError("Missing required field: conclusion")
    call_to_action = _plain_text(
        data.get("call_to_action") or data.get("cta") or data.get("callToAction") or ""
    )
    if not call_to_action:
        raise ValueError("Missing required field: call_to_action")

    # Labels: 3-5 short tags, de-duplicated case-insensitively.
    raw_labels = _string_list(data.get("labels") or data.get("tags"), "labels")
    labels: list[str] = []
    seen_labels: set[str] = set()
    for raw_label in raw_labels:
        label = _plain_text(raw_label).strip().strip("#").strip()
        label = re.sub(r"\s+", " ", label)
        key = label.casefold()
        if not label or key in seen_labels:
            continue
        seen_labels.add(key)
        labels.append(label[:50])
        if len(labels) == 5:
            break
    if len(labels) < 3:
        raise ValueError(f"Field `labels` must contain 3-5 tags; got {len(labels)}")

    image_keyword = _clean_inline(
        data.get("image_keyword") or data.get("imageKeyword") or data.get("keyword"),
        "image_keyword",
    )

    html_parts: list[str] = []
    html_parts.extend(_render_paragraph(part) for part in intro)

    for section in sections:
        html_parts.append(f"<h2>{_escape(section['heading'])}</h2>")
        html_parts.extend(_render_paragraph(part) for part in section["paragraphs"])
        if section["bullets"]:
            bullet_html = "".join(
                f"<li>{_escape(_plain_text(item))}</li>" for item in section["bullets"]
            )
            html_parts.append(f"<ul>{bullet_html}</ul>")

    html_parts.append("<h2>FAQ</h2>")
    for faq in faqs:
        html_parts.append(_render_paragraph(f"Q: {faq['question']}"))
        html_parts.append(_render_paragraph(f"A: {faq['answer']}"))

    html_parts.append("<h2>Conclusion</h2>")
    html_parts.append(_render_paragraph(conclusion))
    html_parts.append(_render_paragraph(call_to_action))

    html_body = "\n".join(html_parts)

    # Strictly enforce language/format constraints before anything is posted.
    human_text = html.unescape(re.sub(r"<[^>]+>", " ", html_body))
    generated_text = "\n".join([title, human_text, *labels, image_keyword])
    if DEVANAGARI_RE.search(generated_text):
        raise ValueError("Output contains Devanagari; Hinglish must use Roman script only")
    if re.search(r"(?m)^\s*#{1,6}\s+", html_body):
        raise ValueError("Markdown heading found in output")
    if "```" in html_body:
        raise ValueError("Markdown code fence found in output")

    return BlogPost(
        title=title,
        html_body=html_body,
        labels=labels,
        image_keyword=image_keyword,
    )


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

def _topic_parts(topic: Any) -> dict[str, str]:
    """Accept a Topic object or plain title string without a circular import."""
    if isinstance(topic, str):
        return {"title": topic, "snippet": "", "source": "", "url": "", "published": ""}
    return {
        "title": str(getattr(topic, "title", topic) or "").strip(),
        "snippet": str(getattr(topic, "snippet", "") or "").strip(),
        "source": str(getattr(topic, "source", "") or "").strip(),
        "url": str(getattr(topic, "url", "") or "").strip(),
        "published": str(getattr(topic, "published", "") or "").strip(),
    }


def _make_prompt(topic: Any, niche: str, correction: str = "") -> str:
    details = _topic_parts(topic)
    requested_language = (os.getenv("BLOG_LANGUAGE") or os.getenv("LANGUAGE") or "Hinglish").strip()
    topic_title = details["title"] or "Fresh topic in the niche"
    inspiration = details["snippet"] or "No extra article text; choose a practical original angle."
    source = details["source"] or "Trending topic"
    published = details["published"] or "Unknown"

    prompt = f"""
Write one complete original blog post in HINGLISH for an Indian audience.

Niche: {niche}
Audience: young Indians, especially students, who want clear practical help.
Main areas: AI tools, technology news, student career tips.
Topic / inspiration: {topic_title}
Trending source name: {source}
Trending date (if known): {published}
Short inspiration snippet (DO NOT copy any wording): {inspiration[:1200]}

LANGUAGE:
- Requested BLOG_LANGUAGE setting: {requested_language}
- For this project, Hinglish means Hindi words written in Roman/English script mixed with English.
- Do NOT use Devanagari/Hindi script. Only Roman letters, numbers, punctuation.
- Friendly, simple, conversational, human-sounding tone.
- Example style: "Aaj ke time mein AI tools ne students ki life kaafi easy bana di hai."
- Keep English technical words where natural. Do not make every sentence Hindi or English only.

CONTENT:
- Catchy, search-friendly Hinglish title.
- Short intro that naturally mentions the main niche/search keyword.
- 4-6 scannable H2 sections. Include practical tips or examples and answer
  likely student questions. Use relevant keywords naturally, never stuff them.
- A short FAQ with 2-3 questions.
- Conclusion with a clear call to action.
- 700-1000 words in total (aim for 800-900 words).
- Original content; use trending news only as inspiration. Do not copy article text.
- Do NOT invent facts, statistics, quotes, dates, product capabilities, prices,
  rankings, research claims, or personal experiences. If unsure, stay general.
- Do not claim current verification unless the inspiration snippet supports it.
- Clean HTML body containing ONLY <p>, <h2>, <ul>, <li>. No markdown, no
  <h1>, no <h3>, no tables, no links, no bold/italic, no raw HTML inside text.
  The FAQ heading can be <h2>FAQ</h2>; conclusion heading can be
  <h2>Conclusion</h2>. Questions/answers can use plain <p> tags.
- Return 3-5 short labels/tags.
- Return ONE short ENGLISH image keyword or phrase for Pixabay landscape photos.

RETURN ONLY VALID JSON. No commentary, no markdown fences. Schema:
{{
  "title": "Catchy Hinglish title",
  "intro": "One short intro paragraph in Hinglish.",
  "sections": [
    {{
      "heading": "H2 heading in Hinglish",
      "paragraphs": ["Paragraph in Hinglish.", "Another paragraph if useful."],
      "bullets": ["Practical tip in Hinglish", "Another tip in Hinglish"]
    }}
  ],
  "faq": [
    {{"question": "Question in Hinglish?", "answer": "Answer in Hinglish."}},
    {{"question": "Question in Hinglish?", "answer": "Answer in Hinglish."}}
  ],
  "conclusion": "Short conclusion in Hinglish.",
  "call_to_action": "Friendly call to action in Hinglish.",
  "labels": ["AI tools", "Student career", "Technology"],
  "image_keyword": "student using laptop"
}}

Provide 4-6 entries in `sections`, not 3. Keep total output within 700-1000
words, not counting HTML tags. Do not add fields. Do not return HTML inside JSON
strings; provide plain text and let the program render safe HTML.
""".strip()

    if correction:
        prompt += f"\n\nYour previous response was rejected. Problem: {correction}\nCorrect it and return valid JSON only."

    return prompt


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def write_blog(topic: Any, niche: str | None = None) -> BlogPost:
    """Generate, validate, render, and return one complete Hinglish blog post."""
    settings = get_settings()
    niche = (niche or settings.niche).strip()
    correction = ""

    for attempt in range(1, MAX_ATTEMPTS + 1):
        logger.info("Asking Groq for blog draft (attempt %s/%s).", attempt, MAX_ATTEMPTS)
        try:
            raw_response = _call_groq(_make_prompt(topic, niche, correction), settings)
            data = _extract_json(raw_response)
            post = _render_html(data)
            word_count = _word_count(post.html_body)
            logger.info("Generated %s words; title=%s", word_count, post.title)

            if word_count < MIN_WORDS or word_count > MAX_WORDS:
                correction = (
                    f"Word count was {word_count}; it must be {MIN_WORDS}-{MAX_WORDS}. "
                    "Keep the same facts but adjust length and return complete JSON."
                )
                if attempt < MAX_ATTEMPTS:
                    logger.warning(correction + " Retrying.")
                    time.sleep(1.0)
                    continue
                # Do not publish output that violates the requested length just
                # because earlier attempts were invalid. No facts are padded or
                # truncated locally; Groq received corrective retry prompts.
                raise ValueError(correction)

            return post
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            correction = str(exc)
            logger.warning("Bad/mismatched JSON response (attempt %s): %s", attempt, exc)
            if attempt < MAX_ATTEMPTS:
                time.sleep(1.5 * attempt)
                continue
            raise RuntimeError(
                f"Groq did not return usable blog JSON after {MAX_ATTEMPTS} attempts: {exc}"
            ) from exc

    raise RuntimeError("Blog generation failed")  # pragma: no cover


def revise_blog(
    previous_draft: BlogPost | dict[str, Any],
    instructions: str,
    topic: Any = None,
    niche: str | None = None,
) -> BlogPost:
    """Revise an existing draft with Groq plus extra user instructions.

    `previous_draft` can be a BlogPost or a dictionary. The previous rendered
    HTML, title, labels, and image keyword are sent back to Groq. Manual edits
    already in those fields are part of the revision input. Invalid JSON is
    retried safely, just like `write_blog`.
    """
    settings = get_settings()
    niche_value = (niche or settings.niche).strip()

    if isinstance(previous_draft, BlogPost):
        previous_title = previous_draft.title
        previous_html = previous_draft.html_body
        previous_labels = previous_draft.labels
        previous_image_keyword = previous_draft.image_keyword
    else:
        previous_title = str(previous_draft.get("title") or "").strip()
        previous_html = str(
            previous_draft.get("html_body")
            or previous_draft.get("html")
            or previous_draft.get("content")
            or ""
        ).strip()
        raw_labels = previous_draft.get("labels") or previous_draft.get("tags") or []
        previous_labels = _string_list(raw_labels, "labels")
        previous_image_keyword = str(
            previous_draft.get("image_keyword") or previous_draft.get("imageKeyword") or ""
        ).strip()

    previous_title = previous_title or "Untitled draft"
    previous_html = previous_html or "<p>No previous draft text.</p>"
    instructions = instructions.strip() or (
        "Improve clarity and freshness while preserving accuracy and every requirement."
    )

    original_topic = topic or previous_title
    base_prompt = _make_prompt(original_topic, niche_value)
    revision_prompt = f"""

REVISION MODE:
You are revising an existing draft, not starting completely unrelated content.
Read the previous draft and extra instructions carefully. Preserve accurate,
relevant content, manual edits, originality, Hinglish style, and all required
structure unless an extra instruction asks you to change it. Apply the extra
instructions precisely. Do not add invented facts or statistics. Examples such
as "make it simpler", "add FAQ", or "shorter" should change style/length while
keeping the post useful. Keep no Devanagari. Return corrected JSON only.

PREVIOUS DRAFT:
Title: {previous_title}
Image keyword: {previous_image_keyword or 'student using laptop'}
Labels: {json.dumps(previous_labels, ensure_ascii=False)}
HTML body (leading image was removed before revision; it will be restored):
{previous_html[:12000]}

EXTRA INSTRUCTIONS FROM USER:
{instructions}
""".strip()

    correction = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        logger.info("Asking Groq to revise draft (attempt %s/%s).", attempt, MAX_ATTEMPTS)
        prompt = base_prompt + "\n\n" + revision_prompt
        if correction:
            prompt += (
                f"\n\nYour previous response was rejected. Problem: {correction}\n"
                "Return corrected valid JSON only, following all original schema and language rules."
            )
        try:
            raw_response = _call_groq(prompt, settings)
            data = _extract_json(raw_response)
            revised = _render_html(data)
            logger.info("Revision generated; title=%s", revised.title)
            return revised
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            correction = str(exc)
            logger.warning("Bad/mismatched revision JSON (attempt %s): %s", attempt, exc)
            if attempt < MAX_ATTEMPTS:
                time.sleep(1.5 * attempt)
                continue
            raise RuntimeError(
                f"Groq did not return usable revised blog JSON after {MAX_ATTEMPTS} attempts: {exc}"
            ) from exc

    raise RuntimeError("Blog revision failed")  # pragma: no cover
