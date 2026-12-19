"""What a draft's Rust source may say before the server compiles it.

The compiler reads more than the source it is given: `include_str!`, a
`#[path]` module or a debugger visualizer pulls another file into the build,
and the build's output reaches the chat. A draft is one `lib.rs` that only
computes, so the check allows what such a file needs and refuses anything
that names another file, defines macros or sets crate-wide attributes. It
reads the code with comments and string contents taken out, so prose may say
anything.
"""

import re
from dataclasses import dataclass

MAX_SOURCE = 200_000

# Attributes a component uses. Anything else is refused, so a new attribute
# that reads files cannot slip in.
ATTRIBUTES = {
    "allow",
    "cfg",
    "cold",
    "derive",
    "deny",
    "expect",
    "forbid",
    "inline",
    "must_use",
    "non_exhaustive",
    "repr",
    "serde",
    "test",
    "track_caller",
    "warn",
}
# Names that read files or emit raw code at compile time, wherever they appear.
WORDS = {
    "asm",
    "compile_error",
    "global_asm",
    "include",
    "include_bytes",
    "include_str",
    "macro_rules",
    "naked_asm",
    "proc_macro",
    "wit_bindgen",
}


@dataclass(frozen=True)
class Problem:
    line: int
    message: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.message}"


def _blank(text: str) -> str:
    """Spaces for every character but newlines, so lines keep their numbers."""
    return re.sub(r"[^\n]", " ", text)


# Raw strings, byte and C strings: r"", r#""#, br"", cr#""#, b"", c"".
RAW_STRING = re.compile(r'[bc]?r(#*)"')
PREFIXED_STRING = re.compile(r'[bc]"')
CHAR = re.compile(r"'(\\.[^']*|[^\\'])'")


def _comment(source: str, i: int) -> int | None:
    """Where the comment at i ends, if one starts there; block comments nest."""
    if source.startswith("//", i):
        end = source.find("\n", i)
        return len(source) if end == -1 else end
    if not source.startswith("/*", i):
        return None
    depth, j = 1, i + 2
    while j < len(source) and depth:
        if source.startswith("/*", j):
            depth, j = depth + 1, j + 2
        elif source.startswith("*/", j):
            depth, j = depth - 1, j + 2
        else:
            j += 1
    return j


def _literal(source: str, i: int) -> int | None:
    """Where the string or character literal at i ends, if one starts there."""
    follows_name = i > 0 and (source[i - 1].isalnum() or source[i - 1] == "_")
    if not follows_name and (raw := RAW_STRING.match(source, i)):
        close = '"' + raw.group(1)
        end = source.find(close, raw.end())
        return len(source) if end == -1 else end + len(close)
    if source[i] == '"' or (not follows_name and PREFIXED_STRING.match(source, i)):
        j = source.index('"', i) + 1
        while j < len(source) and source[j] != '"':
            j += 2 if source[j] == "\\" else 1
        return min(j + 1, len(source))
    if source[i] == "'" and (char := CHAR.match(source, i)):
        return char.end()
    return None


def code_only(source: str) -> str:
    """The source with comments and the insides of literals blanked out.

    A literal becomes a pair of quotes around spaces, so what is left is the
    code's names and punctuation, on the same lines as before.
    """
    out: list[str] = []
    i = 0
    while i < len(source):
        if (end := _comment(source, i)) is not None:
            out.append(_blank(source[i:end]))
        elif (end := _literal(source, i)) is not None:
            quote = "'" if source[i] == "'" else '"'
            out.append(quote + _blank(source[i + 1 : end - 1]) + quote)
        else:
            out.append(source[i])
            end = i + 1
        i = end
    return "".join(out)


def _line(code: str, offset: int) -> int:
    return code.count("\n", 0, offset) + 1


def _refused(name: str | None) -> str | None:
    if name not in ATTRIBUTES:
        return (
            f"the attribute #[{name or '…'}] is not allowed; use one of "
            + ", ".join(sorted(ATTRIBUTES))
        )
    return None


def _word(name: str | None) -> str | None:
    if name in WORDS:
        return f"{name} is not allowed: a component only computes from its inputs"
    return None


# A pattern over the code, and what to say about a match, if anything.
RULES = (
    (
        re.compile(r"#\s*!\s*\["),
        lambda _: "crate attributes (#![...]) are not allowed in a component",
    ),
    (re.compile(r"#\s*\[\s*([A-Za-z_][A-Za-z0-9_]*)?"), _refused),
    (re.compile(r"\b(?:r#)?([A-Za-z_][A-Za-z0-9_]*)\b"), _word),
    (
        re.compile(r"\bmod\s+(?:r#)?[A-Za-z_][A-Za-z0-9_]*\s*;"),
        lambda _: (
            "a module must be written inline (mod name { ... }); "
            "a component is one file"
        ),
    ),
    (re.compile(r"\bextern\s+crate\b"), lambda _: "extern crate is not allowed"),
)


def problems(source: str) -> list[Problem]:
    """Why the server will not compile this source; empty when it will."""
    if len(source) > MAX_SOURCE:
        return [Problem(1, f"the source is longer than {MAX_SOURCE} characters")]
    if "\0" in source:
        return [Problem(1, "the source contains a NUL character")]
    code = code_only(source)
    found = [
        Problem(_line(code, match.start()), said)
        for pattern, say in RULES
        for match in pattern.finditer(code)
        if (said := say(match.group(1) if pattern.groups else None))
    ]
    if not re.search(r"\bcomponent\s*!\s*\(", code):
        found.append(
            Problem(
                1,
                "the source does not export a component: "
                "end it with component!(YourType);",
            )
        )
    return sorted(found, key=lambda problem: problem.line)
