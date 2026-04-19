"""
Vision utilities, downloads images and calls GPT-4o to generate a concise
English description of what each image shows.

Used by the non-text content rule (1.1.1) to evaluate whether an image's
alt text is functionally equivalent to its visual content. Accepts optional
surrounding page text as context so the model can judge the image's role.
"""

import requests
from io import BytesIO
from PIL import Image
from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage
from .config import make_llm, IMAGE_FETCH_TIMEOUT_S, VISION_CONTEXT_MAX_CHARS

# Standard headers to mimic a real browser and avoid blocking by servers
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://commons.wikimedia.org/",
}

# Generate a concise description of an image using GPT-4o
def describe_image_with_gpt(image_url: str, api_key: str, context: str = "") -> str:
    """Download image and get a concise GPT-4o visual description."""
    try:
        response = requests.get(
            image_url,
            headers=DEFAULT_HEADERS,
            timeout=IMAGE_FETCH_TIMEOUT_S,
            allow_redirects=True,
        )
        response.raise_for_status()

        # Validate it's actually an image
        Image.open(BytesIO(response.content))

    except Exception as e:
        return f"[Error: cannot fetch image: {e}]"

    try:
        llm = make_llm(api_key)

        prompt_text = "Describe this image in one concise English sentence."

        if context and isinstance(context, str):
            safe_context = context[:VISION_CONTEXT_MAX_CHARS]
            prompt_text += f" Context: This image appears near the text: '{safe_context}'."

        msg = HumanMessage(
            content=[
                {"type": "text", "text": prompt_text},
                {"type": "image_url", "image_url": {"url": image_url}},
            ]
        )

        res = llm.invoke([msg])
        return res.content.strip()

    except Exception as e:
        return f"[Error describing image: {e}]"
