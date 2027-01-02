import sys
from pathlib import Path

from nexus2.host.main import main

raise SystemExit(main(Path(sys.argv[1]).absolute()))
