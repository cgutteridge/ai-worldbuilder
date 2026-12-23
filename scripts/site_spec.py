#!/usr/bin/env python3
"""View and edit site build specs, and print the spec key reference.

  show SPEC...                     brief summary
  show SPEC... -k roofs -k 'groups.*.front'    values at paths (--full for all of a long one)
  set SPEC path=value [path+=value] [--unset path] [--dry-run]     validated before writing
  find 123456                      which specs use a way id, label or name
  schema [house|feature|facade] [key]          spec keys (no world needed)

SPEC is a name under site/builds, a path, or for show a quoted glob; set writes only under site/builds. Paths are dot separated
and ``*`` matches all (quote it). A value is JSON when it parses, else text; ``@file`` reads JSON.

Usage: python3 scripts/site_spec.py --world <world> show <spec>
"""
from __future__ import annotations

import argparse
import sys

import script_env

MAX_SPECS = 40


def parser() -> argparse.ArgumentParser:
    """The CLI parser; ``--world`` is accepted before or after the command."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--world', metavar='NAME', default=argparse.SUPPRESS,
                        help='directory under worlds/ (required except for schema)')
    ap = script_env.make_parser(__doc__, parents=[common])
    sub = ap.add_subparsers(dest='command', required=True)
    show = sub.add_parser('show', parents=[common])
    show.add_argument('spec', nargs='+')
    show.add_argument('-k', '--key', action='append', default=[], metavar='PATH')
    show.add_argument('--full', action='store_true')
    edit = sub.add_parser('set', parents=[common])
    edit.add_argument('spec')
    edit.add_argument('assignment', nargs='*')
    edit.add_argument('--unset', action='append', default=[], metavar='PATH')
    edit.add_argument('--dry-run', action='store_true')
    find = sub.add_parser('find', parents=[common])
    find.add_argument('term')
    schema = sub.add_parser('schema', parents=[common])
    schema.add_argument('kind', nargs='?')
    schema.add_argument('key', nargs='?')
    return ap


def show_lines(spec_edit, paths, keys, *, full=False) -> list[str]:
    """Output lines for ``show`` over resolved spec files.

    @param spec_edit: the ``spec_edit`` module
    @param paths: spec files
    @param keys: dot paths; empty for the summary
    @param full: print long values whole
    @returns: printable lines
    """
    out = []
    for path in paths[:MAX_SPECS]:
        spec = spec_edit.read(path)
        prefix = f'{path.stem} ' if len(paths) > 1 else ''
        if not keys:
            first, *rest = spec_edit.summary(spec)
            out += [f'{path.name}: {first}', *rest]
        for key in keys:
            found = spec_edit.matches(spec, key)
            out += [f'{prefix}{".".join(parts)}: {spec_edit.brief(value, 0 if full else spec_edit.WIDTH)}'
                    for parts, value in found] or [f'{prefix}{key}: (absent)']
    if len(paths) > MAX_SPECS:
        out.append(f'... {len(paths) - MAX_SPECS} more specs not shown; narrow the glob')
    return out


def main(argv=None) -> None:
    """Run the CLI."""
    ap = parser()
    args = ap.parse_args(argv)
    script_env.ensure_import_paths()
    if args.command == 'schema':
        import spec_reference
        print('\n'.join(spec_reference.render(args.kind, args.key)))
        return
    if not getattr(args, 'world', None):
        ap.error('--world is required')
    root = script_env.activate_world_from_args(args)
    import spec_edit
    if args.command == 'find':
        print('\n'.join(spec_edit.find(args.term, root)) or f'no spec matches {args.term!r}')
    elif args.command == 'show':
        paths = [p for arg in args.spec for p in spec_edit.resolve(arg, root)]
        print('\n'.join(show_lines(spec_edit, paths, args.key, full=args.full)))
    else:
        paths = spec_edit.resolve(args.spec, root)
        if len(paths) != 1:
            ap.error('set edits one spec')
        print('\n'.join(spec_edit.edit(paths[0], args.assignment, args.unset,
                                       root=root, dry_run=args.dry_run)))


if __name__ == '__main__':
    sys.exit(main())
