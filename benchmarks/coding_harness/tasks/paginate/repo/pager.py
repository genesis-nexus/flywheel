"""Small pagination helpers."""


def paginate(items, page, per_page):
    """Return the items on one page."""
    start = page * per_page
    return items[start:start + per_page]


def page_count(total, per_page):
    """Return how many pages `total` items need."""
    return total // per_page
