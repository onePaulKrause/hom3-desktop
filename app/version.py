"""
Version: the single source of truth for the HOM3 build.

Format: hom3v<major><letter>
  - <major> = numeric major series (0 = pre-1.0 development)
  - <letter> = a, b, c, ... per shipment within the major

Never use:
  - dots (0.1.0)
  - dashes (hom3-7-p)
  - any other prefix or suffix

The version string is surfaced in:
  - The app title bar:           HOM3 and the version
  - GET /api/version JSON:       {"version": "hom3v7r", ...}
  - GET /api/system/status:      includes version field
  - Logbook Shelf UI chip:       small badge next to chain state
  - scripts/show_version.ps1:    prints VERSION
  - The update kit zip:          hom3v7r.zip

Event-kind versions (peer/v1, wallet/v1, etc.) are separate.  Those
version the wire/storage format and bump only on schema breaks.
"""
from __future__ import annotations

# The one place this is defined.  Bump in this file ONLY; everything
# else reads from here.
# The version equals the update kit's zip name.
VERSION: str = "hom3v7r"

# Build timestamp gets stamped at zip-package time by the release process.
# When VERSION is read from a running app, BUILD_TS reports when this
# specific build's source was packaged.  See scripts/show_version.ps1.
BUILD_TS: str = "2026-12-22T20:00:00+00:00"


def version_string() -> str:
    """Canonical version string for display."""
    return VERSION


def build_id() -> str:
    """Version + build timestamp, for /api/version responses."""
    return f"{VERSION} ({BUILD_TS})"
