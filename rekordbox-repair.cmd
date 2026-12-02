@echo off
uv run --project "%~dp0rekordbox-repair" --locked --python 3.13 python -m rekordbox_repair.cli %*
exit /b %errorlevel%
