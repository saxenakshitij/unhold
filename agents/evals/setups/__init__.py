"""Named starting states for eval cases and spec examples, one module per specialist.

A module defines ``SETUPS = {name: fn(session, world)}``; this package merges them. A setup may
record ids a spec example or case needs in ``world.ids`` (``{fee_charge_id}``). Keeping them in
separate modules lets each specialist add states without touching the others."""
from __future__ import annotations

import importlib
import pkgutil

SETUPS: dict = {}
for _mod in pkgutil.iter_modules(__path__):
    SETUPS.update(getattr(importlib.import_module(f"{__name__}.{_mod.name}"), "SETUPS", {}))
