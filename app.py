"""Simple local Streamlit interface for Blogger Agent.

Run from this folder:
    streamlit run app.py

This UI does not change main.py. It reuses the same topic, writing, image,
publishing, draft/publish, labels, and topic-history modules.
"""

from __future__ import annotations

import os
import re
from typing import Any

import streamlit as st

from blogger_publisher import publish_post
from blog_writer import BlogPost, revise_blog, write_blog
from config import PORTFOLIO_URL, get_settings
from image_fetcher import add_image_to_html, fetch_image, image_html
from topic_finder import (
    Topic,
    find_topic,
    find_trending_topic_suggestions,
    load_used_topics,
    mark_topic_used,
)

# These patterns recognize the image block inserted by image_fetcher.py.
_IMAGE_PARAGRAPH_RE = re.compile(
    r"^\s*<p\b[^>]*>\s*<img\b[^>]*>\s*</p>\s*", re.IGNORECASE
)
_IMAGE_CREDIT_RE = re.compile(
    r"^\s*<p\b[^>]*>\s*Image from Pixabay\s*</p>\s*", re.IGNORECASE
)
_IMAGE_SRC_RE = re.compile(r"<img\b[^>]*\bsrc=\"([^\"]+)\"", re.IGNORECASE)


def _init_state() -> None:
    """Create session keys once; Streamlit reruns this file on every action."""
    defaults: dict[str, Any] = {
        "trending_topics": [],       # list[Topic]
        "selected_trending": "",
        "custom_topic": "",
        "title": "",
        "labels_text": "",           # comma-separated labels in the edit box
        "html_body": "",             # editable HTML, including optional image
        "image_keyword": "",
        "extra_instructions": "",
        "last_topic": None,          # original Topic used for inspiration
        "final_post_url": "",
        "publish_confirmation": False,
        "generated": False,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _topic_title(entry: Any) -> str:
    """Read a title from old string or newer dictionary history entries."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        for key in ("topic", "title", "headline", "name"):
            if entry.get(key):
                return str(entry[key])
    return ""


def _render_sidebar(settings_niche: str, language: str) -> None:
    """Show configuration and saved topic history in the sidebar."""
    st.sidebar.header("Settings")
    st.sidebar.markdown("**Niche**")
    st.sidebar.write(settings_niche)
    st.sidebar.markdown("**Language**")
    st.sidebar.write(language)

    st.sidebar.divider()
    st.sidebar.header("Previously used topics")
    try:
        used_topics = load_used_topics()
    except Exception as exc:
        st.sidebar.error(f"Could not read used_topics.json: {exc}")
        used_topics = []

    if not used_topics:
        st.sidebar.info("No topics used yet.")
    else:
        # Newest first, with a reasonable limit for a simple sidebar.
        titles = [_topic_title(entry) for entry in reversed(used_topics[-50:])]
        titles = [title for title in titles if title]
        for title in titles[:30]:
            st.sidebar.markdown(f"- {title}")
        if len(titles) > 30:
            st.sidebar.caption(f"Showing 30 of {len(titles)} saved topics.")


def _split_labels(value: str | list[str]) -> list[str]:
    """Turn comma-separated labels into a clean list of up to five labels."""
    if isinstance(value, list):
        raw_items = value
    else:
        raw_items = value.split(",")

    labels: list[str] = []
    for item in raw_items:
        label = str(item).strip().strip("#").strip()
        if label and label not in labels:
            labels.append(label)
        if len(labels) == 5:
            break
    return labels


def _topic_to_use() -> Topic:
    """Custom topic wins; then selected trending; then automatic find_topic."""
    custom = st.session_state.custom_topic.strip()
    if custom:
        return Topic(title=custom, source="Custom topic")

    selected = st.session_state.selected_trending.strip()
    if selected:
        for suggestion in st.session_state.trending_topics:
            if suggestion.title == selected:
                return suggestion
        return Topic(title=selected, source="Selected trending topic")

    return find_topic()


def _set_generated(post: BlogPost, topic: Topic) -> None:
    """Put a newly generated post into editable session fields."""
    html_body = add_image_to_html(post.html_body, post.image_keyword)
    st.session_state.title = post.title
    st.session_state.html_body = html_body
    st.session_state.labels_text = ", ".join(post.labels)
    st.session_state.image_keyword = post.image_keyword
    st.session_state.last_topic = topic
    st.session_state.final_post_url = ""
    st.session_state.generated = True


def _strip_leading_image(html_body: str) -> str:
    """Remove our optional leading Pixabay image + credit before revision."""
    without_image, image_count = _IMAGE_PARAGRAPH_RE.subn("", html_body, count=1)
    if image_count:
        without_image, _ = _IMAGE_CREDIT_RE.subn("", without_image, count=1)
    return without_image.lstrip()


def _leading_image_block(html_body: str) -> str:
    """Return currently inserted top image block, if one exists."""
    image_match = _IMAGE_PARAGRAPH_RE.match(html_body)
    if not image_match:
        return ""

    end = image_match.end()
    credit_match = _IMAGE_CREDIT_RE.match(html_body[end:])
    if credit_match:
        end += credit_match.end()
    return html_body[:end]


def _image_block(keyword: str) -> str:
    """Fetch one Pixabay image and return rendered image + credit HTML."""
    image = fetch_image(keyword)
    if not image:
        return ""
    return image_html(image, alt_override=image.get("alt"))


def _extract_image_src(html_body: str) -> str:
    match = _IMAGE_SRC_RE.search(html_body)
    return match.group(1).replace("&amp;", "&") if match else ""


def _show_error(action: str, exc: Exception) -> None:
    """Clear user-facing error; no secrets are intentionally printed."""
    message = str(exc).strip() or exc.__class__.__name__
    st.error(f"{action} failed: {message}")


def _post_url(result: dict, draft: bool) -> str:
    """Find a usable Blogger editor/public URL from API response."""
    post_id = str(result.get("id") or "").strip()
    if draft and post_id:
        blog_id = get_settings().blog_id.strip()
        if blog_id:
            return f"https://www.blogger.com/blog/post/edit/{blog_id}/{post_id}"
    return str(result.get("url") or result.get("htmlUrl") or "").strip()


def _post_to_blogger(draft: bool) -> None:
    """Send currently edited title/body/labels to Blogger; remember URL."""
    title = st.session_state.title.strip()
    content = st.session_state.html_body.strip()
    if not title:
        raise ValueError("Title cannot be empty.")
    if not content:
        raise ValueError("HTML body cannot be empty.")
    if not draft and not st.session_state.publish_confirmation:
        raise ValueError("Tick the confirmation checkbox before publishing.")

    labels = _split_labels(st.session_state.labels_text)
    result = publish_post(
        title=title,
        content=content,
        labels=labels,
        draft=draft,
    )

    post_url = _post_url(result, draft=draft)
    st.session_state.final_post_url = post_url

    # Use original trending/custom topic when available; generated title is only
    # a safe fallback. This feeds the same duplicate history used by main.py.
    topic = st.session_state.last_topic or Topic(title=title, source="Streamlit")
    portfolio_url = PORTFOLIO_URL or "https://portfolio-urvashi11.vercel.app/"
    portfolio_promo = portfolio_url in content.replace("&amp;", "&")
    mark_topic_used(topic, portfolio_promo=portfolio_promo)


def _render_saved_url() -> None:
    """Render final Blogger URL if Blogger returned/created one."""
    if not st.session_state.final_post_url:
        return
    url = st.session_state.final_post_url
    st.success("Blogger draft created." if "/post/edit/" in url else "Post published.")
    st.markdown(f"**Final post URL:** [{url}]({url})")
    st.code(url)


def main() -> None:
    st.set_page_config(page_title="Blogger Agent", page_icon="✍️", layout="wide")
    _init_state()
    settings = get_settings()

    st.title("Blogger Agent")
    st.caption("Generate, review, edit, revise, and send one Hinglish blog post.")

    # Display setting from .env. Current renderer targets Hinglish.
    language = (os.getenv("BLOG_LANGUAGE") or os.getenv("LANGUAGE") or "Hinglish").strip()
    _render_sidebar(settings.niche, language)

    st.subheader("1. Choose a topic")

    find_clicked = st.button("Find trending topics", help="Check Indian Google Trends/News and niche keywords.")
    if find_clicked:
        try:
            with st.spinner("Finding up to five fresh niche topics..."):
                suggestions = find_trending_topic_suggestions(limit=5)
            st.session_state.trending_topics = suggestions
            st.session_state.selected_trending = suggestions[0].title if suggestions else ""
            if suggestions:
                st.success(f"Found {len(suggestions)} trending suggestion(s).")
            else:
                st.warning("No matching trending topic found. Type a custom topic or generate with automatic fallback.")
        except Exception as exc:
            _show_error("Find trending topics", exc)

    suggestion_titles = [topic.title for topic in st.session_state.trending_topics]
    options = [""] + suggestion_titles
    st.selectbox(
        "Trending topic suggestions",
        options=options,
        key="selected_trending",
        format_func=lambda value: value or "Choose a trending topic...",
        disabled=not suggestion_titles,
    )
    st.text_input(
        "Or type your own custom topic",
        key="custom_topic",
        placeholder="Example: free AI tools for Indian students",
    )
    st.caption("Custom topic overrides the dropdown. If both are empty, automatic topic finding is used.")

    st.subheader("2. Generate")
    generate_clicked = st.button("Generate blog", type="primary")
    if generate_clicked:
        try:
            with st.spinner("Finding inspiration, writing Hinglish, and fetching an image..."):
                topic = _topic_to_use()
                post = write_blog(topic, niche=settings.niche)
                _set_generated(post, topic)
            st.success("Blog generated. Review and edit anything before posting.")
        except Exception as exc:
            _show_error("Generate blog", exc)

    if st.session_state.generated or st.session_state.html_body:
        st.divider()
        st.subheader("3. Review and edit")

        st.text_input("Title", key="title")

        st.markdown("**Revise with extra instructions**")
        st.text_input(
            "Extra instructions (e.g. make it simpler, add FAQ, shorter)",
            key="extra_instructions",
            placeholder="make it simpler",
        )
        regenerate_clicked = st.button("Regenerate")
        if regenerate_clicked:
            try:
                previous_body = _strip_leading_image(st.session_state.html_body)
                previous_draft = BlogPost(
                    title=st.session_state.title,
                    html_body=previous_body,
                    labels=_split_labels(st.session_state.labels_text),
                    image_keyword=st.session_state.image_keyword or "student using laptop",
                )
                original_topic = st.session_state.last_topic
                with st.spinner("Asking Groq to revise your current draft..."):
                    revised = revise_blog(
                        previous_draft=previous_draft,
                        instructions=st.session_state.extra_instructions,
                        topic=original_topic,
                        niche=settings.niche,
                    )

                # Keep the current image block. Use a new image only if no
                # image was present; use the separate Change image button to
                # replace an existing image.
                current_image = _leading_image_block(st.session_state.html_body)
                if current_image:
                    revised_html = current_image + revised.html_body
                else:
                    revised_html = add_image_to_html(
                        revised.html_body, revised.image_keyword
                    )

                st.session_state.title = revised.title
                st.session_state.html_body = revised_html
                st.session_state.labels_text = ", ".join(revised.labels)
                st.session_state.image_keyword = revised.image_keyword
                st.session_state.final_post_url = ""
                st.success("Revision generated. Your extra instructions were applied.")
            except Exception as exc:
                _show_error("Regenerate", exc)

        st.markdown("**Image**")
        st.text_input(
            "Image keyword",
            key="image_keyword",
            help="Short English keyword/phrase for Pixabay, e.g. student using laptop.",
        )
        change_image_clicked = st.button("Change image")
        if change_image_clicked:
            try:
                keyword = st.session_state.image_keyword.strip() or "student using laptop"
                with st.spinner("Fetching another Pixabay image..."):
                    new_image_block = _image_block(keyword)
                if not new_image_block:
                    st.warning("No image found for this keyword; current image was kept.")
                else:
                    rest = _strip_leading_image(st.session_state.html_body)
                    st.session_state.html_body = new_image_block + rest
                    st.success("Image changed; your other edits were preserved.")
            except Exception as exc:
                _show_error("Change image", exc)

        image_src = _extract_image_src(st.session_state.html_body)
        if image_src:
            st.image(image_src, caption="Image from Pixabay", use_container_width=True)
        else:
            st.info("No image inserted. Try Change image or continue without an image.")

        st.text_area(
            "HTML body (editable)",
            key="html_body",
            height=420,
            help="Edit HTML for p, h2, ul, li, optional img, and links. Preview updates on rerun.",
        )
        st.text_input(
            "Labels / tags (comma-separated, maximum 5)",
            key="labels_text",
            placeholder="AI tools, Student career, Technology",
        )

        st.subheader("4. Live preview")
        if st.session_state.html_body.strip():
            st.markdown(st.session_state.html_body, unsafe_allow_html=True)
        else:
            st.info("Generate or enter HTML to see a preview.")

        st.divider()
        st.subheader("5. Send to Blogger")

        draft_clicked = st.button("Save as Draft on Blogger")
        if draft_clicked:
            try:
                with st.spinner("Creating Blogger draft..."):
                    _post_to_blogger(draft=True)
                st.success("Saved as draft on Blogger.")
            except Exception as exc:
                _show_error("Save as Draft on Blogger", exc)

        st.checkbox(
            "I confirm this original content should be published publicly.",
            key="publish_confirmation",
            help="Required only for Publish; not required for a Blogger draft.",
        )
        publish_clicked = st.button(
            "Publish on Blogger",
            disabled=not st.session_state.publish_confirmation,
        )
        if publish_clicked:
            try:
                with st.spinner("Publishing to Blogger..."):
                    _post_to_blogger(draft=False)
                st.success("Published on Blogger.")
            except Exception as exc:
                _show_error("Publish on Blogger", exc)

        _render_saved_url()
    else:
        st.info("Choose a topic or type your own, then click Generate blog.")


if __name__ == "__main__":
    main()
