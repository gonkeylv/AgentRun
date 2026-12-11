"""Simple 1-indexed paginator utility."""


def paginate(items: list[int], page: int, page_size: int) -> list[int]:
    """Return the items belonging to 1-indexed `page` of size `page_size`."""
    if page < 1 or page_size < 1:
        raise ValueError("page and page_size must be >= 1")
    start = page * page_size
    return items[start : start + page_size]
