"""Entry point: uv run python3 main.py [--config config.yaml]"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from image_slideshow.slideshow_pi import main

if __name__ == "__main__":
    raise SystemExit(main())
