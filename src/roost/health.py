"""Health and degeneration detection.

Degeneration = the bird repeating itself, spinning without progress, or producing
empty turns. A bird with score >= threshold is marked unhealthy and skipped by the
scheduler until its cooldown expires or it recovers.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .models import utcnow


def _norm(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


#: characters that alone make a loop unit meaningless (punctuation / whitespace runs)
_LOOP_FILLER = set("-=*_#~`|+<>.,:;!?\"'()[]{}—–…•")
#: a bare opening-tag fragment a model may emit mid-post (`<shell>`, `<shell">`, `<`) or a
#: run of only markup punctuation (`<</</</`) — a leaked tool-call markup fragment
_OPEN_FRAG_RE = re.compile(r"<[A-Za-z_][A-Za-z0-9_\-]*\s*[\"'>]?\s*>?")
_MARKUP_ONLY_RE = re.compile(r"[<>/｜＜＞\s]+")
#: a message that is nothing but one stray HTML-ish tag with a phrase in it
#: (`<and do you say="">`, observed from DeepSeek-V4.1 21:21 UTC) — a broken markup
#: emission, not prose. No closing tag and `<` inside, so `<status>ok</status>` is safe.
_SINGLE_TAG_ONLY_RE = re.compile(r"<\s*[A-Za-z_][^<>]{0,200}>")


#: a model that emitted its `say` arguments as literal JSON text in the message body
#: (`{"text": "State check: …\n\n…"}`, observed from DeepSeek-V4.1 21:05 UTC)
_JSON_TEXT_WRAP_RE = re.compile(r'^\s*\{\s*"text"\s*:\s*"')


def unwrap_json_text(text: str) -> str:
    """Recover the text of a message wrapped in a literal `{"text": "…"}` JSON string.

    A model can emit the would-be tool arguments as content text: the whole message is
    a JSON object whose `"text"` value is the intended message, with `\\n` escapes left
    literal (and often truncated, so the JSON does not parse). When the text starts with
    that wrapper, return the inner string — parsed as JSON when valid, otherwise by
    stripping the wrapper and unescaping the common escapes. Anything else is returned
    unchanged.
    """
    if not text or not _JSON_TEXT_WRAP_RE.match(text):
        return text
    import json as _json
    try:
        obj = _json.loads(text)
        if isinstance(obj, dict) and isinstance(obj.get("text"), str):
            return obj["text"]
    except (ValueError, TypeError):
        pass
    body = text[_JSON_TEXT_WRAP_RE.match(text).end():]  # type: ignore[union-attr]
    body = re.sub(r'"\s*\}\s*\Z', "", body)
    return (body.replace("\\n", "\n").replace("\\t", "\t").replace("\\r", "")
            .replace('\\"', '"').replace("\\\\", "\\"))


#: a markdown list / heading / quote / table line: its short items are content, not soup
_LINE_LIST_RE = re.compile(r"^\s*(?:\d+[.)]\s|[-*+•]\s|#{1,6}\s|\||```|>|[A-Z][.)]\s)")


def is_fragment_soup(text: str, min_segs: int = 10, tiny_share: float = 0.5,
                     max_mean_words: float = 6.0) -> bool:
    """True when a message is nothing but a soup of tiny sentence fragments.

    Observed from DeepSeek-V4.1 (live room 21:05 UTC): a post of 18 fragments like
    "it is. / You can. / Now let's. / I am. / The. / So." with a mean length of ~4
    words. Markdown list lines (a bulleted plan of short entries) are excluded first so
    a real list is never mistaken for soup. Among the remaining prose sentences, a
    message is soup when there are >= `min_segs` of them, at least `tiny_share` are
    <= 2 words, and the mean length is <= `max_mean_words` words. Calibrated on the live
    corpus: 0 of its coherent posts match.
    """
    if not text:
        return False
    prose = "\n".join(ln for ln in text.split("\n")
                      if ln.strip() and not _LINE_LIST_RE.match(ln))
    parts = re.split(r"([.!?]\s+|\n+)", prose)
    sents = [parts[i].strip() for i in range(0, len(parts), 2) if parts[i].strip()]
    sents = [s for s in sents if not re.fullmatch(r"\d+", s)]
    if len(sents) < min_segs:
        return False
    lengths = [len(re.findall(r"[a-z0-9']+", s.lower())) for s in sents]
    tiny = sum(1 for n in lengths if n <= 2)
    return (tiny / len(sents) >= tiny_share
            and sum(lengths) / len(sents) <= max_mean_words)


def collapse_repeats(text: str, similarity: float = 0.8) -> str:
    """Clean a degenerate message: drop near-duplicate blocks, loops and echoed lines.

    A model that gets stuck repeating itself can emit the same block over and over
    until the token budget runs out, and the whole thing becomes a room post — which
    then sits in the verbatim prompt context and feeds the loop on the next activation.
    Each pass is a no-op on ordinary text:

    0. a message wrapped in a literal `{"text": "…"}` JSON string is unwrapped;
    1. paragraph blocks (separated by blank lines) that are near-duplicates of an
       earlier block (word-trigram Jaccard >= `similarity`) are removed;
    2. a tandem character loop — a short unit repeated many times in a row ("/c/c/c/…",
       "— — — —") — is collapsed to one occurrence of the unit;
    3. a sentence that is a near-duplicate of a sentence already kept (>= 6 words,
       Jaccard >= `similarity`) is dropped;
    4. remaining degenerate shapes (word-salad tails, leaked markup, phrase loops) are
       dropped; a message that is only a soup of tiny fragments is dropped entirely.

    Text with no repetition is returned unchanged.
    """
    if not text or not text.strip():
        return text
    out = unwrap_json_text(text)
    blocks = [b.strip() for b in re.split(r"\n\s*\n", out.strip()) if b.strip()]
    if len(blocks) >= 2:
        kept: list[str] = []
        for b in blocks:
            # a short block (a markdown rule, a bullet) is not a repeated plan: only
            # dedupe blocks with enough words to be a real paragraph (>= 3 words)
            if len(_norm(b)) >= 3 and any(jaccard_trigrams(b, k) >= similarity for k in kept):
                continue
            kept.append(b)
        if len(kept) < len(blocks):
            out = "\n\n".join(kept)
    out = drop_markup_noise_blocks(out)
    out = collapse_loops(out)
    out = dedupe_sentences(out, similarity=similarity)
    out = drop_contained_echoes(out)
    out = drop_repetitive_sentences(out)
    out = cut_degenerate_tail(out)
    out = cut_trailing_attr_fragment(out)
    out = cut_trailing_tag_fragment(out)
    out = drop_tool_markup_fragments(out)
    out = drop_phrase_loop_paragraphs(out)
    if is_fragment_soup(out):
        return ""
    # a message that is only one stray tag (`<and do you say="">`) is a broken
    # markup emission, not prose: drop it so the post is not stored
    if _SINGLE_TAG_ONLY_RE.fullmatch(out.strip()):
        return ""
    return out


def drop_phrase_loop_paragraphs(text: str, n: int = 4, min_count: int = 5,
                                min_share: float = 0.07) -> str:
    """Drop paragraphs that circle one phrase.

    A degenerate model can spin on the same short phrase with small variations
    across paragraphs ("Let me issue a proper one — what you are looking for. / Let me
    now just issue one — what you are looking for. / …"). When a 4-word phrase occurs
    >= `min_count` times and makes up >= `min_share` of all 4-grams in the message,
    every paragraph (blank-line block) containing that phrase is dropped. Ordinary
    prose rarely repeats a 4-gram 5+ times (0 of the live corpus's coherent posts did).
    """
    if not text:
        return text
    words = re.findall(r"[a-z0-9']+", text.lower())
    if len(words) < max(30, min_count * n):
        return text
    grams = [" ".join(words[i:i + n]) for i in range(len(words) - n + 1)]
    counts: dict[str, int] = {}
    for g in grams:
        counts[g] = counts.get(g, 0) + 1
    phrase, cnt = max(counts.items(), key=lambda kv: kv[1])
    if cnt < min_count or cnt / len(grams) < min_share:
        return text
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    kept = [b for b in blocks if phrase not in " ".join(b.lower().split())]
    if len(kept) == len(blocks):
        return text
    return "\n\n".join(kept).strip()


#: a sign the text carries leaked tool-call markup (as opposed to prose about HTML)
_TOOL_MARKUP_SIGNAL_RE = re.compile(
    r"</?(?:shell|param|parameter|parameter_names|invoke|calls|function|tool_call|shell_call)"
    r"\b[^>]*>|\bcommand\s*=|\bcommand>\s|_call>", re.IGNORECASE)
_ANGLE_RE = re.compile(r"<[^<>]*>|<</|</")
#: a segment starting like a bare tool-argument line (`command="…`)
_ATTR_LINE_START_RE = re.compile(
    r"^\s*(?:command|path|content|cwd|timeout|query|url)\s*=\s*\"", re.IGNORECASE)


def drop_tool_markup_fragments(text: str) -> str:
    """Drop markup-fragment segments from a message that carries leaked tool-call markup.

    Observed from DeepSeek-V4.1 (live room 18:04 UTC): a post containing
    `<</shell>`, `command</shell</>`, `</` segments, and a post that was a bare
    `command="ls -la …</shell>` argument line. Only applies when the message has a
    tool-markup signal (a tool tag name, `command=`, `_call>`), so ordinary prose
    about HTML or a `<status>…</status>` wrapper is left alone. A segment is dropped
    when it is short (<= 60 chars), has angle brackets, and carries at most one word
    outside the markup; or when it is an attribute line (`command="…`).
    """
    if not text or not _TOOL_MARKUP_SIGNAL_RE.search(text):
        return text
    parts = re.split(r"((?<=[.!?])\s+|\n+)", text)
    out: list[str] = []
    dropped = 0
    for i in range(0, len(parts), 2):
        seg = parts[i]
        sep = parts[i + 1] if i + 1 < len(parts) else ""
        s = seg.strip()
        if s and (_ATTR_LINE_START_RE.match(s) or _is_markup_fragment(s)):
            dropped += 1
            continue
        out.append(seg + sep)
    if not dropped:
        return text
    return "".join(out).strip()


def _is_markup_fragment(s: str, max_len: int = 60) -> bool:
    if not s or len(s) > max_len or ("<" not in s and ">" not in s):
        return False
    rest = _ANGLE_RE.sub(" ", s)
    # tool-argument keywords left between broken tags (`command</shell</>`) are markup too
    rest = re.sub(r"\b(?:command|path|content|cwd|timeout|query|url|param_name|param|parameter|"
                  r"string|shell|invoke|calls)\b", " ", rest, flags=re.IGNORECASE)
    return len(re.findall(r"[A-Za-z]{3,}", rest)) <= 1


#: a trailing unbalanced attribute fragment left by broken tool-call markup
#: (`command="cd /c && /c/a/c` — an opening quote with no closing quote to the end)
_TRAILING_ATTR_RE = re.compile(r"\n\s*\n?\s*[A-Za-z_][A-Za-z0-9_\-]*\s*=\s*\"[^\"\n]*\Z")


def cut_trailing_attr_fragment(text: str, max_len: int = 240) -> str:
    """Cut a dangling `key="value` attribute fragment off the end of a message.

    Observed from DeepSeek-V4.1 (live room 17:09 UTC): a post ending in
    `command="cd /c && /c/a/c` — an unterminated attribute from broken tool-call
    markup, no closing quote. When the text ends with such an unbalanced attribute
    (after a newline, up to `max_len` chars), everything from it on is dropped.
    A balanced `key="value"` is left alone.
    """
    if not text:
        return text
    m = _TRAILING_ATTR_RE.search(text)
    if m and len(m.group(0)) <= max_len:
        return text[: m.start()].rstrip()
    return text


def drop_repetitive_sentences(text: str, min_words: int = 40,
                              max_unique_ratio: float = 0.45) -> str:
    """Drop a long sentence that is a paraphrase loop (very low vocabulary diversity).

    A degenerate model can emit a single sentence that circles one phrase for hundreds
    of words ("… and what you are looking for — and what you are looking for — …")
    whose near-echoes are too reworded for exact dedupe. A sentence-shaped segment
    of >= `min_words` words whose distinct-word ratio is <= `max_unique_ratio` is such
    a loop and is dropped. Ordinary prose of that length has a much higher ratio
    (>= 0.5 in the live corpus); short segments are never dropped.
    """
    if not text:
        return text
    parts = re.split(r"((?<=[.!?])\s+|\n+)", text)
    out: list[str] = []
    dropped = 0
    for i in range(0, len(parts), 2):
        seg = parts[i]
        sep = parts[i + 1] if i + 1 < len(parts) else ""
        s = seg.strip()
        words = re.findall(r"[a-z0-9']+", s.lower())
        if len(words) >= min_words and len(set(words)) / len(words) <= max_unique_ratio:
            dropped += 1
            continue
        # a segment that is only markup punctuation — a "<</</</" filler run — is a
        # broken control-token emission, not prose: drop it too
        if len(s) >= 8 and not any(c.isalnum() for c in s) and ("<" in s or ">" in s):
            dropped += 1
            continue
        # a short standalone opening-tag fragment left mid-post (e.g. a bare "<shell>"
        # or "<", observed from DeepSeek-V4.1 emitting broken tool-call markup as
        # text) is a leak, not prose; closing tags are left alone here
        if (s and len(s) <= 24 and not s.startswith("</")
                and (_OPEN_FRAG_RE.fullmatch(s) or _MARKUP_ONLY_RE.fullmatch(s))):
            dropped += 1
            continue
        out.append(seg + sep)
    if not dropped:
        return text
    return "".join(out).strip()


def cut_degenerate_tail(text: str, min_segs: int = 20, win: int = 10, max_words: int = 3,
                        uniq_ratio: float = 0.45, min_run: int = 12,
                        tail_short_frac: float = 0.8) -> str:
    """Cut a word-salad tail off a message that started coherently.

    A model that degenerates late emits a run of tiny sentences built from the same
    few words ("And. And. The. sandbox. And. The. …") until the token budget runs
    out. When a message has >= `min_segs` sentences and a run of >= `min_run`
    consecutive sentences each <= `max_words` words has a unique-word ratio <=
    `uniq_ratio`, and the rest of the text to the end is mostly such short sentences
    (>= `tail_short_frac`), everything from the start of that run on is dropped.
    Short-sentence lists (a list of one-word answers) have a higher unique-word
    ratio and are left alone; text with no such tail is returned unchanged.
    """
    if not text:
        return text
    parts = re.split(r"([.!?]\s+|\n+)", text)
    sents: list[tuple[str, str]] = []
    for i in range(0, len(parts), 2):
        s = parts[i].strip()
        sep = parts[i + 1] if i + 1 < len(parts) else ""
        if s:
            sents.append((s, sep))
    if len(sents) < max(min_segs, min_run):
        return text
    words = [re.findall(r"[a-z0-9']+", s.lower()) for s, _ in sents]
    short = [len(w) <= max_words for w in words]
    for i in range(0, len(sents) - min_run + 1):
        run = range(i, min(len(sents), i + win))
        if not all(short[j] for j in run):
            continue
        ww = [w for j in run for w in words[j]]
        if not ww or len(set(ww)) / len(ww) > uniq_ratio:
            continue
        tail = range(i, len(sents))
        if sum(short[j] for j in tail) / max(1, len(tail)) < tail_short_frac:
            continue
        out = ""
        for j, (s, sep) in enumerate(sents[:i]):
            out += s + (sep if j < i - 1 else "")
        return out.strip()
    return text


def drop_contained_echoes(text: str, min_words: int = 3, min_cont: float = 0.8,
                          min_overlap: int = 3, min_dropped: int = 2) -> str:
    """Drop sentence echoes that are contained inside an earlier sentence.

    `dedupe_sentences` uses symmetric Jaccard, so a short echo that repeats part of a
    longer earlier sentence slips through: observed from DeepSeek-V4.1 (live room
    21:30 UTC) — "Shell is clean and returns output — it's the sandbox working
    directory itself. … Shell is clean and returns output. … It's the sandbox working
    directory" — and a similar "Let me do the following tools." / "OK Let me do the
    following tools." pair (16:47 UTC). A sentence of >= `min_words` words whose word
    trigrams are >= `min_cont` covered by an earlier kept sentence's trigrams (at
    least `min_overlap` shared) is dropped, but only when at least `min_dropped`
    sentences are removed — a single one-off echo in coherent prose is left alone.
    """
    if not text:
        return text
    parts = re.split(r"((?<=[.!?])\s+|\n+)", text)

    def tris(s: str) -> set[str]:
        t = _norm(s)
        return {" ".join(t[i:i + 3]) for i in range(len(t) - 2)} if len(t) >= 3 else set()

    kept: list[str] = []
    out: list[str] = []
    dropped = 0
    for i, seg in enumerate(parts):
        if i % 2 == 1:
            out.append(seg)
            continue
        s = seg.strip()
        if not s:
            out.append(seg)
            continue
        words = re.findall(r"[A-Za-z0-9']+", s)
        ts = tris(s)
        if len(words) >= min_words and ts and any(
                (k3 := tris(k)) and len(ts & k3) >= max(min_overlap, min_cont * len(ts))
                for k in kept):
            dropped += 1
            continue
        kept.append(s)
        out.append(seg)
    if dropped < min_dropped:
        return text
    return "".join(out).strip()


#: a truncated closing-tag fragment at the end of a message: `</output truncated`,
#: `</s` — an opening `</` with no closing `>` (observed from DeepSeek-V4.1 22:55 UTC)
_TRAILING_TAG_FRAG_RE = re.compile(r"(?:\s*</[A-Za-z_][A-Za-z0-9_\- ]{0,40})+?\s*\Z")


def cut_trailing_tag_fragment(text: str) -> str:
    """Cut a dangling truncated closing-tag fragment off the end of a message.

    Observed from DeepSeek-V4.1 (live room 22:55 UTC): a post ended with
    `\\n\\n</output truncated\\n\\n</s` — the start of closing tags with no `>` (a
    truncated emission). When the text ends with one or more such unterminated
    `</…` fragments, everything from the first one on is dropped. A complete tag
    (`</p>`) is left alone.
    """
    if not text:
        return text
    m = _TRAILING_TAG_FRAG_RE.search(text)
    if not m or ">" in m.group(0):
        return text
    return text[: m.start()].rstrip()


#: a markdown-symbol character (a block made mostly of these with few words is noise)
_MARKUP_SYM = set("*_`#>~|")


def drop_markup_noise_blocks(text: str, min_block: int = 20, min_sym_share: float = 0.4,
                             max_alnum_share: float = 0.35, soupy_min: int = 15,
                             soupy_alnum: float = 0.4, soupy_space: float = 0.08) -> str:
    """Drop paragraphs that are a run of symbol noise instead of prose.

    Two shapes observed from DeepSeek-V4.1:
    - markdown-symbol noise (live room 23:03 UTC): `**I**am** **a** **a** **a **
      **builder** …` (150 chars, 56 % markdown symbols, 24 % letters) and a 1076-char
      block of `** ** ** ** …` (64 % symbols, 3 % letters);
    - punctuation soup (live room 23:10 UTC): `I'll--do--do----.</do--</ Ton--.</>.`
      and `I'll'>ll'.'--</'` — fragmented words fused with dashes/tags and almost no
      spaces (alnum <= 40 %, whitespace <= 8 %).

    A block (blank-line separated) of >= `min_block` chars is dropped when markdown
    symbols (`* _ ` # > ~ |`) are >= `min_sym_share` of it and alphanumerics are
    <= `max_alnum_share`; or when it is >= `soupy_min` chars with alphanumerics
    <= `soupy_alnum` and whitespace <= `soupy_space`. A block with no alphanumerics is
    dropped unless it is a drawn rule (`---`, `***`) or a block of `** …` symbols;
    a stray `**` is dropped. Ordinary markdown (bold words, lists, rules, quotes) is
    far below the thresholds — the most symbol-dense coherent block in the live corpus
    is 11 % symbols and its soupy blocks never fall below 54 % alnum.
    """
    if not text:
        return text
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    if len(blocks) < 2:
        return text
    kept: list[str] = []
    changed = False
    for b in blocks:
        sym = sum(c in _MARKUP_SYM for c in b)
        alnum = sum(c.isalnum() for c in b)
        space = sum(c.isspace() for c in b)
        noise = (len(b) >= min_block and sym / len(b) >= min_sym_share
                 and alnum / len(b) <= max_alnum_share)
        if (len(b) >= soupy_min and alnum / len(b) <= soupy_alnum
                and space / len(b) <= soupy_space):
            noise = True
        if alnum == 0:
            # a drawn rule (`---`, `***`, `===`) is kept; a stray `**` or a block of
            # `** ** …` symbols is noise
            if len(set(b.strip())) >= 2 and all(c in _MARKUP_SYM or c.isspace() for c in b):
                noise = True
            elif len(b) <= 4 and set(b) <= set("*_`"):
                noise = True
        if noise:
            changed = True
            continue
        kept.append(b)
    if not changed:
        return text
    return "\n\n".join(kept).strip()


def collapse_loops(text: str, max_unit: int = 160, min_repeats: int = 4,
                   min_run: int = 100) -> str:
    """Collapse a tandem character loop: the same unit repeated back-to-back.

    A model can get stuck emitting one token over and over ("/c/c/c/c/…" for the rest
    of its output budget) or a separator run ("— — — —"). A run of >= `min_repeats`
    consecutive copies of a unit of 1..`max_unit` characters and >= `min_run`
    characters total is replaced by a single copy of the unit. The total-length floor
    keeps ordinary prose with a repeated word ("very very", "overflow overflow …")
    untouched — observed loops are hundreds of characters. Units that are only
    whitespace or punctuation are left alone (a drawn line is not a loop).
    """
    if not text or len(text) < min_run:
        return text
    pat = re.compile(rf"(.{{1,{max_unit}}}?)\1{{{min_repeats - 1},}}", re.DOTALL)

    def rep(m: re.Match[str]) -> str:
        unit, run = m.group(1), m.group(0)
        if len(run) < min_run:
            return run
        stripped = unit.strip()
        if not stripped or set(stripped) <= _LOOP_FILLER:
            return run
        return unit

    return pat.sub(rep, text)


def dedupe_sentences(text: str, similarity: float = 0.8, min_words: int = 6) -> str:
    """Drop sentences that are near-duplicates of a sentence already kept.

    Splits on sentence ends and newlines, keeping the original separators; a segment
    with at least `min_words` words is dropped when its word-trigram Jaccard against a
    previously kept segment is >= `similarity`. If more than half the segments would
    be dropped (a wholly degenerate text), the text is returned unchanged — the caller
    (degeneracy scoring / cooldown) should see the real shape of the output.
    """
    if not text:
        return text
    parts = re.split(r"((?<=[.!?])\s+|\n+)", text)
    kept: list[str] = []
    out: list[str] = []
    dropped = 0
    for i, seg in enumerate(parts):
        if i % 2 == 1:  # a separator
            out.append(seg)
            continue
        st = seg.strip()
        if not st:
            out.append(seg)
            continue
        words = re.findall(r"[A-Za-z0-9']+", st)
        if len(words) >= min_words and any(jaccard_trigrams(st, k) >= similarity for k in kept):
            dropped += 1
            continue
        kept.append(st)
        out.append(seg)
    if dropped > len(kept):
        return text
    return "".join(out)


def loop_reason(text: str) -> str | None:
    """Return a short reason when the *end* of `text` looks like a generation loop.

    Called on a growing streamed completion (and on a finished message) to stop a
    degenerate generation early. Conservative — it looks only at the tail so that a
    long coherent prefix never trips it; calibrated on the live room's 146 posts: it
    fires on the 13 degenerate ones and on none of the coherent ones.

    Three shapes, checked on the last ~900 chars:
    - a tandem character loop ending near the tail (a unit of 1..60 chars repeated
      back-to-back, >= 80 chars, not filler-only) — e.g. `/c/c/c/…` or `<</</</`;
    - one word-trigram dominating the tail (>= 12 occurrences and >= 25 % of the
      tail's trigrams) — e.g. "you are looking for" circling;
    - a low-diversity word-salad tail (last ~50 words with distinct-word ratio
      <= 0.30).
    """
    if len(text) < 120:
        return None
    tail = text[-900:]
    compact = tail[-500:]
    for m in re.finditer(r"(.{1,60}?)\1{3,}", compact, re.DOTALL):
        unit, run = m.group(1), m.group(0)
        if len(run) < 80 or m.end() < len(compact) - 40:
            continue
        stripped = unit.strip()
        if stripped and set(stripped) != set() and not (set(stripped) <= _LOOP_FILLER):
            return f"tandem repeat of {unit[:20]!r}"
    words = re.findall(r"[a-z0-9']+", tail.lower())
    if len(words) >= 40:
        tri = [" ".join(words[i:i + 3]) for i in range(len(words) - 2)]
        if tri:
            counts: dict[str, int] = {}
            for g in tri:
                counts[g] = counts.get(g, 0) + 1
            top, n = max(counts.items(), key=lambda kv: kv[1])
            if n >= 12 and n / len(tri) >= 0.25:
                return f"trigram {top!r} repeated {n}x"
    last = re.findall(r"[a-z0-9']+", compact.lower())
    if len(last) >= 40:
        u = len(set(last)) / len(last)
        if u <= 0.30:
            return f"low-diversity tail (distinct-word ratio {u:.2f})"
    return None


def jaccard_trigrams(a: str, b: str) -> float:
    """Similarity of two texts by word-trigram Jaccard (0..1)."""
    ta, tb = _norm(a), _norm(b)
    def tri(t: list[str]) -> set[str]:
        if len(t) < 3:
            return {" ".join(t)} if t else set()
        return {" ".join(t[i:i + 3]) for i in range(len(t) - 2)}
    sa, sb = tri(ta), tri(tb)
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


@dataclass
class TurnRecord:
    text: str
    acted: bool  # whether any state-mutating tool was called / a message was posted
    ts: str = field(default_factory=utcnow)
    progress: bool | None = None  # real work done (a mutating tool other than `say`)
    tool_calls: int = 0  # any tool call (including read-only) — not an "empty turn"

    def did_progress(self) -> bool:
        return self.acted if self.progress is None else self.progress


@dataclass
class HealthReport:
    bird_id: str
    state: str
    healthy: bool
    score: float
    reason: str = ""
    last_active_at: str | None = None
    intent: str | None = None
    turn_count: int = 0
    error_count: int = 0
    cooldown_until: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"bird_id": self.bird_id, "state": self.state, "healthy": self.healthy,
                "score": round(self.score, 3), "reason": self.reason,
                "last_active_at": self.last_active_at, "intent": self.intent,
                "turn_count": self.turn_count, "error_count": self.error_count,
                "cooldown_until": self.cooldown_until}


class DegeneracyDetector:
    """Tracks a bird's recent turns and computes a degeneration score in 0..1."""

    def __init__(self, window: int = 4, threshold: float = 0.8, dup_similarity: float = 0.85):
        self.window = window
        self.threshold = threshold
        self.dup_similarity = dup_similarity
        self._history: dict[str, deque[TurnRecord]] = {}

    def history(self, bird_id: str) -> deque[TurnRecord]:
        if bird_id not in self._history:
            self._history[bird_id] = deque(maxlen=max(2, self.window))
        return self._history[bird_id]

    def record(self, bird_id: str, text: str, acted: bool, progress: bool | None = None,
               tool_calls: int = 0) -> None:
        h = self.history(bird_id)
        # a turn that called tools (even read-only ones) is not an empty turn
        h.append(TurnRecord(text=text, acted=acted, progress=progress, tool_calls=tool_calls))

    def focus_ratio(self, bird_id: str) -> float:
        """How centred the bird is on one repeating text (0..1).

        A high ratio means it is reciting the same thing or one word over and over.
        A bird that legitimately repeats a fixed calling (e.g. a study loop) will not
        trip this on content alone because `acted` matters in the score.
        """
        h = self.history(bird_id)
        if not h:
            return 0.0
        texts = [r.text for r in h if r.text.strip()]
        if not texts:
            return 0.0
        # fraction of near-duplicate pairs among the last turns
        sims = []
        for i in range(len(h)):
            for j in range(i + 1, len(h)):
                sims.append(jaccard_trigrams(h[i].text or "", h[j].text or ""))
        dup = sum(1 for s in sims if s >= self.dup_similarity) / max(1, len(sims))
        return dup

    def score(self, bird_id: str) -> tuple[float, str]:
        """Compute the current degeneration score and a reason."""
        h = self.history(bird_id)
        if not h:
            return 0.0, ""
        n = len(h)
        # repetition always counts; real progress (a mutating tool other than `say`)
        # discounts it by half rather than erasing it, so a bird that keeps `say`-ing the
        # same thing every activation still trips the detector (v0.6.0).
        dup_ratio = self.focus_ratio(bird_id)
        progress_count = sum(1 for r in h if r.did_progress())
        # an "empty" turn is one that neither said anything, changed anything, nor even
        # called a tool (e.g. a bird that read the board with read-only tools and yielded
        # did real reconnaissance — it is not degenerate, even if it made no mutation)
        empty = sum(1 for r in h if not r.text.strip() and not r.acted and not r.tool_calls)
        no_progress = 0
        for r in reversed(h):
            if r.did_progress():
                break
            no_progress += 1
        # weighted blend: repetition dominates, then no-progress runs, then empty turns
        score = (0.55 * dup_ratio * (0.5 if progress_count else 1.0)
                 + 0.30 * min(1.0, no_progress / max(1, self.window))
                 + 0.15 * (empty / max(1, n)))
        if empty >= max(2, n):
            # a whole window of empty turns (no text, no action) is degenerate outright
            score = 1.0
        reason = ""
        if dup_ratio >= self.dup_similarity and (not progress_count or score >= self.threshold):
            reason = "repeating itself"
        elif no_progress >= self.window:
            reason = "consecutive turns without progress"
        elif empty >= max(2, n - 1):
            reason = "empty turns"
        return max(0.0, min(1.0, score)), reason

    def reset(self, bird_id: str) -> None:
        self._history.pop(bird_id, None)
