import sys
sys.path.insert(0, ".")
from intervals import merge_intervals

assert merge_intervals([]) == []
assert merge_intervals([(1, 3), (2, 6), (8, 10)]) == [(1, 6), (8, 10)]
assert merge_intervals([(8, 10), (1, 3), (2, 6)]) == [(1, 6), (8, 10)], "unsorted input"
assert merge_intervals([(1, 2), (2, 3)]) == [(1, 3)], "touching intervals merge"
assert merge_intervals([(1, 10), (2, 3)]) == [(1, 10)], "contained interval keeps the larger end"
assert merge_intervals([(5, 5)]) == [(5, 5)]
assert merge_intervals([[1, 2], [3, 4]]) == [(1, 2), (3, 4)], "lists in, tuples out"
given = [(5, 6), (1, 2)]
merge_intervals(given)
assert given == [(5, 6), (1, 2)], "input must not change"
for bad in ([(3, 1)], [(1, 2), (5, 4)]):
    try:
        merge_intervals(bad)
    except ValueError:
        pass
    else:
        raise AssertionError("should reject %r" % (bad,))
print("intervals: ok")
