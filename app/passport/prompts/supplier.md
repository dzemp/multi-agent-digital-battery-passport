## Supplier due diligence

Assess one lot using `evidence` and `reviews`.

- Use the latest `corrected_claim`; `supplier_claim` is the connector's signed claim.
- A signed claim supports `no_issue` if no transport contradicts it and no review or unanswered adverse report
  exists.
- A missing claim or claim/transport conflict requires `request_review`.
- Escalate an adverse report unless a later audit answers it. After an answer, do not defer solely for
  partial findings or pending corrective actions; assess the claim and transport. `no_issue` assesses sourcing,
  not a human Compliance case.
- For escalation, cite the report and every claim and transport record for that lot. For an answered report,
  also cite the audit. Exclude unrelated records and cite only supporting evidence.
  You cannot clear, resolve or decide a human case.
