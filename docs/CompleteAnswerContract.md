# Complete answer and verification contract

`complete-answer-v1` is an inspectable explanation artifact, not a trusted fact,
semantic verdict, human decision, or publication permission.

The provider response, deterministic findings and eligible explanation items are
stored separately. A response ending with `stop` can fail verification without
losing the received answer. A response ending with `length` is labelled
`incomplete`, never promoted to a complete answer. Cancelled and stale answers
are not adopted into the current answer view. Historical drafts without this
artifact remain historical; readers do not backfill them.

The public packet contains the received response, readable sections, generation
status, verification findings, task/basis identity and a content binding. Secrets
are redacted before persistence. Valid JSON can decode lone UTF-16 surrogates:
in that case the received escaped representation remains inspectable, but no
unserializable sections are derived from it. The request reaches a recorded
failure instead of leaving a pending draft or producing a server error.

`numeric-mentions-v1` binds each numerical expression to a trusted fact or
calculation and its period, entity and unit. Spans are checked against the
received text; unknown, overlapping and mismatched bindings are rejected.
Unbound prose remains in the unverified answer, outside eligible items. Source
identity and numerical equality do not establish semantic entailment.

Attached durations are calendar-checked against a trusted date interval. A
nine-month period does not authorize a business amount of nine. Incorrect
durations, dates and references retain their failure states.

The workbench renders answer text safely and shows generation, verification and
review separately. Same-task refresh can reattach an active request only when
its task visit and basis binding still match. Cancellation uses the same
identity check; task switches and late responses cannot modify a newer request.

Regression coverage:

- `tests/integration/test_eval037_complete_answer.py`: typed durations,
  per-measure identity, complete versus eligible content, incomplete responses,
  corrupt/historical packets, Unicode failures and real local HTTP paths with
  explicitly labelled transport test doubles.
- `tests/integration/test_eval037_frontend.py` and `tests/frontend/eval037.cjs`:
  same-task refresh and cancellation, cross-task isolation, A→B→A late results,
  basis changes, request failure and safe rendering. These are offline handler
  tests, not browser or human acceptance evidence.

Neither these tests nor a model's advisory suggestion performs independent
human review. Actual provider quality, current network availability and formal
report inclusion require their own evidence.
