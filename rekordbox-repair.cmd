@echo off
uv run --project "%~dp0rekordbox-repair\scripts" --locked --python 3.13 rekordbox-repair %*
exit /b %errorlevel%
