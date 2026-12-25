"""Service layer for finhealth.

Service modules encapsulate the application's business logic — every
piece of orchestration that is not pure HTTP plumbing or ORM
mapping lives here. Active services cover dashboard aggregation,
deterministic merchant normalisation, recurring detection, and JSON
transaction creation.

Why services exist as their own package
---------------------------------------

* **Testability.** Pure-Python services are easy to exercise in
  isolation without spinning up the FastAPI app.
* **Layering.** Routes (``app/api``) translate HTTP <-> service
  calls; services do not know about HTTP. Models (``app/models``)
  know about persistence; services know about workflows.
* **Replaceability.** Changing a workflow (for example the input
  transport that feeds transactions) is a service swap, not an API
  rewrite.

The legacy ``pdf`` and ``llm`` subpackages and the ingestion
orchestrator were removed with the JSON-only ingestion refactor;
historical PDF-backed rows remain readable through the API.
"""
