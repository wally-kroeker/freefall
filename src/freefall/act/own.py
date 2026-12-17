"""What the agent itself just did, so a Linux input monitor does not take it
for the user.

Events there carry no usable sender: Hyprland's carry none, and on X11 a
remote desktop injects the user's keys through XTest, exactly as the agent
does. So the agent notes each event before it posts it, and the monitor
matches what it sees against those notes. One note explains one event; what is
left over is the user.
"""

from __future__ import annotations

import threading
import time
from collections import deque


class Own:
    PRESS_S = 0.5
    MOVE_S = 1.0
    NEAR_PX = 3.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._presses: deque[tuple[float, object]] = deque(maxlen=4096)
        self._moves: deque[tuple[float, float, float]] = deque(maxlen=128)

    def press(self, what: object) -> None:
        with self._lock:
            self._presses.append((time.monotonic(), what))

    def move(self, x: float, y: float) -> None:
        with self._lock:
            self._moves.append((time.monotonic(), x, y))

    def took_press(self, what: object, now: float) -> bool:
        with self._lock:
            while self._presses and now - self._presses[0][0] > self.PRESS_S:
                self._presses.popleft()
            for i, (_, noted) in enumerate(self._presses):
                if noted == what:
                    del self._presses[i]
                    return True
        return False

    def moved_to(self, x: float, y: float, now: float) -> bool:
        with self._lock:
            return any(
                now - t <= self.MOVE_S and abs(x - mx) <= self.NEAR_PX and abs(y - my) <= self.NEAR_PX
                for t, mx, my in self._moves
            )


OWN = Own()
