from django import template

register = template.Library()


@register.filter
def hm(td):
    """timedelta -> '2h 05m' / '14m'."""
    if td is None:
        return "-"
    minutes = int(td.total_seconds() // 60)
    h, m = divmod(minutes, 60)
    if h >= 24:
        d, h = divmod(h, 24)
        return f"{d}d {h}h"
    return f"{h}h {m:02d}m" if h else f"{m}m"


@register.filter
def pct(value):
    return f"{value * 100:.0f}%"
