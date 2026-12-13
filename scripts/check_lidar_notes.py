#!/usr/bin/env python3
"""Check spec height datums against cached lidar; never edits specs or downloads."""
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import script_env
    script_env.ensure_import_paths()
    script_env.prepend_world_activation()
    from lidar_notes import main
    raise SystemExit(main())
