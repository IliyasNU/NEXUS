import sys
from pathlib import Path

from .main import main

sys.exit(main(Path(sys.argv[1]).absolute()))
