"""Synchronous Claude Code Stop/SubagentStop step-log ingestion (JSON stdin)."""
from script_env import ensure_import_paths

ensure_import_paths()

import argparse
import json
import sys

import active_world
from step_log_transcript import record_hook
from step_log_audit import write_audit


def main(argv=None):
    """Never block agent teardown; skip unrelated sessions without world evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--world')
    parser.add_argument('--feature')
    parser.add_argument('--layer', choices=('ground', 'trees', 'decor', 'label'))
    parser.add_argument('--cell')
    args = parser.parse_args(argv)
    try:
        payload = json.load(sys.stdin)
        if isinstance(payload, dict):
            result = record_hook(payload, worlds_dir=active_world.worlds_root(), **vars(args))
            write_audit(result)
            if result is not None and result.transcript.calls:
                unscoped = len(result.transcript.calls) - len(result.routes)
                print(f'step-log hook: {len(result.written)} new API calls logged; '
                      f'{unscoped} unscoped; {result.actor_tags} actor tags', file=sys.stderr)
            return result
    except (OSError, RuntimeError, TypeError, ValueError):
        # Hook failure must not change the script's or agent's success behavior.
        print('step-log hook: skipped incomplete or unavailable input', file=sys.stderr)
    return None


if __name__ == '__main__':
    main()
