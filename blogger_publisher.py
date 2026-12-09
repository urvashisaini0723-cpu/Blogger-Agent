"""Publish a post to Blogger API v3 using OAuth 2.0 for a Desktop app.

First run:
  1. Enable Blogger API in a Google Cloud project.
  2. Create an OAuth Client ID with application type "Desktop app".
  3. Download it as `client_secret.json` beside this file.
  4. Run `python main.py --draft` (or any non-dry-run command).
  5. A browser opens. Sign in and approve access.

The OAuth token is stored in `token.json`. Expired access tokens are refreshed
automatically. BLOG_ID comes from .env. `draft=True` sends Blogger `isDraft`.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Callable, TypeVar

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from config import CLIENT_SECRET_FILE, TOKEN_FILE, get_settings

logger = logging.getLogger(__name__)

# Blogger read/write scope. Blogger API v3 uses OAuth 2.0, not an API key.
SCOPES = ["https://www.googleapis.com/auth/blogger"]
BLOGGER_API_VERSION = "v3"
TOKEN_URI = "https://oauth2.googleapis.com/token"
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"

T = TypeVar("T")

def _env_oauth(name: str) -> str:
    """Read an OAuth environment variable without logging its value."""
    return (os.getenv(name) or "").strip()


def _oauth_client_id() -> str:
    return _env_oauth("GOOGLE_CLIENT_ID") or _env_oauth("BLOGGER_CLIENT_ID")


def _oauth_client_secret() -> str:
    return _env_oauth("GOOGLE_CLIENT_SECRET") or _env_oauth("BLOGGER_CLIENT_SECRET")


def _oauth_refresh_token() -> str:
    return _env_oauth("GOOGLE_REFRESH_TOKEN") or _env_oauth("BLOGGER_REFRESH_TOKEN")


def _json_from_env(name: str) -> dict:
    """Read a JSON object from an environment variable with a clear error."""
    raw = _env_oauth(name)
    if not raw:
        raise RuntimeError(f"Environment variable {name} is empty; expected JSON contents.")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Environment variable {name} does not contain valid JSON. "
            "Copy the complete file contents, not a path or partial JSON."
        ) from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"Environment variable {name} must contain a JSON object.")
    return value


def _refresh_with_retries(credentials: Credentials, attempts: int = 3) -> None:
    """Refresh OAuth access token with short retries for transient failures."""
    for attempt in range(1, attempts + 1):
        try:
            credentials.refresh(Request())
            return
        except RefreshError:
            if attempt == attempts:
                raise
            wait_seconds = 1.5 * attempt
            logger.warning(
                "OAuth refresh failed (attempt %s/%s); retrying in %.1fs",
                attempt,
                attempts,
                wait_seconds,
            )
            time.sleep(wait_seconds)


def _credentials_from_json_env() -> Credentials:
    """Load + refresh Blogger OAuth entirely from env JSON; no browser/files."""
    token_data = _json_from_env("BLOGGER_TOKEN_JSON")
    client_secret_data = _json_from_env("BLOGGER_CLIENT_SECRET_JSON")
    client_config = (
        client_secret_data.get("installed")
        or client_secret_data.get("web")
        or client_secret_data
    )

    # `token.json` normally already has client_id/client_secret. Supplement
    # them from `client_secret.json` if a shorter token JSON was supplied.
    token_data.setdefault("client_id", client_config.get("client_id"))
    token_data.setdefault("client_secret", client_config.get("client_secret"))
    token_data.setdefault("token_uri", client_config.get("token_uri") or TOKEN_URI)
    token_data.setdefault("refresh_token", client_config.get("refresh_token"))

    if not token_data.get("client_id"):
        raise RuntimeError("Blogger OAuth client_id is missing from BLOGGER_CLIENT_SECRET_JSON/BLOGGER_TOKEN_JSON.")
    if not token_data.get("client_secret"):
        raise RuntimeError("Blogger OAuth client_secret is missing from BLOGGER_CLIENT_SECRET_JSON/BLOGGER_TOKEN_JSON.")

    credentials = Credentials.from_authorized_user_info(token_data, SCOPES)
    if credentials.valid:
        return credentials
    if not credentials.refresh_token:
        raise RuntimeError(
            "BLOGGER_TOKEN_JSON has no usable access token or refresh_token. "
            "Authorize locally and copy complete token.json."
        )

    try:
        _refresh_with_retries(credentials)
    except RefreshError as exc:
        raise RuntimeError(
            "Blogger OAuth refresh failed in unattended env-JSON mode. "
            "Check BLOGGER_TOKEN_JSON + BLOGGER_CLIENT_SECRET_JSON, required "
            "Blogger scope, revoked/expired refresh token, or network access. "
            "No browser will be opened in this mode."
        ) from exc

    if not credentials.valid:
        raise RuntimeError("Blogger OAuth refresh completed but access token is still invalid.")
    logger.info("Loaded Blogger OAuth from env JSON and refreshed/validated token.")
    return credentials


def _credentials_from_env_refresh_token() -> Credentials | None:
    """Use an existing refresh token without requiring token.json on disk."""
    client_id = _oauth_client_id()
    client_secret = _oauth_client_secret()
    refresh_token = _oauth_refresh_token()
    if not (client_id and client_secret and refresh_token):
        return None
    return Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
        scopes=SCOPES,
    )


def _run_oauth_flow() -> Credentials:
    """Open Desktop OAuth using client_secret.json or OAuth env variables."""
    logger.info("Opening a browser for first-time Blogger authorization.")

    if CLIENT_SECRET_FILE.exists():
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET_FILE), SCOPES)
    elif _oauth_client_id() and _oauth_client_secret():
        client_config = {
            "installed": {
                "client_id": _oauth_client_id(),
                "client_secret": _oauth_client_secret(),
                "auth_uri": AUTH_URI,
                "token_uri": TOKEN_URI,
                "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                "redirect_uris": ["http://localhost"],
            }
        }
        flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
    else:
        raise FileNotFoundError(
            "Blogger OAuth setup is incomplete: client_secret.json was not found "
            f"at {CLIENT_SECRET_FILE}. Create an OAuth Client ID of type "
            "'Desktop app', download it, and save it here as client_secret.json. "
            "Alternatively set GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET, or "
            "GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET + GOOGLE_REFRESH_TOKEN. "
            "Keep secrets private."
        )

    return flow.run_local_server(port=0, open_browser=True)


def _load_credentials() -> Credentials:
    """Load token.json/env token, refresh it, or run Desktop OAuth."""
    # Unattended GitHub Actions / CI mode. Both variables contain complete JSON
    # documents (not paths/secrets-file names). This path NEVER reads token.json
    # or client_secret.json, NEVER saves files, and NEVER opens a browser.
    if _env_oauth("BLOGGER_TOKEN_JSON") and _env_oauth("BLOGGER_CLIENT_SECRET_JSON"):
        return _credentials_from_json_env()

    credentials: Credentials | None = None

    if TOKEN_FILE.exists():
        try:
            credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
        except (ValueError, OSError) as exc:
            logger.warning("Could not read %s (%s); starting OAuth again.", TOKEN_FILE, exc)
            credentials = None

    # Some users keep an existing Google OAuth refresh token in .env instead
    # of token.json. Required: client ID + client secret + refresh token.
    if credentials is None:
        credentials = _credentials_from_env_refresh_token()

    if credentials and credentials.valid:
        return credentials

    if credentials and credentials.refresh_token:
        try:
            logger.info("Refreshing Blogger OAuth access token.")
            _refresh_with_retries(credentials)
            _save_credentials(credentials)
            return credentials
        except RefreshError as exc:
            logger.warning("Token refresh failed (%s); starting OAuth again.", exc)
            credentials = None

    credentials = _run_oauth_flow()
    _save_credentials(credentials)
    return credentials


def _save_credentials(credentials: Credentials) -> None:
    """Persist OAuth token data. token.json is git-ignored."""
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")
    logger.info("Saved Blogger OAuth token to %s", TOKEN_FILE)


def _is_transient(exc: Exception) -> bool:
    """Whether an API/network error looks safe to retry."""
    if isinstance(exc, HttpError):
        status = exc.resp.status if exc.resp is not None else None
        return status == 429 or (status is not None and status >= 500)
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return True
    # httplib2/requests transport errors are not always OSError subclasses.
    # Match their common names without hiding permanent 4xx API mistakes.
    return exc.__class__.__name__ in {
        "TransportError",
        "ServerNotFoundError",
        "ConnectionResetError",
        "RemoteDisconnected",
        "SSLError",
        "Timeout",
        "ConnectTimeout",
        "ReadTimeout",
        "HTTPException",
    }


def _with_retries(operation: Callable[[], T], description: str, attempts: int = 3) -> T:
    """Retry transient network/server errors; fail fast on permanent errors."""
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as exc:
            if attempt == attempts or not _is_transient(exc):
                if isinstance(exc, HttpError):
                    status = exc.resp.status if exc.resp is not None else "unknown"
                    message = exc.content.decode("utf-8", errors="replace")[:800]
                    hint = _http_hint(status)
                    raise RuntimeError(
                        f"Blogger API {description} failed (HTTP {status}): "
                        f"{message} {hint}"
                    ) from exc
                raise
            wait_seconds = 2 * attempt
            logger.warning(
                "%s failed (attempt %s/%s): %s; retrying in %ss",
                description,
                attempt,
                attempts,
                exc,
                wait_seconds,
            )
            time.sleep(wait_seconds)
    raise RuntimeError(f"Blogger API {description} failed after retries")  # pragma: no cover


def _http_hint(status: object) -> str:
    if status == 401:
        return "Your OAuth token may be invalid; delete token.json and authorize again."
    if status == 403:
        return (
            "Check that Blogger API is enabled, your account has access to this "
            "blog, OAuth scope is correct, and BLOG_ID is right."
        )
    if status == 404:
        return "Check BLOG_ID and that the blog exists."
    if status == 400:
        return "Check title/content/labels and Blogger API request details."
    return ""


def publish_post(
    title: str,
    content: str,
    labels: list[str] | None = None,
    draft: bool = False,
    blog_id: str | None = None,
) -> dict:
    """Insert one Blogger post; return Blogger's response dictionary.

    `draft=True` creates an unpublished draft. `draft=False` publishes.
    `blog_id` defaults to BLOG_ID from .env.
    """
    title = (title or "").strip()
    content = (content or "").strip()
    if not title:
        raise ValueError("Cannot publish a post with an empty title.")
    if not content:
        raise ValueError("Cannot publish a post with empty HTML content.")

    settings = get_settings()
    selected_blog_id = (blog_id or settings.blog_id).strip()
    if not selected_blog_id:
        raise ValueError(
            "BLOG_ID is missing. Add your Blogger blog ID to .env. "
            "You can find it in Blogger settings or in your blog dashboard URL."
        )

    clean_labels: list[str] = []
    for label in labels or []:
        label_text = str(label).strip()
        if label_text and label_text not in clean_labels:
            clean_labels.append(label_text[:50])
        if len(clean_labels) == 5:
            break

    body = {
        "kind": "blogger#post",
        "title": title,
        "content": content,
        "labels": clean_labels,
    }

    credentials = _load_credentials()
    service = build("blogger", BLOGGER_API_VERSION, credentials=credentials)

    logger.info(
        "Sending Blogger post title=%r draft=%s labels=%s blog_id=%s",
        title,
        draft,
        clean_labels,
        selected_blog_id,
    )

    def insert_post() -> dict:
        request = service.posts().insert(
            blogId=selected_blog_id,
            body=body,
            isDraft=draft,
        )
        result = request.execute()
        return result if isinstance(result, dict) else {}

    post = _with_retries(insert_post, "post insertion")
    returned_post_url = post.get("url") or post.get("htmlUrl") or ""
    post_id = post.get("id") or ""
    mode = "draft" if draft else "published post"

    if draft and post_id:
        # Blogger often returns the blog home URL for a draft. The classic
        # Blogger editor URL needs blogId + postId and is more useful.
        post_url = f"https://www.blogger.com/blog/post/edit/{selected_blog_id}/{post_id}"
    else:
        post_url = returned_post_url

    if post_url:
        print(f"Final post URL: {post_url}")
        logger.info("Blogger %s created successfully: %s", mode, post_url)
    elif post_id:
        print(f"Blogger {mode} created; no public URL returned yet. Post ID: {post_id}")
        logger.info("Blogger %s created; id=%s; no URL returned.", mode, post_id)
    else:
        print(f"Blogger {mode} created; no URL was returned.")
        logger.info("Blogger %s created; response=%s", mode, post)

    return post


# Backwards-compatible, beginner-friendly aliases.
def publish_blogger_post(
    title: str,
    html_content: str,
    labels: list[str] | None = None,
    is_draft: bool = False,
) -> dict:
    """Alias for publish_post using `isDraft`-style naming."""
    return publish_post(title=title, content=html_content, labels=labels, draft=is_draft)


def create_draft(title: str, content: str, labels: list[str] | None = None) -> dict:
    """Create a Blogger draft."""
    return publish_post(title=title, content=content, labels=labels, draft=True)
