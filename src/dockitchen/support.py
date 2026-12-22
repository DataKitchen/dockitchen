"""Where to get help: the one line a failed `dockitchen doctor` and an unexpected error print (never under --json)."""
from __future__ import annotations

import sys
from typing import TextIO

DISCUSSIONS = "https://github.com/DataKitchen/dockitchen/discussions"
HELP_LINE = (f"Stuck? Ask at {DISCUSSIONS} with the output of `dockitchen --version` and `dockitchen doctor`.")


def say_where_to_get_help(file: TextIO | None = None) -> None:
    """Print HELP_LINE (to stderr unless told otherwise)."""
    print(HELP_LINE, file=file if file is not None else sys.stderr)
