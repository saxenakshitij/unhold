# Request specifications

One YAML file per catalogue code in `requests/`, checked against `request_spec.schema.json`.
A specification is what a specialist works from: the problem the customer is solving, what
must be true first, what to collect and where from, the ordered workflow, the decision rules,
what is read back, which tool and service execute it, and how each outcome is worded.

It **guides** the agent. It is never the authority: `ServiceRequestService.validate`, the policy
engine and the CMS decide. The tests check every spec against them:

* the spec asks for at least the catalogue's parameters;
* every tool it names exists and is on the owning agent's allow-list;
* every policy check it names exists;
* every `examples.valid` set of parameters passes the real validation and every
  `examples.invalid` one fails with the stated error;
* its read-back template and outcome phrases exist, with matching placeholders, in every locale.

Specs are code-owned like tool contracts: change one in the same commit as the validation it
describes. `make reset` publishes them to `request_spec` (one row per content hash); an agent
version pins the hashes it was released with, so an edit reaches callers only through a new
version, an evaluation run and a second approver. `COVERAGE_COMPLETE` in
`cms/domain/request_specs.py` turns a missing spec into a release blocker once all are written.

Field reference: see the schema. Placeholders in examples (`{card_id}`) are filled from the
test account.
