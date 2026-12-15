"""MarketPulse AI backend."""

# Kept in lock-step with pyproject.toml's `version` (bump BOTH together).
__version__ = "10.2.0"

# Human-visible build tag, printed at startup and echoed by /health/live. It
# exists so "which code is actually running?" is answerable in one glance: the
# v5 incident shipped a cookie-parser fix whose absence in a user's log proved
# the API was executing stale sources. Bump with every packaged delivery.
__build__ = "v10.2.0"
