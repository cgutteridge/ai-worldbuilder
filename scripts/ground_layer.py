#!/usr/bin/env python3
"""CLI wrapper — implementation in ``lib/layers/ground_layer.py``."""
from __future__ import annotations

import runpy
import sys
from pathlib import Path


def main() -> None:
    """Activate ``--world`` then run the library module as ``__main__``."""
    tool = Path(__file__).resolve().parent.parent
    if str(tool) not in sys.path:
        sys.path.insert(0, str(tool))
    import script_env

    argv = list(sys.argv[1:])
    root = script_env.prepend_world_activation()
    from step_log import script_run, take_action

    action, sys.argv[1:] = take_action(sys.argv[1:])
    with script_run(__file__, argv, root=root, action=action):
        runpy.run_path(
            str(tool / "lib" / "layers" / "ground_layer.py"),
            run_name="__main__",
        )


if __name__ == "__main__":
    main()
