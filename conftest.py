import sys
from pathlib import Path

# Tests import the tool module directly from the repository root.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
