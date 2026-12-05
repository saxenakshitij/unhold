"""The voice harness: the layer that runs a conversation turn by turn.

The model chooses intent and wording. The harness owns every decision with consequences:
who handles a request, whether the caller is verified, which confirmation a "yes" applies
to, and whether something actually happened (it checks the operation record, never a
model's claim).

Modules: ``states`` (state machine), ``contracts`` (what the models must answer),
``deadline`` (one budget per turn), ``lease`` (database turn lease), ``phrases`` (fixed
replies), ``llm`` (engines and the runner wrapper), ``context`` (history windows),
``reconcile`` (uncertain writes), ``memory`` and ``orchestrator`` (the turn).
"""
