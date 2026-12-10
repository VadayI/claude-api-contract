---
paths:
  - "Dockerfile"
  - "scripts/deploy-mock.sh"
  - ".github/workflows/**"
---

<!-- Generated path-scoped rule — do not edit. SOURCE docs/ai/rules/deploy.md SHA256 ca3da0f30a6becea699ea7dc05f43db22364c63ef576eac3c6e83a6b73a7ce3f -->

# Deploy model (Prism mock → Docker → VPS)

> Loaded per-command by `/ship-contract` (`docs/ai/rules/deploy.md`).

The contract is delivered as a **static Prism mock** packaged into a Docker image and deployed directly on a VPS at `http://IP:PORT` (no nginx, no TLS). This is appropriate for development/staging mocks — the mock is stateless, read-only, and returns only contract-defined shapes.

## Architecture

```
[local machine]                   [ghcr.io]                [VPS]
openapi.yml + Dockerfile ──build──► image ──push──► pull ──► docker run
  (static Prism mock)           ghcr.io/<owner>/          -p PORT:PORT
                                <repo>-mock:<vX.Y.Z>      -h 0.0.0.0
                                                           │
                          backend + frontend ◄── http://IP:PORT
```

## Invariants

- **Agent never SSH-es.** The script builds and pushes locally; the user runs the VPS command.
- **Image tag = contract tag.** `ghcr.io/<owner>/<repo>-mock:<vX.Y.Z>` tracks the version; consumers know exactly what schema they're hitting.
- **Static mode only.** Deterministic responses from `examples` in the schema. No `-d` flag.
- **`-h 0.0.0.0` is required** in the Prism CMD — without it the mock is unreachable from outside the container.
- **`-m false` (single-process) is required** in the Prism CMD inside Docker — prism 5's default multiprocess mode reads `cluster.isPrimary`, which is `undefined` in a container, crashing at startup with `Cannot read properties of undefined (reading 'isPrimary')`. Local `npm run mock` is unaffected (it runs Prism directly via Node, not multiprocess).
- **`GITHUB_PERSONAL_ACCESS_TOKEN`** must have `write:packages` scope for `docker push` to `ghcr.io`. Never print or log the token.

## Readiness gate

Two gates, both before `docker push` (P11-12, `docs/ai/readiness.md`):

1. **Deployment readiness report.** `docs/deploy/readiness/<profile>.md` for a saved
   profile with `contract_mode: mock` must show a **pre-deploy** verdict `READY` or
   `READY_WITH_LIMITATIONS` for the **same revision and config** as the checkout being
   shipped (identity block: revision, config digest). Missing report, another revision or
   config, `NOT_VERIFIED` or `NOT_READY` → STOP and run the `deployment-readiness`
   workflow. After the user started the container on the VPS, the same workflow records
   the **post-deploy** smoke (`target_smoke`) and resolves the post-deploy verdict.
2. **Stack gate.** `bash scripts/check_ready.sh` must pass before packaging. It verifies:
   compile + drift + lint + examples + endpoints registry + Prism smoke + breaking +
   artifact presence + auth endpoints. Auth endpoints (`/api/v1/auth/login`, `/refresh`,
   `/token`) are required only for the user-auth profile (`features: auth` in
   `project.json`, otherwise `User auth:` in `PROJECT.md`; `scripts/check_auth_paths.sh`);
   an `admin-only` contract passes without them. A contract that fails this gate is not
   ready for consumers.

**A mock never proves a backend.** Mock readiness says the image serves the contract's
shapes; backend readiness is the Django project's own profile.

## Security notes

- Direct `IP:PORT` is appropriate for dev/staging mocks (no auth required — contracts describe only shape, not secrets).
- If the ghcr.io package is private, the VPS needs `docker login ghcr.io` before `docker pull`.
- For production-adjacent environments: add TLS termination and IP allowlisting.

<!-- END SOURCE docs/ai/rules/deploy.md -->
