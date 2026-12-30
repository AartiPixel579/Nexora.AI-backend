"""Pictures in answers (decision 0041).

A company can add pictures (PNG, JPG, WebP) as knowledge. The ingestion worker stores what
each picture shows, search words and its text, so it is found like any page. When such a
passage is handed to the answer model, it is marked "Picture: <name>", and the model may
ask to show it with a last line [[PICTURE:n]] (n = the passage number):
- when the customer asks to see a picture, photo, menu, map, brochure, ... in any language
  and wording (the model understands "foto del menú" or "can I see the shop?"), or
- when the picture is the best match for the question.
chat removes the line and adds the picture to the answer (at most MAX_PICTURES). The widget
and the dashboard then ask for a short-lived link: GET .../conversations/{id}/images/{source}.
"""

from __future__ import annotations

import re
import uuid

MAX_PICTURES = 2

RULES = """
Pictures: a passage marked "Picture:" describes a picture that can be shown to the customer.
Add a line [[PICTURE:n]] at the very end (n = that passage's number, at most two such lines)
when the customer asks to see a picture, photo, image, scan, menu, map, plan, brochure or
similar (in any language or wording), or when that picture is the best match for the
question. Still answer in words as usual. Never say you cannot show pictures, and never
mention this line."""

_MARK = re.compile(r"\[\[\s*PICTURE\s*:\s*(\d+)\s*\]\]", re.IGNORECASE)


def chosen(
    text: str, passage_sources: dict[int, uuid.UUID], names: dict[uuid.UUID, str]
) -> tuple[str, list[dict]]:
    """(the answer without the marks, the pictures to show: [{knowledge_source_id, name}]).

    passage_sources: passage number -> source id of the passages marked as pictures. A mark
    for any other number (or a source that is not a picture) is dropped."""
    picked: list[dict] = []
    for found in _MARK.finditer(text or ""):
        source_id = passage_sources.get(int(found.group(1)))
        if source_id is None or source_id not in names:
            continue
        if any(item["knowledge_source_id"] == str(source_id) for item in picked):
            continue
        picked.append({"knowledge_source_id": str(source_id), "name": names[source_id]})
        if len(picked) == MAX_PICTURES:
            break
    clean = _MARK.sub("", text or "")
    clean = re.sub(r"[ \t]+\n", "\n", clean).strip()
    return clean, picked


def strip(text: str) -> str:
    """Marks removed (a reply that shows no picture, e.g. after a hand-over mark)."""
    return _MARK.sub("", text or "").strip()
