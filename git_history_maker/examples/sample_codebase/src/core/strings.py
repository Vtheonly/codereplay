"""String utility helpers."""


def slugify(value: str, separator: str = "-") -> str:
    """Convert ``value`` to a URL-safe slug."""
    if not value:
        return ""
    cleaned = "".join(c if c.isalnum() or c in (" ", "-") else "" for c in value)
    return separator.join(cleaned.lower().split())


def title_case(value: str) -> str:
    """Return ``value`` in title case."""
    return " ".join(word.capitalize() for word in value.split())
