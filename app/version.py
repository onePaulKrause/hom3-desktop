"""
Version — single source of truth for the HOME — Office room build.

Format: home<major><letter>
  - <major> = numeric major series (0 = pre-1.0 development)
  - <letter> = a, b, c, ... per shipment within the major

Never use:
  - dots (0.1.0)
  - dashes (home-0-a)
  - "v" prefix
  - sprint/pass language ("pass3b", "sprint 1")

The version string is surfaced in:
  - The app title bar:           HOME — Office room (home0b)
  - GET /api/version JSON:       {"version": "home0b", ...}
  - GET /api/system/status:      includes version field
  - Logbook Shelf UI chip:       small badge next to chain state
  - scripts/show_version.ps1:    prints VERSION
  - The release artifact zip:    llmops_home0b.zip
  - docs/CHANGELOG.md:           every shipment is one heading

Event-kind versions (peer/v1, wallet/v1, etc.) are separate.  Those
version the wire/storage format and bump only on schema breaks.
"""
from __future__ import annotations

# The one place this is defined.  Bump in this file ONLY; everything
# else reads from here.
# v6a and later: version equals the public zip name; home-letter retired.
VERSION: str = "hom3v6r"

# Build timestamp gets stamped at zip-package time by the release process.
# When VERSION is read from a running app, BUILD_TS reports when this
# specific build's source was packaged.  See scripts/show_version.ps1.
BUILD_TS: str = "2026-07-21T06:00:00+00:00"


def version_string() -> str:
    """Canonical version string for display."""
    return VERSION


def build_id() -> str:
    """Version + build timestamp, for /api/version responses."""
    return f"{VERSION} ({BUILD_TS})"
