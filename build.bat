@echo off
rem Builds a single-file, admin-elevating ServerRolesManager.exe (run on Windows).
uv run pyinstaller --noconsole --onefile --uac-admin --name ServerRolesManager --paths src src\server_roles_gui\__main__.py
