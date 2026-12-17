import os

import bleach
import httpx
import markdown
from google import genai
from google.genai._interactions import APIError as InteractionsAPIError
from markupsafe import Markup


MODEL = "gemini-4-hydrogen"
MARKDOWN_TAGS = {
    "a",
    "blockquote",
    "br",
    "code",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "li",
    "ol",
    "p",
    "pre",
    "strong",
    "em",
    "ul",
}


class AIServiceError(Exception):
    pass


def format_markdown(text: str) -> Markup:
    html = markdown.markdown(text, extensions=["fenced_code", "sane_lists"])
    safe_html = bleach.clean(
        html,
        tags=MARKDOWN_TAGS,
        attributes={"a": ["href", "title"], "code": ["class"]},
        protocols={"http", "https", "mailto"},
        strip=True,
    )
    return Markup(safe_html)


def generate_answer(prompt: str) -> str:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise AIServiceError(
            "Gemini is not configured. Set GEMINI_API_KEY in your terminal and restart Trace."
        )

    try:
        with genai.Client(api_key=api_key) as client:
            interaction = client.interactions.create(
                model=MODEL,
                input=prompt,
                store=False,
            )
    except (InteractionsAPIError, httpx.RequestError) as error:
        raise AIServiceError(
            "Gemini could not complete the request. Check your API key, free-tier quota, and internet connection."
        ) from error

    answer = interaction.output_text
    if not answer or not answer.strip():
        raise AIServiceError("Gemini returned an empty response. Please try again.")
    return answer.strip()
