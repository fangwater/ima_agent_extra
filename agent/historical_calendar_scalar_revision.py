"""Versioned calendar-scalar entry points for current and archived callers."""

from functools import partial

from . import calendar_scalar_fields as rule
from . import historical_native_fact_revision as projection

VERSION = rule.REVISION
plausible = partial(projection.plausible, rule)
project_calendar_scalar = partial(projection.project_fact, rule)
reconcile_calendar_scalars = partial(projection.reconcile, rule)
screen_and_project = partial(projection.screen_and_project, rule)
replay_calendar_scalars = partial(projection.replay, rule)
