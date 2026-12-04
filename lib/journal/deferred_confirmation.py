"""Owner consent shared by the readiness and journal guards of one apply."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import shlex
import sys

CONFIRMED_PLAN_ENV = 'AI_WORLDBUILDER_CONFIRMED_DEFERRED_PLAN'
# Reapply transports its explicit flag to one builder process. Consume it here
# so later subprocesses cannot inherit this command's owner confirmation.
_explicit_plan = os.environ.pop(CONFIRMED_PLAN_ENV, None)
_confirmed = ContextVar('deferred_groups_confirmed', default=None)


@contextmanager
def confirmation_scope():
    """Share consent across one apply's guards, then discard it even on failure."""
    global _explicit_plan
    token = _confirmed.set({'keys': set(), 'explicit_plan': _explicit_plan})
    # The flag belongs to this apply, even if it has no deferred groups or fails
    # before reaching its first confirmation check.
    _explicit_plan = None
    try:
        yield
    finally:
        _confirmed.reset(token)


def _recorded_approval(groups):
    """True when an owner-run ``approve-deferred`` record matches every cell's current groups."""
    import deferred_approvals
    try:
        return deferred_approvals.covers(groups)
    except (OSError, ImportError, RuntimeError, ValueError):
        return False


def confirm_deferred(build, groups, *, confirmed=False, command=None, undo='Nothing'):
    """Require explicit consent; reuse it only for this plan and identical groups."""
    from cell_journal import Refused
    global _explicit_plan
    key = (build.plan, build.pass_, json.dumps(groups, sort_keys=True))
    scope = _confirmed.get()
    confirmed_keys = scope['keys'] if scope is not None else None
    if confirmed_keys is not None and key in confirmed_keys:
        return
    if scope is None:
        # A caller using the journal guard directly still gets a single use.
        explicit_plan, _explicit_plan = _explicit_plan, None
    else:
        explicit_plan = scope.pop('explicit_plan', None)
    if confirmed or explicit_plan == build.plan:
        print('Owner confirmed these deferred groups with --confirm-deferred.')
    elif _recorded_approval(groups):
        print('Owner approval on record covers these deferred groups (approve-deferred).')
    else:
        from owner_question import owner_question
        if command is None:
            command = shlex.join(['env', f'{CONFIRMED_PLAN_ENV}={build.plan}',
                                  sys.executable, *sys.argv])
        question = owner_question(
            'apply-deferred-groups', f'Apply {build.pass_} {build.plan} with these groups deferred?',
            changes=f'Apply {build.pass_} {build.plan}; deferred groups remain unbuilt and unplanned.',
            deferred=groups, undo=undo, command=command)
        raise Refused('apply cancelled: deferred groups need owner confirmation\n' + question)
    if confirmed_keys is not None:
        confirmed_keys.add(key)
