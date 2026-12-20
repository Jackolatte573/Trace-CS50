import os

import bleach
import httpx
import markdown
from google import genai
from google.genai._interactions import APIError as InteractionsAPIError
from markupsafe import Markup


GEMINI_MODEL = "gemini-4-hydrogen"
ALLOWED_MARKDOWN_TAGS = {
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


class AIRequestError(Exception):
    pass


def format_safe_markdown(markdown_text: str) -> Markup:
    rendered_html = markdown.markdown(
        markdown_text, extensions=["fenced_code", "sane_lists"]
    )
    sanitized_html = bleach.clean(
        rendered_html,
        tags=ALLOWED_MARKDOWN_TAGS,
        attributes={"a": ["href", "title"], "code": ["class"]},
        protocols={"http", "https", "mailto"},
        strip=True,
    )
    return Markup(sanitized_html)


def generate_gemini_response(prompt_text: str) -> str:
    gemini_api_key = os.environ.get("GEMINI_API_KEY")
    if not gemini_api_key:
        raise AIRequestError(
            "Gemini is not configured. Set GEMINI_API_KEY in your terminal and restart Trace."
        )

    try:
        with genai.Client(api_key=gemini_api_key) as gemini_client:
            gemini_interaction = gemini_client.interactions.create(
                model=GEMINI_MODEL,
                input=prompt_text,
                store=False,
            )
    except (InteractionsAPIError, httpx.RequestError) as provider_error:
        raise AIRequestError(
            "Gemini could not complete the request. Check your API key, free-tier quota, and internet connection."
        ) from provider_error

    generated_response = gemini_interaction.output_text
    if not generated_response or not generated_response.strip():
        raise AIRequestError("Gemini returned an empty response. Please try again.")
    return generated_response.strip()
