"""Stage 4 entry point. --analyze explicitly enables the configured real model."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.run_cached_study import main
if __name__=='__main__':raise SystemExit(main(['--agent',*sys.argv[1:]]))
