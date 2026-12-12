"""Rolling sample windows per PID."""

from __future__ import annotations

from collections import deque

from pitwall.model import Sample


class PidWindow:
    """Fixed-capacity rolling window of the most recent Samples for one PID."""

    def __init__(self, pid: int, maxlen: int = 60) -> None:
        if maxlen < 1:
            raise ValueError("maxlen must be >= 1")
        self.pid = pid
        self.maxlen = maxlen
        self._buf: deque[Sample] = deque(maxlen=maxlen)

    def append(self, sample: Sample) -> None:
        """Append a sample to this PID's rolling window."""
        self._buf.append(sample)

    def last(self, n: int = 1) -> list[Sample]:
        """Return up to the last n samples in chronological order."""
        if n <= 0:
            return []
        if n >= len(self._buf):
            return list(self._buf)
        return list(self._buf)[-n:]

    @property
    def samples(self) -> list[Sample]:
        """All buffered samples in chronological order."""
        return list(self._buf)

    def __len__(self) -> int:
        return len(self._buf)

    def __iter__(self):
        return iter(self._buf)


class WindowStore:
    """Maintains an isolated PidWindow for each observed PID."""

    def __init__(self, maxlen: int = 60) -> None:
        self.maxlen = maxlen
        self._windows: dict[int, PidWindow] = {}

    def push(self, sample: Sample) -> PidWindow:
        """Add sample to its PID window (creating it if needed) and return the window."""
        win = self._windows.get(sample.pid)
        if win is None:
            win = PidWindow(sample.pid, maxlen=self.maxlen)
            self._windows[sample.pid] = win
        win.append(sample)
        return win

    def get(self, pid: int) -> PidWindow | None:
        """Return the window for pid, or None if unseen."""
        return self._windows.get(pid)

    def pids(self) -> list[int]:
        """Return all observed PIDs."""
        return list(self._windows.keys())
