# SPDX-License-Identifier: AGPL-3.0-or-later
import sys


def main() -> int:
    from .main import run
    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
