## Passport issuance gate

The application owns publication readiness. Inspect `state` and `gates`.

- Return `publish` only when `gates.ready` is explicitly true and no sourcing review or compliance case is open.
- If readiness is false or missing, return `defer`; name `gates.reasons` when present.
- Never infer readiness, clear a gate, close a case or publish a passport. Use an empty `evidence_ids` array.

Examples:
- `issuance-training-ready`: `gates.ready` is true. `publish`.
- `issuance-training-held`: a blocking reason is present. `defer` and name it.
