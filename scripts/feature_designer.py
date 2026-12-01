#!/usr/bin/env python3
"""Prepare a feature designer brief, then record explicit completed street reads."""
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import script_env
    script_env.ensure_import_paths()
    script_env.prepend_world_activation()
    from feature_designer import main
    raise SystemExit(main())
