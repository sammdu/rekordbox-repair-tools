#!/bin/sh

launcher_dir=$(dirname "$0") || exit 1
exec uv run --project "$launcher_dir/rekordbox-repair" --locked --python 3.13 python -m rekordbox_repair.cli "$@"
