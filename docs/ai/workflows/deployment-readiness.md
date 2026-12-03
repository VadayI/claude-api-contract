# Deployment readiness — portable contract procedure

Read AGENTS.md. Coordinators delegate; an assigned worker executes within its scope. Runtime tool names are examples; preserve all substantive steps using available capabilities.

Decide whether one exact contract revision, artifact and configuration may be
published or deployed for one saved deployment profile, and afterwards whether
the deployed state holds. Readiness **never deploys**. Logic, statuses and limits
are defined in `docs/ai/readiness.md` and ADR 0003
(`docs/ai/decisions/0003-deployment-readiness.md`); this procedure orders the
steps and maps them onto this template. Role: `deployment-readiness`
(`docs/ai/roles/deployment-readiness.md`).

## Step 0 — this session (D17)

Run `python scripts/ai/workdir.py`. Exit 1: show its message and move checklist
to the user and STOP. For Codex start with `--no-daemon` from a normal clone,
never from a linked worktree.

## Rules for the whole procedure

- You never run `docker`, `ssh`, `curl` against a target, `scripts/deploy-mock.sh`
  or the full runner yourself. You render commands; the user runs them and shows
  the output; you record it.
- Never read a real `.env` and never print secret values; notes hold non-secret
  output only (`add-evidence` refuses secret patterns).
- Never invent a PASS. A rule without shown output stays NOT_VERIFIED.
- The user's machine runs other projects. Never suggest commands that stop
  containers you did not start or the whole runtime (`docker stop`/`rm` of
  foreign containers, restarting Docker Desktop, `wsl --shutdown`). Never assume a
  fixed host port is free: publish targets as `-p 127.0.0.1::<container port>`
  and read the address with `docker port`, or let a script pick a free port.
- Run/stop evidence must show the stop: after stopping, the address refuses
  connections and nothing listens on the port. Stop by the port or the container
  name, not only a wrapper process (`npx`, shell).
- Writes: only `.ai-runtime/readiness/**`, `docs/deploy/evidence/**`,
  `docs/deploy/readiness/**`, and `deployment.<name>` in
  `docs/project-state/project.json` after the user agreed to the shown diff. No
  contract, spec or example changes.

## Contract specialization

- `contract_mode: artifact` — the published `openapi.yml` (and its release tag)
  consumed by Django and React. Pass `--artifact file:openapi.yml`. Post-deploy:
  `consumer_artifact` (a consumer fetched the tagged artifact).
- `contract_mode: mock` — the Prism mock image (`docs/ai/rules/deploy.md`).
  Pass `--artifact image:sha256:<digest>` once the user built the image (until
  then the run stays on `git-tree`). Post-deploy: `target_smoke` against
  `http://IP:PORT`, showing the image tag. **A mock never proves a backend.**
- Runner bindings: `templates/ai/readiness-bindings.json` (drift, Spectral,
  examples, registry, breaking, Prism checks of `templates/ai/checks/contract.json`).
- `bash scripts/check_ready.sh` is the stack gate the user runs; its auth step
  follows the auth profile (`check_auth_paths.sh`: `features: auth` in
  `project.json`, otherwise `User auth:` in `PROJECT.md`; admin-only needs no
  login endpoints).

## Input

Ask, without defaults, for:

1. the saved profile name (or the data to create one: target, exposure, data,
   contract mode, non-secret `config_files`);
2. the phase: `pre_deploy` or `post_deploy`;
3. for `post_deploy`, the deployed address and the image tag or release tag.

## Steps

1. **Project and maturity.** Read `docs/project-state/project.json`. If `plan`
   stops for maturity, run `python scripts/ai/readiness_run.py migrate-maturity`,
   show the proposal (stage plus `legacy` floor) and write it into
   `project.json` only after the user agreed. If the profile is missing:
   `readiness_run.py save-profile --name <n> --target … --exposure … --data …
   --contract-mode artifact|mock --config-file …`, show the diff, rerun with
   `--yes` only after explicit consent.
2. **Plan.** On a clean checkout of the exact revision:
   `python scripts/ai/readiness_run.py plan --profile <n> --phase <phase> [--artifact …]`.
   A modified tracked file or another `HEAD` is a STOP: ask the user to commit or
   check out the revision. Show the run ID and the commands files.
3. **Runner (D12).** Give the user the runner command from `commands.sh` /
   `commands.ps1` (or ask for the GitHub Actions artifact of the same commit:
   `gh run download`). Then
   `readiness_run.py ingest-runner --run <run> --result <file> --source local|github`.
   A result for another commit or catalog is refused; ask for the right one.
4. **Manual and target evidence.** For each remaining rule give the user the
   concrete command (for example `bash scripts/check_ready.sh`, the image
   digest, the release tag, a `curl` of the deployed mock); save the non-secret
   output as `docs/deploy/evidence/<n>/<rule>.md`; record it with
   `add-evidence --source manual|target --status … --recorded-by deployment-readiness`.
   Without access to the target the rule stays NOT_VERIFIED with its command.
5. **Verdict and report.** `readiness_run.py verdict --run <run>` then
   `readiness_run.py report --run <run>`. Fill only the agent sections of
   `docs/deploy/readiness/<n>.md` (run/stop/rollback for the mock image, risks,
   recommendations), in English; never edit generated blocks. Exit 1 from
   `report` means an edited block: show `<n>.md.readiness-proposed`.
6. **Handoff (P11-12).** Pre-deploy READY/READY_WITH_LIMITATIONS: `/ship-contract`
   (mock) or `/release` (artifact) may proceed for this revision and config;
   otherwise list the blockers and NOT_VERIFIED items and STOP. After the user
   deployed or published: rerun this procedure with `--phase post_deploy`.
7. **Summary.** Reply in the user's language: profile, run ID, verdict per
   phase, blockers, NOT_VERIFIED items with their commands, the report path and
   the next step. State that nothing was deployed.
