import os

# The test suite drives config syncs itself: tempa-api's own catch-up loop (TEMPA-079, always on otherwise)
# would read whatever database TEMPA_DATABASE_URL names. Set before tempa_api.main caches its settings.
os.environ.setdefault("TEMPA_CONFIG_SYNC_LOOP", "false")
