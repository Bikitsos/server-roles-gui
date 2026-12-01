# Server Roles Manager

PySide6 GUI for Windows Server that backs up, compares and restores installed roles and
features. It is a GUI version of `ServerRolesMenu.ps1` and reads/writes the same JSON format
(`ServerRolesBackup.json`), so backups are interchangeable with the script.

| Script option | GUI |
|---|---|
| 1. Backup to file | **Backup now** |
| 2. Install from file | **Install** tab (pick features, confirm) |
| 3. Compare with backup | **Compare** tab (filter by status/text) |
| 4. View backup | **Backup File** tab |
| 5. Export elsewhere | **Export to…** |
| (new) Restore from a role list | **Import CSV…** (a CSV with a `Name` column, e.g. from `Get-WindowsFeature \| Where Installed \| Select Name \| Export-Csv`) |

Backup files can be `.json` (same format as the script) or `.csv`; **Backup now** / **Export to…** write
CSV when the file name ends in `.csv`. A CSV without a `DisplayName` column shows the feature name instead.

Features are read with `Get-WindowsFeature` and installed with
`Install-WindowsFeature -IncludeManagementTools` via `powershell.exe`. Installing requires
administrator rights (use **Restart as administrator** or the built exe, which self-elevates).

## Run

```
uv sync
uv run server-roles-gui
```

On non-Windows hosts the app runs in demo mode with sample data (also forced on Windows with
`SERVER_ROLES_DEMO=1`), which is handy for UI development.

## Test

```
uv run pytest
```

## Build an exe (on Windows)

```
build.bat
```

Output: `dist\ServerRolesManager.exe`.

## Releases

Pushing a `v*` tag runs the **Build** GitHub Action, which tests, builds
`ServerRolesManager.exe` on Windows and attaches it to a GitHub release. `release.bat [patch|minor|major]`
bumps the version, commits, tags and pushes. Every push and pull request also uploads the exe as a workflow artifact.
