from datetime import timedelta


def business_days(start, end):
    """Count weekdays over the half-open interval [start, end)."""
    days = 0
    while start < end:
        if start.weekday() <= 5:
            days += 1
        start += timedelta(days=1)
    return days
