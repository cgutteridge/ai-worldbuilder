#!/usr/bin/env python3
"""Print and execute a bounded, explicitly selected building street-frame plan."""
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import script_env
    script_env.ensure_import_paths()
    script_env.prepend_world_activation()
    from street_frame_acquisition import main
    raise SystemExit(main())
