"""
Wake-word matching that copes with speech-recognition mishearings.

Whisper often writes a name slightly wrong ("Atlas" → "at last", "Atlus";
"Jarvis" → "Jervis"), so we accept:
  * the exact name anywhere in the sentence
  * close spellings / known mishearings near the start or end of the sentence
    (where people naturally put a name), so ordinary words mid-sentence
    don't trigger it by accident.
"""

import re
from difflib import SequenceMatcher

# Known mishearings, keyed by wake word
VARIANTS = {
    "atlas": {"atlus", "atless", "atlis", "atlass", "atlast", "atlases", "outlas", "atlis"},
    "nova": {"novah", "novva", "novo", "nover"},
    "jarvis": {"jervis", "javis", "jarvas", "jarvus", "jarviss"},
    "echo": {"ekko", "eko"},
}
FILLERS = {"hey", "hi", "ok", "okay", "oi", "yo", "hello", "right", "so"}


def _norm(word: str) -> str:
    w = word.lower().strip("'")
    return w[:-2] if w.endswith("'s") else w


def _close(candidate: str, wake: str) -> bool:
    if candidate == wake or candidate in VARIANTS.get(wake, set()):
        return True
    if len(candidate) < 3 or abs(len(candidate) - len(wake)) > 2:
        return False
    return SequenceMatcher(None, candidate, wake).ratio() >= (0.8 if len(wake) <= 4 else 0.75)


def match_wake(text: str, wake: str) -> tuple[bool, str]:
    """Returns (was the assistant addressed?, the request with the name removed)."""
    wake = wake.lower().strip()
    tokens = list(re.finditer(r"[A-Za-z']+", text))
    if not tokens or not wake:
        return False, text.strip()
    n = len(tokens)
    hit = None  # (first token index, last token index)

    # 1) exact name anywhere
    for i, t in enumerate(tokens):
        if _norm(t.group()) == wake:
            hit = (i, i)
            break
    # 2) close match / mishearing near the start or end (single words and word pairs)
    if hit is None:
        positions = sorted(set(list(range(min(3, n))) + list(range(max(0, n - 2), n))))
        for i in positions:
            if _close(_norm(tokens[i].group()), wake):
                hit = (i, i)
                break
            # two words heard for one ("at last" → "atlast"): only at the very start,
            # since "…finished it at last" is a normal way to end a sentence
            if i <= 1 and i + 1 < n and _close(_norm(tokens[i].group()) + _norm(tokens[i + 1].group()), wake):
                hit = (i, i + 1)
                break
    if hit is None:
        return False, text.strip()

    first, last = hit
    # also drop a greeting right before the name ("hey Atlas")
    if first > 0 and _norm(tokens[first - 1].group()) in FILLERS:
        first -= 1
    start, end = tokens[first].start(), tokens[last].end()
    after = text[end:]
    if not re.search(r"[A-Za-z0-9]", after):      # name was last: keep the "?" or "."
        request = text[:start].rstrip(" ,;:-") + after.strip(" ,;:-")
    else:
        request = text[:start].rstrip(" ,;:-") + " " + after.lstrip(" ,.;:!?-")
    request = request.strip()
    request = re.sub(r"\s+([,.!?])", r"\1", request)
    request = re.sub(r"^[\s,.;:!?-]+", "", request)
    if request and request[0].islower():
        request = request[0].upper() + request[1:]
    return True, request
