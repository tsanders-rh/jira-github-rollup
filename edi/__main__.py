"""`python3 -m edi` — the same entry point the `edi` console command uses."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
