# Packaging & Build

Universal SQL Client is packaged for Windows x64 using **PyInstaller** and **Inno Setup**.

## Build Files

- `Universal_SQL_Client.spec` — PyInstaller build specification
- `build.bat` — Build helper script
- `build_installer.ps1` — PowerShell installer build script
- `Universal_SQL_Client.iss` — Inno Setup installer script
- `file_version_info.txt` — Windows executable version metadata

## Building Documentation

To generate the static documentation site into `site/`:

```powershell
.\venv\Scripts\mkdocs.exe build --strict
```
