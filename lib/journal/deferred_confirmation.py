"""Owner consent shared by the readiness and journal guards of one apply."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os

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


def confirm_deferred(build, groups):
    """Require explicit consent; reuse it only for this plan and identical groups."""
    from cell_journal import Refused
    global _explicit_plan
    key = (build.plan, build.pass_, json.dumps(groups, sort_keys=True))
    scope = _confirmed.get()
    confirmed = scope['keys'] if scope is not None else None
    if confirmed is not None and key in confirmed:
        return
    if scope is None:
        # A caller using the journal guard directly still gets a single use.
        explicit_plan, _explicit_plan = _explicit_plan, None
    else:
        explicit_plan = scope.pop('explicit_plan', None)
    if explicit_plan == build.plan:
        print('Owner confirmed these deferred groups with --confirm-deferred.')
    else:
        try:
            answer = input(f'Apply {build.pass_} with these groups deferred? [y/N] ').strip().lower()
        except (EOFError, OSError):
            answer = ''
        if answer not in ('y', 'yes'):
            raise Refused('apply cancelled: deferred groups need owner confirmation '
                          '(reapply accepts --confirm-deferred for the owner\'s explicit yes)')
    if confirmed is not None:
        confirmed.add(key)
