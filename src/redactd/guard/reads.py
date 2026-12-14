"""Give the tagger file reads in one line-number format.

OpenCode prints a file as `Read file <path>, lines 1-3` and then `1: text`. Tagger v3 never saw that format in training
and ignored hex secrets in one-line files. This rewrites the numbers as `     1→text`, the format it was trained on,
and maps what the tagger finds back to the original text. Any text that is not exactly such a read is left as it is.
"""
from __future__ import annotations

import re

HEADER = re.compile(r"Read file [^\n]+, lines (\d+)-\d+\n")


def retag(text: str, tagger) -> list[tuple[int, int]]:
    """tagger's spans for text, with OpenCode's line numbers rewritten before it looks."""
    head = HEADER.match(text)
    if not head:
        return [tuple(s[:2]) for s in tagger(text)]
    out, lines, pos, new = [head.group()], [], head.end(), head.end()
    for number, line in enumerate(text[head.end():].split("\n"), int(head.group(1))):
        old = f"{number}: "
        # Each content line as (start in the rewritten text, its end, shift back to the original text).
        prefix, skip = (f"{number:>6}→", len(old)) if line.startswith(old) else ("", 0)
        body = line[skip:]
        lines.append((new + len(prefix), new + len(prefix) + len(body), pos + skip - new - len(prefix)))
        out.append(prefix + body)
        new += len(prefix) + len(body) + 1
        pos += len(line) + 1
    spans = []
    for start, end in (s[:2] for s in tagger(out[0] + "\n".join(out[1:]))):
        if start < head.end():
            spans.append((start, min(end, head.end())))
        hit = [(max(start, a) + shift, min(end, b) + shift) for a, b, shift in lines if a < end and b > start]
        if hit:  # one span across several lines stays one span, line numbers included
            spans.append((hit[0][0], hit[-1][1]))
    return spans
