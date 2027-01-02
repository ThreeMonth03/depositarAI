"""Shared admission and memory limits for the private session store."""

from depositarai.limits import LIMITS

# A few visitors must not hold the same places indefinitely.
MAX_EXTENSIONS = LIMITS["searchExtensions"]
WARNING_SECONDS = LIMITS["searchWarningSeconds"]
MAX_QUESTIONS = LIMITS["searchQuestions"]
SESSION_CAPACITY = 1000
# A class often has one address. Still, a few networks must not fill the store.
NETWORK_SESSION_CAPACITY = SESSION_CAPACITY // 20
# A search whose texts would take more than this can't be saved.
MAX_SESSION_STATE_BYTES = 20 * 1024
# Each attempt needs 32 hex digits and a separator in the Redis record.
MAX_TURN_ATTEMPTS = 64
STATE_SLOT_BYTES = 24 * 1024

SNAPSHOT_TTL_SECONDS = LIMITS["replyMinutes"] * 60
SNAPSHOT_CAPACITY = 128
MAX_SNAPSHOT_BYTES = 128 * 1024
SNAPSHOT_SLOT_BYTES = 164 * 1024

REDIS_HEADROOM_BYTES = 24 * 1024**2
_REQUIRED_BYTES = (
    SESSION_CAPACITY * STATE_SLOT_BYTES
    + SNAPSHOT_CAPACITY * SNAPSHOT_SLOT_BYTES
    + REDIS_HEADROOM_BYTES
)
_MAXMEMORY_STEP = 8 * 1024**2
REDIS_MAX_MEMORY = (
    (_REQUIRED_BYTES + _MAXMEMORY_STEP - 1) // _MAXMEMORY_STEP
) * _MAXMEMORY_STEP
REDIS_CONTAINER_MEMORY = 192 * 1024**2
