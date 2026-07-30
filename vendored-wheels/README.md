# vendored-wheels/

Pre-downloaded Python wheels for the HOME sovereignty stack.

IF (and only if) your wheels aren't prebuilt and found:

Run `scripts/cache_wheels.ps1` once on a machine with PyPI access to
populate this directory.  Future installs can then run with
`bootstrap.ps1 -OfflineOnly` and skip PyPI entirely.

This is sovereignty discipline applied to package management: we don't
trust an external service to be reachable when we need it.


Vendored Wheels come prepopulated for most Windows and Linux systems.
Apple/MacOs may require one time download