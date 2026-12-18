"""Extract a short reusable paper profile from title and abstract."""
import json
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from citationclaw.config.prompt_loader import PromptLoader
from citationclaw.core.http_utils import deepseek_request_options

PROMPT = PromptLoader().get("paper_profile")


class Contribution(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    type: Literal["model", "method", "dataset", "benchmark", "framework",
                  "tool", "theory", "empirical", "survey"]
    name: str | None = Field(min_length=1)


class PaperProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    summary: str = Field(min_length=1)
    contributions: list[Contribution] = Field(max_length=3)


def normalize(text):
    return re.sub(r"[\s‐‑–—-]+", "", unicodedata.normalize("NFKC", text).casefold())


def parse_profile(text, title, abstract):
    profile = PaperProfile.model_validate_json(text)
    if not re.search(r"[一-鿿]", profile.summary):
        raise ValueError("Expected Chinese summary")
    source = normalize(title) + "\n" + normalize(abstract)
    seen = set()
    for item in profile.contributions:
        if item.name:
            key = normalize(item.name)
            if not key or key not in source or key in seen:
                raise ValueError("Unsupported or duplicate contribution name")
            seen.add(key)
    return profile.model_dump()


def for_entity_matching(profile):
    """Keep raw responses in the cache. Suppress descriptive English phrases."""
    contributions = []
    for item in profile["contributions"]:
        name = item["name"]
        # Bare lowercase descriptions are weak identifiers. Preserve acronyms,
        # named strategies and single tokens until disambiguation.
        if name and " " in name and re.fullmatch(r"[a-z0-9 -]+", name):
            item = {**item, "name": None}
        if item not in contributions:
            contributions.append(item)
    return {**profile, "contributions": contributions}


from citationclaw import live
@live.observed("提取贡献", lambda client,model,title,abstract: dict(subject=title))
async def extract_profile(client, model, title, abstract):
    if not abstract.strip():
        raise ValueError("Missing abstract")
    response = await client.chat.completions.create(
        model=model, temperature=0, max_tokens=256,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps(
                {"title": title, "abstract": abstract}, ensure_ascii=False)},
        ],
        **deepseek_request_options(str(client.base_url), model),
    )
    choice = response.choices[0]
    if choice.finish_reason != "stop":
        raise ValueError(f"Incomplete response: {choice.finish_reason}")
    return parse_profile(choice.message.content, title, abstract), response.usage
