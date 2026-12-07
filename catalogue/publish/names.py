"""Clean a Wikivoyage listing name for display (Track 3, PR b1).

Names arrive with wiki markup: `[[links]]`, `[https://... external links]`, `''italic''`, HTML
entities and tags, and template fragments. Only the name is changed; a place key never is. A name
that is still not text after cleaning (an address with no label, a template that spilled into the
field, a control character) gives None: the caller leaves the place out and counts it, because
guessing a name would invent data. Nothing here is country-specific.
"""

import html
import re
import unicodedata
from typing import Any

_ENTITY = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);")
_BANG = re.compile(r"\{\{\s*!\s*\}\}")  # the template for a literal "|"
_TEMPLATE = re.compile(r"\{\{[^{}]*\}\}")
_WIKILINK = re.compile(r"\[\[([^\[\]|]*)(?:\|([^\[\]]*))?\]\]")
_EXTERNAL_LINK = re.compile(r"\[(?:https?:)?//[^\s\]]*(?:[ \t]+([^\]]*))?\]")
_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG = re.compile(r"</?[a-zA-Z][^<>]*>")
_SPACES = re.compile(r"[  ]+")
_BAD = re.compile(r"[\x00-\x1f\x7f-\x9f]|\{\{|\}\}|\[\[|\]\]")


def _label(match: re.Match[str]) -> str:
    target, label = match.group(1), match.group(2)
    if label is not None:
        return label
    return target.split("#", 1)[0]  # no label: the page name, without a section


def clean_name(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = _ENTITY.sub(lambda m: html.unescape(m.group(0)), raw)
    text = _BANG.sub("|", text)
    for _ in range(5):  # nested templates: innermost first
        stripped = _TEMPLATE.sub("", text)
        if stripped == text:
            break
        text = stripped
    text = _WIKILINK.sub(_label, text)
    text = _EXTERNAL_LINK.sub(lambda m: m.group(1) or "", text)
    text = text.replace("'''", "").replace("''", "")
    text = _TAG.sub("", _BREAK.sub(" ", text))
    text = _SPACES.sub(" ", text).strip()
    if not text or _BAD.search(text):
        return None
    return text


_ARTICLE = re.compile(r"^(?:the|le|la|les|el|los|las|il|der|die|das|l) ")
_NOT_WORD = re.compile(r"[\W_]+")
_LIGATURES = str.maketrans({"œ": "oe", "æ": "ae"})  # no accent to strip: fold them to two letters


def match_name(raw: Any) -> str:
    """A name reduced for comparing two listings of one place: cleaned, without accents, case,
    ligatures (œ, æ), punctuation or a leading article. Empty when nothing is left (such a name
    never matches)."""
    text = clean_name(raw) or ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    text = text.translate(_LIGATURES)
    text = _NOT_WORD.sub(" ", text).strip()
    return _ARTICLE.sub("", text).strip()
