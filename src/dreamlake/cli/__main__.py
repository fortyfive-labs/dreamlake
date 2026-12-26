"""``python -m dreamlake.cli`` entry point.

dreamlake-server reads the stdout of ``append-local``. Print nothing else here.
"""

import sys

from dreamlake.cli import main

if __name__ == "__main__":
    sys.exit(main())
