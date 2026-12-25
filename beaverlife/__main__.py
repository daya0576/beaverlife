"""Allow running beaverlife via python3 -m beaverlife."""

import sys
from beaverlife.cli import main

if __name__ == "__main__":
    sys.exit(main())
