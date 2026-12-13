# Isolated synthetic demo deployment (manual approval only)

This path is **not v0.2.0 stable release or clinical qualification**. It does not modify the existing deploy workflow, live acceptance marker, production approval, release tags or existing services. Only a separate private demo service may be updated; no real patient inputs, real transport, SMS or cloud FHIR writes. Native Gemini audio remains unqualified and can incur charges. Human operator supervises synthetic inputs; arbitrary speech cannot be reliably certified synthetic. One instance, volatile state, no admin/ANM code in this first demo slice. No clinical reliance. Remove access after the demonstration.

## One-time prerequisites (cloud owner, not performed by PR)

Use separate service `vaaniseva-demo`, project aquasense-ai-hackathon, region asia-south1. Bootstrap a private placeholder Cloud Run service with the dedicated runtime identity, no public IAM, invoker IAM check enabled, zero minimum instances and max one instance. Use an approved inert placeholder image. No reuse of production/pre-release config, secrets or identity. If org policy cannot enforce private access, stop. Check inherited IAM as well as service policy; public probe must fail. No custom domain or public access.

Create dedicated runtime SA `vaaniseva-demo-runtime` with **no project/data roles**, only secret accessor on two new dedicated secrets `vaaniseva-demo-gemini-key` (separate restricted Gemini Developer API key) and `vaaniseva-demo-access-code` (random at least 20 chars). Store values privately in Secret Manager, never in Git or workflow logs. Set API quota/budget restrictions separately; max instances is not a hard spending cap. No production data/secret access.

Create dedicated Artifact Registry Docker repository `vaaniseva-demo-images` in asia-south1 and deployer SA `vaaniseva-demo-deployer`. Grant only service-scoped Run Developer and Run Invoker on the existing demo service, actAs on demo runtime SA, writer on demo registry, Service Usage Consumer as required. No project-wide Run admin/developer, no secret accessor, no roles on other services. Review inherited privileges. Create a dedicated WIF pool `vaaniseva-demo`, OIDC provider `github`, issuer https://token.actions.githubusercontent.com, mapping google.subject=assertion.sub. Restrict condition to:

```
assertion.repository_id=='1483320661' &&
assertion.repository_owner_id=='42069538' &&
assertion.sub=='repo:kartik-batta@42069538/vaaniseva@1483320661:environment:synthetic-demo' &&
assertion.workflow_ref=='kartik-batta/vaaniseva/.github/workflows/deploy-demo.yml@refs/heads/main' &&
assertion.event_name=='workflow_dispatch' &&
assertion.ref=='refs/heads/main'
```

Bind only that pool subject to roles/iam.workloadIdentityUser on demo deployer, using immutable subject above (project number 756126119231). No keys. Review OIDC subject format and effective permissions in the actual account before use. Create GitHub environment `synthetic-demo` restricted to main, required owner reviewer where supported, set environment-only APPROVED_DEMO_SHA after review of exact merged main and explicit synthetic-demo approval. If protection is unavailable or configuration differs, stop for review, never weaken existing WIF.

## Dispatch after review and merge

Verify exact main CI backend/frontend/secret-scan success. Set APPROVED_DEMO_SHA, then Actions → Deploy isolated synthetic demo → Run workflow on main → enter same full SHA and acknowledge synthetic-only unqualified scope. The workflow verifies SHA and current protected main and CI again before staging; no release tag is created. Image is built from exact git archive, pushed to dedicated registry and verified by digest. The service must already exist. Private IAM check, runtime configuration, digest, authenticated health and application-level unauthenticated dashboard 401 are checked before promotion; unauthenticated Cloud Run health must be denied. Staging uses the service URL audience for the identity token. If audience or IAM smoke fails, stop; do not make service public. Failed promotion attempts rollback to prior demo revision only; inspect actual traffic and clean up any leftover staging tag. No guaranteed rollback after cancellation/concurrency; retain previous digest. No paid live test initiated by deployment smoke. Successful smoke is not live acceptance.

For authorized viewers grant Run Invoker only on demo service, use an approved authenticated Cloud Run browser proxy or access solution, plus separate demo access code. Verify proxy supports HTTPS secure cookies and WebSockets; this is not yet tested. Do not expose publicly to work around proxy issues. Remove APPROVED_DEMO_SHA after deployment, revoke viewer access when finished. Validate actual synthetic workflow manually; if unsafe or unusable, stop the demo. This separate path never enables production release approval.

## Remaining evidence

Cloud provisioning, IAM/WIF, private browser connectivity, demo rollout and real voice behaviour are unverified until operator executes and records evidence. CI is deterministic only. No existing release gate waived.
