"""Leave public content hashes alone: commit ids, checksums and package integrity values.

The tagger cannot tell a commit hash from a hex token by its characters, so this looks at where the value sits.
A value is skipped only when the text around it has the fixed format of a tool that prints hashes (a `git ls-tree`
row, a go.sum line, an SRI value), or when it stands alone and the command that printed it only prints hashes.
A hex value in any other place, such as `sync_handle=<64 hex>`, is still redacted.
"""
from __future__ import annotations

import re
import shlex

# Git ids are 40 hex characters, or 64 in repositories that use SHA-256. Group "h" is the hash. Each pattern needs the fixed format around it, never just a length.
FORMATS = [re.compile(p, re.M) for p in (
    r"^\d{6} (?:blob|tree|commit) (?P<h>[0-9a-f]{40}|[0-9a-f]{64})\t",                                   # git ls-tree
    r"^\d{6} (?P<h>[0-9a-f]{40}|[0-9a-f]{64}) [0-3]\t",                                                  # git ls-files -s
    r"^(?P<h>[0-9a-f]{40}|[0-9a-f]{64}) (?:HEAD|refs/\S+)$",                                             # git show-ref
    r"^commit (?P<h>[0-9a-f]{40}|[0-9a-f]{64})(?=$| \()",                                                # git log, git show
    r"^index (?P<h>[0-9a-f]{7,64}\.\.[0-9a-f]{7,64})(?= \d{6}$|$)",                         # git diff
    r"^[-+ ]Subproject commit (?P<h>[0-9a-f]{40}|[0-9a-f]{64})$",
    r"https://(?:github|gitlab)\.com/[\w.-]+/[\w.-]+/(?:-/)?(?:commit|tree|blob|compare)/(?P<h>[0-9a-f]{7,40}(?:\.{2,3}[0-9a-f]{7,40})?)(?![0-9A-Za-z])",
    r"\buses: [\"']?[\w.-]+/[\w./-]+@(?P<h>[0-9a-f]{40})(?![0-9A-Za-z])",                         # GitHub Actions
    r"\bsha1-(?P<h>[A-Za-z0-9+/]{27}=)", r"\bsha256-(?P<h>[A-Za-z0-9+/]{43}=)",             # npm and browser integrity
    r"\bsha384-(?P<h>[A-Za-z0-9+/]{64})(?![A-Za-z0-9+/=])", r"\bsha512-(?P<h>[A-Za-z0-9+/]{86}==)",
    r"\bsha256:(?P<h>[0-9a-f]{64})(?![0-9A-Za-z])",                                         # image digests, uv.lock, pip
    r" v\d\S* h1:(?P<h>[A-Za-z0-9+/]{43}=)$",                                                # go.sum, also in diff headers
    r"\bv\d+\.\d+\.\d+-(?:[\w.]+\.)?\d{14}-(?P<h>[0-9a-f]{12})(?![0-9A-Za-z])",               # Go pseudo-versions
    r"^    (?:This reverts commit|changes made to) (?P<h>[0-9a-f]{40}|[0-9a-f]{64})(?=[.,]|$)",           # git revert messages
    r"^[-+ ]?  checksum: (?:\d+(?:c\d+)?/)?(?P<h>[0-9a-f]{128})$",                          # yarn berry
    r"^[-+ ]?checksum = \"(?P<h>[0-9a-f]{64})\"$",                                          # Cargo.lock
    r"^[-+ ]?  revision: (?P<h>[0-9a-f]{40})$",                                             # Gemfile.lock
    r"https://registry\.(?:yarnpkg\.com|npmjs\.org)/\S+\.tgz#(?P<h>[0-9a-f]{40})(?![0-9A-Za-z])",
    r"https://files\.pythonhosted\.org/packages/(?P<h>[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60})/",
    r"\.git/objects/[0-9a-f]{2}/(?P<h>[0-9a-f]{38}|[0-9a-f]{62})(?![0-9A-Za-z])",                # loose Git objects
    r"https://gist\.github\.com/[\w-]+/(?P<h>[0-9a-f]{32})(?![0-9A-Za-z])",                    # gist ids
    r"https://[\w.-]+\.googlesource\.com/[\w./-]+/\+/(?P<h>[0-9a-f]{40})(?![0-9A-Za-z])",     # Gitiles commits
    r"^[-+ ]?  [\w@/.-]+@\d[\w.-]*: (?P<h>[0-9a-f]{64})$",                                   # pnpm patch hashes
    r"(?P<h>\bGHSA(?:-[0-9a-z]{4}){3}\b)",                                                  # advisory ids
)]
COMMIT_LINE = re.compile(r"^(?P<h>[0-9a-f]{40}|[0-9a-f]{64}|[0-9a-f]{7,12})(?=$| )", re.M)
SUM_LINE = re.compile(r"^(?P<h>[0-9a-f]{128}|[0-9a-f]{96}|[0-9a-f]{64}|[0-9a-f]{40}|[0-9a-f]{32}) [ *]\S", re.M)

GIT_HASHES = {"rev-parse", "rev-list", "log", "merge-base", "show-ref", "ls-remote", "reflog"}
SUMS = {"shasum", "sha1sum", "sha256sum", "sha384sum", "sha512sum", "md5sum"}
HARMLESS = {"cd", "pwd", "true"}


def command_prints(command: str | None) -> set[str]:
    """{"commit"}, {"sum"}, both or neither. Any part that could print something else makes the answer neither."""
    if not command:
        return set()
    command = re.sub(r"(?<=\s)2>&1(?=\s|[;|&]|$)", "", command)  # git's own error text; adds no other source
    if re.search(r"[`$<>(){}\\]", command):
        return set()
    try:
        lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars="|&;")
        lexer.whitespace_split, lexer.commenters = True, ""
        words = list(lexer)
    except ValueError:
        return set()
    parts, kinds = [[]], set()
    for w in words:
        if set(w) <= set("|&;"):
            parts.append([])
        else:
            parts[-1].append(w)
    for part in filter(None, parts):
        prog, args = part[0], part[1:]
        if prog in HARMLESS:
            continue
        if prog in ("head", "tail") and all(re.fullmatch(r"-n|-?\d+|-n\d+", a) for a in args):
            continue
        if prog in SUMS:
            kinds.add("sum")
            continue
        while prog == "git" and args[:1] and args[0] in ("-C", "--no-pager", "-P"):
            args = args[2:] if args[0] == "-C" else args[1:]
        # --format text and refs are the user's own words; a body (%B, %b) could hold anything.
        if prog == "git" and args[:1] and args[0] in GIT_HASHES and not any(re.search(r"%[bBN]|%\+|%-", a) for a in args):
            kinds.add("commit")
            continue
        return set()
    return kinds


HEX = re.compile(r"(?<![0-9A-Za-z])(?:[0-9a-f]{32,128}|[0-9A-F]{32,128})(?![0-9A-Za-z])")
HASH_WORD = re.compile(r"commit|sha-?\d|sha\b|hash|digest|checksum|integrity|etag|revision|md5|fingerprint|uuid|guid"
                       r"|\b(?:tree|blob|parent|merge|rev)\b", re.I)


def unexplained_hex(text: str) -> list[tuple[int, int]]:
    """Long hex values on lines that never say they are a hash.

    The tagger judges an unnamed hex value by the format around it and misses many formats it has not seen, such as a
    line number or a log timestamp. This does not look at the format. Pass the result through drop_hashes.
    """
    out = []
    for m in HEX.finditer(text):
        v = m.group()
        if len(set(v)) < 6 or v.isdigit() or v.isalpha():  # separators and padding, not random values
            continue
        start, end = text.rfind("\n", 0, m.start()) + 1, text.find("\n", m.end())
        line = text[start:m.start()] + " " + text[m.end():end if end >= 0 else len(text)]
        if not HASH_WORD.search(line):
            out.append(m.span())
    return out


def hash_ranges(text: str, command: str | None = None) -> list[tuple[int, int]]:
    kinds = command_prints(command)
    patterns = FORMATS + [COMMIT_LINE] * ("commit" in kinds) + [SUM_LINE] * ("sum" in kinds)
    return sorted(m.span("h") for p in patterns for m in p.finditer(text))


def drop_hashes(text: str, spans, command: str | None = None, min_len: int = 8) -> list[tuple[int, int]]:
    """Cut hash ranges out of spans. What is left of a span stays redacted if it still holds min_len characters in a row."""
    if not spans:
        return []
    ranges, out = hash_ranges(text, command), []
    for start, end in (s[:2] for s in spans):
        pieces, pos = [], start
        for a, b in ranges:
            if b <= pos or a >= end:
                continue
            pieces.append((pos, a))
            pos = max(pos, b)
        if pos == start:
            out.append((start, end))
            continue
        pieces.append((pos, end))
        out += [(a, b) for a, b in pieces if a < b and any(len(w) >= min_len for w in text[a:b].split())]
    return out
