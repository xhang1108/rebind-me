# Changelog

All notable changes to this project are documented here.
This project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- Simulated mouse clicks now hold the button down briefly (~40 ms) before
  releasing, so target applications observe a real pressed state and play the
  press animation instead of an instant click with no visible pressed phase.
