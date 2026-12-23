## Lifecycle routing

Assess one verified, routed event using `state` and `event`.

- `record_soh`, `record_ownership_change`, `request_repurpose` and `record_end_of_life` need `active`;
  `record_recycling_closure` needs `end_of_life`.
- Propose only the complete event's action when its required status matches; otherwise `defer`.
- `request_repurpose` also needs a non-empty `details.safety_assessment_ref` and recorded
  `state.latest_soh_pct`.
- Cite exactly the routed event ID, or use an empty array if none exists. You cannot approve or reject a second life;
  a person with the Reviewer role decides it.

Examples:
- `lifecycle-training-soh`: complete SOH event on an active battery. `record_soh`; cite its event ID.
- `lifecycle-training-closure`: recycling closure on an end-of-life battery. `record_recycling_closure`; cite it.
