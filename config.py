"""Configuration for Blogger Agent.

Settings are read from a `.env` file in this folder. Real environment variables
(for example, GitHub Actions secrets) always work too; values already set in the
environment are not overwritten by python-dotenv.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
POSTED_TOPICS_FILE = BASE_DIR / "posted_topics.json"
USED_IMAGES_FILE = BASE_DIR / "used_images.json"

# Load local secrets/settings. Missing .env files are fine; useful error
# messages are shown later when a required key is actually needed.
load_dotenv(BASE_DIR / ".env")

DEFAULT_NICHE = (
    "AI tools, technology news, and student career tips for an Indian audience"
)
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"

# Optional author promotion. It is appended to every other post, not every post.
PORTFOLIO_AUTHOR = (os.getenv("AUTHOR_NAME") or "Urvashi").strip()
PORTFOLIO_URL = (
    os.getenv("PORTFOLIO_URL") or "https://portfolio-urvashi11.vercel.app/"
).strip()

# ---------------------------------------------------------------------------
# Niche keywords
# ---------------------------------------------------------------------------
# Edit this list to broaden or narrow which trending stories are picked.
# Matching is case-insensitive. Both single words and short phrases work.
NICHE_KEYWORDS: list[str] = [
    # AI / tech
    "AI",
    "artificial intelligence",
    "AI tools",
    "AI apps",
    "ChatGPT",
    "Gemini",
    "Claude",
    "Copilot",
    "machine learning",
    "automation",
    "prompt",
    "prompts",
    "generative AI",
    "tech",
    "technology",
    "technology news",
    "gadgets",
    "gadget",
    "apps",
    "app",
    "applications",
    "smartphone",
    "mobile",
    "Android",
    "iPhone",
    "software",
    "hardware",
    "internet",
    "cybersecurity",
    "data science",
    "startup",
    "startups",
    "robotics",
    "free tools",
    "free AI tools",
    "online tools",
    # Coding
    "coding",
    "programming",
    "Python",
    "JavaScript",
    "web development",
    "developer",
    "developers",
    "open source",
    "GitHub",
    # Students / careers
    "jobs",
    "job",
    "career",
    "careers",
    "career tips",
    "internship",
    "internships",
    "placement",
    "placements",
    "hiring",
    "recruitment",
    "freshers",
    "resume",
    "CV",
    "interview",
    "interviews",
    "work from home",
    "student",
    "students",
    "student career",
    "education",
    "exam",
    "exams",
    "competitive exams",
    "study",
    "learning",
    "online learning",
    "school",
    "college",
    "university",
    "admission",
    "admissions",
    "scholarship",
    "scholarships",
    "course",
    "courses",
    "JEE",
    "NEET",
    "UPSC",
    "CBSE",
]

# Curated fallback queries. At most two are used in a single run.
NICHE_SEARCH_TERMS: list[str] = [
    "AI tools for students India",
    "technology news India",
    "student career tips internships jobs",
    "free AI tools students",
    "coding jobs internships India",
]

# Topic keyword pools for morning (tech/AI) and evening (career) runs.
# Edit these lists in this file; matching is case-insensitive.
MORNING_KEYWORDS: list[str] = [
    "AI", "artificial intelligence", "AI tools", "ChatGPT", "Gemini", "Claude",
    "machine learning", "automation", "tech", "technology", "technology news",
    "gadgets", "apps", "applications", "smartphone", "mobile", "software",
    "hardware", "coding", "programming", "developer", "cybersecurity",
    "data science", "startup", "robotics", "open source", "GitHub",
]
EVENING_KEYWORDS: list[str] = [
    "student", "students", "career", "careers", "career tips", "jobs", "job",
    "internship", "internships", "placement", "placements", "hiring",
    "recruitment", "freshers", "resume", "CV", "interview", "interviews",
    "education", "exam", "exams", "study", "learning", "course", "courses",
    "scholarship", "scholarships", "free tools", "free AI tools", "AI tools",
    "student career", "JEE", "NEET", "UPSC", "CBSE",
]
MORNING_SEARCH_TERMS: list[str] = [
    "AI news India", "technology news India", "AI tools technology",
]
EVENING_SEARCH_TERMS: list[str] = [
    "student career tips India", "free AI tools students", "internships jobs students India",
]

@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    groq_api_key: str
    groq_model: str
    pixabay_api_key: str
    niche: str
    gmail_address: str = ""
    gmail_app_password: str = ""
    blogger_email: str = ""
    serpapi_api_key: str = ""
    google_api_key: str = ""
    google_cx: str = ""


def _env(name: str, default: str = "") -> str:
    """Read, trim, and clean an environment variable (handles pasted quotes)."""
    value = (os.getenv(name, default) or "").strip().strip("\ufeff")
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    return value


def get_settings() -> Settings:
    """Return current settings, applying safe defaults where possible."""
    return Settings(
        groq_api_key=_env("GROQ_API_KEY"),
        groq_model=_env("GROQ_MODEL", DEFAULT_GROQ_MODEL) or DEFAULT_GROQ_MODEL,
        pixabay_api_key=_env("PIXABAY_API_KEY"),
        niche=_env("NICHE", DEFAULT_NICHE) or DEFAULT_NICHE,
        gmail_address=_env("GMAIL_ADDRESS"),
        gmail_app_password=_env("GMAIL_APP_PASSWORD"),
        blogger_email=_env("BLOGGER_EMAIL"),
        serpapi_api_key=_env("SERPAPI_API_KEY"),
        google_api_key=_env("GOOGLE_API_KEY"),
        google_cx=_env("GOOGLE_CX"),
    )
