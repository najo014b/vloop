import sys
from pathlib import Path

# Match verif/run_generic.py's convention: "core" is imported as a bare
# top-level package, not verif.core, so DUT packages loaded via
# adapter._make_loader (which import "core.scoreboard" etc.) resolve
# consistently whether the engine or the test suite imports first.
_VERIF_DIR = Path(__file__).resolve().parents[2]
if str(_VERIF_DIR) not in sys.path:
    sys.path.insert(0, str(_VERIF_DIR))
