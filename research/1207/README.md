# Issue #1207 — Logger lifecycle research

Upstream: teksi/wastewater#1207; base: 14785ea7954714178acd667f8fdb8b9146afa4f9 (upstream main fetched 2026-12-17).
Existing research main has independent history; do not replace it. This branch starts at the exact upstream commit.
Stage: Research only. No staging or upstream publication.

## Candidate

Follow the existing INTERLIS LoggingHandlerContext remove/close pattern. Keep the two plugin-owned handler references on the persistent package logger. Share file handler configuration with the settings dialog and leave all external/child handlers alone. Preserve level mapping, formatter, append mode, propagation, and existing invalid-path exception behavior. Open a replacement file before releasing the old one. No change to INTERLIS or SQLAlchemy logging.

## Evidence

Baseline (actual extracted methods, real Python logging, mocked QGIS/Qt): first eight tests 3 pass / 5 fail, with duplicate registration, retained handlers and settings mismatch. Candidate: nine tests pass in isolated Linux, including 100 sequential reloads, repeated initialization with recreated class identity, file switching/disabling, error paths, child context and external file preservation, severity and format. The test harness extracts production methods rather than duplicating their bodies; it does not exercise full plugin imports, GUI or database integration.

Research CI checks Linux/Windows Python and the real QGIS message bridge on upstream stable/latest image tags; Qt settings/widgets and GUI unload dependencies remain mocked. Full GUI plugin enable/disable, module reload, actual INTERLIS import/export and native upstream matrix remain unverified until separately exercised. Existing pre-fix handlers without ownership references require a fresh QGIS process; do not delete unowned handlers to migrate an already contaminated process. Concurrent plugin instances and unload exceptions are not yet certified.

Run: python research/1207/test_logger_lifecycle.py
