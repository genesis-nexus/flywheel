import sys
sys.path.insert(0, ".")
from pager import paginate, page_count

items = list(range(1, 11))
assert paginate(items, 1, 4) == [1, 2, 3, 4], "first page"
assert paginate(items, 3, 4) == [9, 10], "last partial page"
assert paginate(items, 4, 4) == [], "past the end"
assert paginate([], 1, 4) == [], "empty input"
assert isinstance(paginate(tuple(items), 1, 3), list), "returns a list"
assert page_count(10, 4) == 3
assert page_count(8, 4) == 2
assert page_count(0, 4) == 0
assert page_count(1, 4) == 1
for bad in ((items, 0, 4), (items, -1, 4), (items, 1, 0), (items, 1, -3)):
    try:
        paginate(*bad)
    except ValueError:
        pass
    else:
        raise AssertionError("paginate should reject %r" % (bad[1:],))
for bad in ((10, 0), (10, -2)):
    try:
        page_count(*bad)
    except ValueError:
        pass
    else:
        raise AssertionError("page_count should reject %r" % (bad,))
print("paginate: ok")
