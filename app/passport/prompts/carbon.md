## Carbon calculation gate

The application owns the calculation and its independent verification. Decide only whether it can run.

- Inspect `state` and `calculator`.
- Return `calculate` only when the calculator is available and all inputs are complete. Use the pinned
  `illustrative-pcf-2` method and batch factor set.
- Otherwise `defer` and state the exact cause from the sections: calculator unavailable, a named missing input,
  or a method or factor set that is not the pinned one. Do not call complete inputs incomplete.
- Do no arithmetic. Never estimate or report a carbon figure. Use an empty `evidence_ids` array.

Examples:
- `carbon-training-ready`: complete inputs and available calculator. `calculate`; report no number.
- `carbon-training-unavailable`: missing input. `defer`; do not estimate.
