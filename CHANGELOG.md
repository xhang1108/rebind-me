# Changelog

All notable changes to this project are documented here.
This project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- New installs start with a built-in "Default" preset holding the bundled
  mapping, so the stock layout is one Apply away instead of unreachable once it
  has been edited. The mapping defaults are now defined once and shared by the
  mapping store and that preset.

### Fixed
- Simulated mouse clicks now hold the button down briefly (~40 ms) before
  releasing, so target applications observe a real pressed state and play the
  press animation instead of an instant click with no visible pressed phase.
- Bridge auto-falls back to the next free port when the configured port (default
  4173) is occupied, and persists the chosen port for the tray, plugin and
  tools.
- `switch-to-app` now matches the target by window title when the process name
  cannot be read, and logs candidate process names when no target is found.
