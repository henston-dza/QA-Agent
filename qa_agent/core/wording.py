"""Numbers in sentences that people read."""


def counted(number: int, noun: str, verb: tuple[str, str] | None = None) -> str:
    """``1 page``, ``3 pages``; with ``verb=("is", "are")`` also ``1 page is``, ``3 pages are``."""
    one = number == 1
    return f"{number} {noun}{'' if one else 's'}" + (f" {verb[0 if one else 1]}" if verb else "")
