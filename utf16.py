"""Code-unit measurements for Discord text. Offsets into Python strings count characters."""
from bothub_native import native


def utf16_len(text: str) -> int:
    return len(text) if text.isascii() else len(text.encode("utf-16-le", "surrogatepass")) // 2


def _python_prefix(text: str, units: int) -> tuple[int, int]:
    used = 0
    for index, char in enumerate(text):
        width = 2 if ord(char) > 0xFFFF else 1
        if used + width > units:
            return index, used
        used += width
    return len(text), used


def utf16_prefix(text: str, units: int) -> tuple[int, int]:
    """Return the character and unit counts of the prefix fitting the remaining room."""
    if native is None:
        return _python_prefix(text, units)
    try:
        return native.utf16_prefix(text, units)
    except UnicodeEncodeError:
        # PyO3 needs UTF-8, but Python counts each lone surrogate as one unit.
        return _python_prefix(text, units)
