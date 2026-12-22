"""Separate a room name from dimensions without interpreting the drawing scale."""
import re
from unicodedata import normalize

# Matches dimensions such as 3500 X 3000, 3.5 × 4 m and 12'-6" x 10'.
_DISTANCE = r"""\d+(?:[.,]\d+)?(?:\s*['′]\s*-?\s*(?:\d+(?:[.,]\d+)?)?)?\s*(?:["″]|mm|cm|ft|in|m)?"""
DIMENSION = re.compile(rf"""(?:^|\s|\()\s*{_DISTANCE}\s*[x×✕*]\s*{_DISTANCE}\s*\)?\s*$""",re.I)


def parts(value):
    """Keep unrelated annotations and competing names separate for review."""
    text=normalize("NFKC",value).replace(r"\P","\n").replace("^J","\n")
    lines=[]
    for raw in text.splitlines():
        compact=" ".join(raw.split())
        match=DIMENSION.search(compact)
        if match:
            compact=compact[:match.start()].rstrip(" (:-")
        if compact:
            lines.append(compact)
    if len(lines)==2 and lines[1].casefold()=="room" and lines[0].casefold() in (
            "bed","living","dining","master bed","guest","server","meeting","store","drawing"):
        return [" ".join(lines)]
    return lines
