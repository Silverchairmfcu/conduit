"""Entry point for the standalone shim binary (PyInstaller)."""
import sys

from harness.shim import main

if __name__ == "__main__":
    sys.exit(main())
