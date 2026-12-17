"""CJK-width GFM table renderer, UTF-16 fence-safe splitter, URL sanitizer, and voice byte validator."""
from __future__ import annotations

import ipaddress
import re
import unicodedata
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from core import Problem, require
from utf16 import utf16_len, utf16_prefix

_FENCE_RE = re.compile(r"^(```+|~~~+)([A-Za-z0-9_+-]*)\s*$")
_ALIGN_CELL_RE = re.compile(r"^:?-{2,}:?$")
_MD_STRIP_RE = re.compile(r"(`+|[*_~]{1,3})")


def east_asian_display_width(text: str) -> int:
    """Compute monospace terminal display columns, counting East Asian Wide/Fullwidth glyphs as 2."""
    plain = _MD_STRIP_RE.sub("", text)
    width = 0
    for ch in plain:
        if ch in ("\n", "\r"):
            continue
        cat = unicodedata.category(ch)
        if cat in ("Mn", "Me", "Cf"):
            continue
        ea = unicodedata.east_asian_width(ch)
        width += 2 if ea in ("W", "F") else 1
    return width


def _pad_cell(text: str, target_width: int, align: str) -> str:
    w = east_asian_display_width(text)
    pad = max(0, target_width - w)
    if align == "right":
        return (" " * pad) + text
    if align == "center":
        left = pad // 2
        return (" " * left) + text + (" " * (pad - left))
    return text + (" " * pad)


def _split_row(line: str) -> Optional[list[str]]:
    s = line.strip()
    if "|" not in s:
        return None
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    cells = [c.strip() for c in s.split("|")]
    return cells if len(cells) >= 2 else None


def _alignments(sep_cells: list[str]) -> Optional[list[str]]:
    out = []
    for c in sep_cells:
        if not _ALIGN_CELL_RE.fullmatch(c):
            return None
        if c.startswith(":") and c.endswith(":"):
            out.append("center")
        elif c.endswith(":"):
            out.append("right")
        else:
            out.append("left")
    return out


def _format_table_block(headers: list[str], aligns: list[str], rows: list[list[str]], max_width: int) -> list[str]:
    ncols = len(headers)
    norm_rows = []
    for r in rows:
        padded = r[:ncols] + [""] * max(0, ncols - len(r))
        norm_rows.append(padded)
    col_widths = [
        max([east_asian_display_width(headers[i])] + [east_asian_display_width(r[i]) for r in norm_rows])
        for i in range(ncols)
    ]
    total_width = sum(col_widths) + (3 * ncols) + 1
    if total_width > max_width:
        cards = []
        for idx, r in enumerate(norm_rows, 1):
            cards.append(f"• {r[0] or f'#{idx}'}")
            for i in range(1, ncols):
                if r[i]:
                    cards.append(f"  - {headers[i]}: {r[i]}")
        return cards
    top = "+-" + "-+-".join("-" * w for w in col_widths) + "-+"
    head_line = "| " + " | ".join(_pad_cell(headers[i], col_widths[i], aligns[i]) for i in range(ncols)) + " |"
    lines = ["```text", top, head_line, top]
    for r in norm_rows:
        lines.append("| " + " | ".join(_pad_cell(r[i], col_widths[i], aligns[i]) for i in range(ncols)) + " |")
    lines.extend([top, "```"])
    return lines


def render_gfm_tables(text: str, max_width: int = 76) -> str:
    """Convert GFM Markdown tables outside code fences into CJK-aligned text tables or narrow cards."""
    lines = text.splitlines()
    if "|" not in text:
        return "\n".join(lines)
    out: list[str] = []
    in_fence: Optional[str] = None
    i = 0
    while i < len(lines):
        line = lines[i]
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            if in_fence is None:
                in_fence = marker
            elif marker == in_fence:
                in_fence = None
            out.append(line)
            i += 1
            continue
        if in_fence is None and i + 1 < len(lines):
            head_cells = _split_row(lines[i])
            sep_cells = _split_row(lines[i + 1]) if head_cells else None
            aligns = _alignments(sep_cells) if (head_cells and sep_cells and len(sep_cells) == len(head_cells)) else None
            if head_cells and aligns:
                rows: list[list[str]] = []
                j = i + 2
                while j < len(lines):
                    rc = _split_row(lines[j])
                    if not rc:
                        break
                    rows.append(rc)
                    j += 1
                out.extend(_format_table_block(head_cells, aligns, rows, max_width))
                i = j
                continue
        out.append(line)
        i += 1
    return "\n".join(out)


def split_fence_safe(text: str, limit: int, *, utf16: bool = True, max_chunks: int = 40) -> list[str]:
    """Split text into chunks fitting `limit` (UTF-16 units or chars) while balancing open Markdown fences."""
    measure = utf16_len if utf16 else len
    stripped = text.strip()
    if not stripped:
        return []
    if len(stripped) <= limit and measure(stripped) <= limit:
        return [stripped]

    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    fence_marker: Optional[str] = None
    fence_lang = ""

    def flush() -> None:
        nonlocal cur, cur_len
        body = "".join(cur).rstrip("\n")
        if not body:
            cur = []
            cur_len = 0
            return
        if fence_marker is not None:
            body += f"\n{fence_marker}"
        chunks.append(body)
        if fence_marker is not None:
            reopen = f"{fence_marker}{fence_lang}\n"
            cur = [reopen]
            cur_len = measure(reopen)
        else:
            cur = []
            cur_len = 0

    for line in stripped.splitlines(keepends=True):
        fm = _FENCE_RE.match(line.rstrip("\r\n"))
        # Fence markers are ASCII. Reserve their closing newline once per line.
        room = limit - (len(fence_marker) + 1 if fence_marker else 0)
        if len(line) <= room and (width := measure(line)) <= room:
            if cur_len + width > room and cur:
                flush()
            cur.append(line)
            cur_len += width
        else:
            start = 0
            while start < len(line):
                first = 2 if utf16 and ord(line[start]) > 0xFFFF else 1
                if cur and cur_len + first > room:
                    flush()
                # As in the character loop, consume at least one code point after a flush.
                available = max(first, room - cur_len)
                piece = line[start:start + available]
                count = used = len(piece)
                if utf16 and not piece.isascii():
                    count, used = utf16_prefix(piece, available)
                cur.append(piece[:count])
                start += count
                cur_len += used
        if fm:
            marker = fm.group(1)
            lang = fm.group(2)
            if fence_marker is None:
                fence_marker = marker
                fence_lang = lang
            elif marker[0] == fence_marker[0] and len(marker) >= len(fence_marker):
                fence_marker = None
                fence_lang = ""

    if cur:
        tail = "".join(cur).rstrip("\n")
        # Avoid trailing bare reopen fence if nothing followed it.
        if fence_marker is not None and tail == f"{fence_marker}{fence_lang}":
            tail = ""
        if tail:
            chunks.append(tail)

    if not chunks or len(chunks) > max_chunks:
        if utf16:
            raise Problem(400, "invalid_discord_output")
        raise Problem(400, "invalid_slack_output")
    return chunks


def split_for_discord(text: str, max_units: int = 1800) -> list[str]:
    """Split text for Discord <=2000 UTF-16 code units, preserving Markdown tables and fenced blocks."""
    rendered = render_gfm_tables(text)
    return split_fence_safe(rendered, max_units, utf16=True, max_chunks=40)


def split_for_slack(text: str, max_chars: int = 3400) -> list[str]:
    """Split text cleanly for Slack messages, preserving tables and fenced code blocks."""
    rendered = render_gfm_tables(text)
    return split_fence_safe(rendered, max_chars, utf16=False, max_chunks=40)


def sanitize_evidence_url(url: str, *, allow_loopback_http: bool = True) -> Optional[str]:
    """Validate and clean an evidence/preview/VM URL for clickable cards and HTTP probes."""
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if raw.startswith("<") and raw.endswith(">"):
        raw = raw[1:-1].split("|", 1)[0].strip()
    if not raw or len(raw) > 1024 or any(ord(c) < 32 or c.isspace() for c in raw):
        return None
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if scheme not in ("http", "https") or not host:
        return None
    if parts.username or parts.password:
        return None
    if scheme == "http":
        if not allow_loopback_http:
            return None
        try:
            is_local = host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_local = host.lower() == "localhost"
        if not is_local:
            return None
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, parts.fragment))


def validate_voice_bytes(data: bytes, max_bytes: int = 10_485_760) -> str:
    """Validate audio size and magic headers, returning normalized container format or raising Problem."""
    require(isinstance(data, (bytes, bytearray)) and len(data) <= max_bytes, "voice_too_large")
    raw = bytes(data)
    if len(raw) < 4:
        raise Problem(400, "voice_unsupported_format")
    if raw.startswith(b"OggS"):
        return "ogg"
    if raw.startswith(b"fLaC"):
        return "flac"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return "wav"
    if raw.startswith(b"ID3") or (raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0):
        return "mp3"
    if len(raw) >= 12 and raw[4:8] == b"ftyp":
        return "m4a"
    if raw.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    raise Problem(400, "voice_unsupported_format")
