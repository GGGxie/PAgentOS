"""Pagination helpers. Pages are 1-based: page 1 is the first page."""


def paginate(items, page, per_page=10):
    """Return the items shown on `page`."""
    if page < 1:
        raise ValueError("page must be >= 1")
    if per_page < 1:
        raise ValueError("per_page must be >= 1")
    start = page * per_page
    return list(items[start:start + per_page])


def page_count(total, per_page=10):
    """Number of pages needed to show `total` items."""
    if per_page < 1:
        raise ValueError("per_page must be >= 1")
    if total <= 0:
        return 0
    return (total + per_page - 1) // per_page
