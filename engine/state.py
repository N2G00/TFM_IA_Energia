"""
Per-user in-memory state.
Each registered user gets exactly one UserState, owned exclusively by
that user's own asyncio task (see engine/ingest.py). Because asyncio
tasks in a single event loop never run truly concurrently between
`await` points, and no task ever touches another chat_id's UserState,
this needs no locking.
This is the thing that replaces per-tick Firestore reads: state and
rolling history live here, in memory, updated directly by Home
Assistant's pushed state_changed events.
"""

from collections import defaultdict, deque
from dataclasses import dataclass, field

HISTORY_MAXLEN = 300

@dataclass
class UserState:
    chat_id: str
    historial: dict = field(default_factory=lambda: defaultdict(lambda: deque(maxlen=HISTORY_MAXLEN)))
    estado_actual: dict = field(default_factory=dict)
    area_last_dirty: dict = field(default_factory=dict)
    area_last_processed: dict = field(default_factory=dict)
    senales_activas: dict = field(default_factory=dict)
    senales_por_entidad: dict = field(default_factory=dict)

class UserRegistry:
    """Owns the mapping from chat_id to that user's UserState."""
    def __init__(self):
        self._users: dict[str, UserState] = {}

    def get_or_create(self, chat_id: str) -> UserState:
        chat_id = str(chat_id)
        if chat_id not in self._users:
            self._users[chat_id] = UserState(chat_id=chat_id)
        return self._users[chat_id]

    def remove(self, chat_id: str):
        self._users.pop(str(chat_id), None)

    def chat_ids(self):
        return set(self._users)

    def get(self, chat_id: str):
        return self._users.get(str(chat_id))
