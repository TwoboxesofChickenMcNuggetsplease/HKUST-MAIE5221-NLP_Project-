"""Private implementation states that are not frozen public contracts."""

from typing import Literal


_SessionState = Literal["idle", "active", "waiting", "ended"]
_ReservationState = Literal["reserved", "settled", "released", "uncertain"]
