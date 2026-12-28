"""Choose a free interval on a horizontal taskbar, in physical screen pixels."""


def _gaps(left, right, occupied):
    """Subtract overlapping, possibly off-screen, half-open button intervals."""
    cursor = left
    for start, end in sorted(occupied):
        if start >= right:
            break
        if end <= start or end <= cursor:
            continue
        if start > cursor:
            yield cursor, start
        cursor = end
    if cursor < right:
        yield cursor, right


def _choose(gaps, target, preferred, minimum):
    # Stay near the requested right edge even if another, distant gap is
    # wider. Only sacrifice readability if no gap can fit the percentages.
    best = score = None
    for start, end in gaps:
        width = min(preferred, end - start)
        edge = min(end, max(start + width, target))
        rank = (min(width, minimum), -abs(edge - target), edge)
        if score is None or rank > score:
            best, score = (edge - width, width), rank
    return best


class TaskbarLayout:
    """Main-thread placement with immediate avoidance and confirmed recovery."""

    def __init__(self):
        self._host = None
        self._occupied = None
        self._sample = None
        self._preferences = None
        self._position = None
        self._pending = None

    def place(self, left, tray_left, occupied, preferred_width, min_width, offset,
              *, host=None, sample=None):
        """Return (x, width), or None if not even one pixel is free.

        An unavailable measurement (None) reuses the last observation on the
        same host. An empty iterable means a successful scan found no buttons.
        Pass a sample ID to distinguish new measurements from timer redraws.
        """
        host_key = (host, left)
        if self._host != host_key:
            self._host = host_key
            self._occupied = self._sample = self._preferences = self._position = self._pending = None

        fresh = occupied is not None and (sample is None or sample != self._sample)
        if fresh:
            self._occupied = tuple(occupied)
            self._sample = sample

        offset = max(0, offset)
        preferred_width = max(1, preferred_width)
        preferences = (preferred_width, min_width, offset)
        gaps = tuple(_gaps(left, tray_left, self._occupied or ()))
        candidate = _choose(gaps, tray_left - offset, preferred_width, min_width)
        current = self._position
        if candidate != current and self._occupied is not None and preferences == self._preferences:
            # A parked meter is also safe. Don't flash it for a single transient gap.
            safe = current is None or any(start <= current[0] and current[0]+current[1] <= end
                                          for start, end in gaps)
            if safe:
                if not fresh:
                    return current
                if self._pending != candidate:
                    self._pending = candidate
                    return current

        self._preferences = preferences
        self._position = candidate
        self._pending = None
        return candidate
