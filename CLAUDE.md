# Psi-5 Trading Company (EasyFlash + 1351 mouse)

- Build: `python ef/efbuild.py [--bridge] [--newui] [out.crt]`. It assembles with `asm6502` from `C:\dev\c64\mousegui\tools` (not ca65/cc65) and needs the original D64 and the snapshots in `tools/`.
- Tests: `node js/test/run.js` (headless JS machine).
- VICE: `C:\dev\c64\GTK3VICE-3.9-win64\GTK3VICE-3.9-win64\bin\x64sc.exe`; run with `-controlport2device 3` for the 1351.
- Scenario harness: `tools/vicetest.py` (VICE, or the JS emulators with `--js`); scenarios in `tests/vice`; `make test` (JS), `make test-vice`. It also serves the sibling `C:\dev\c64\sentinel` repo (issue numbers such as hyperspace #29 are in `Bencepapa/sentinel-1351`).
- Notes: RE-NOTES.md, UI-REDESIGN.md, MOUSE-SUPPORT.md, progress.md.
