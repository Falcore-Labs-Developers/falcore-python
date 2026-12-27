from __future__ import annotations

DEFAULT_BASE_URL = "https://api.falcorelabs.com"
API_VERSION = "2026-11-08"  # sent as `Falcore-Version`

CONNECT_TIMEOUT = 5.0
READ_TIMEOUT = 30.0  # ordinary reads and small writes
GENERATION_TIMEOUT = 600.0  # generation, uploads, streams

DEFAULT_MAX_RETRIES = 2
INITIAL_RETRY_DELAY = 0.5
MAX_RETRY_DELAY = 8.0
MAX_RETRY_AFTER = 120.0  # a longer Retry-After is not waited for; the error is raised

# Above this a file goes up in parts (POST /v1/uploads) instead of one POST /v1/upload (the edge refuses bodies over 100 MB).
SINGLE_UPLOAD_LIMIT = 90 * 1024 * 1024
PART_SIZE = 16 * 1024 * 1024
LONG_POLL_SECONDS = 25
