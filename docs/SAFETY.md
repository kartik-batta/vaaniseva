# Verified Voice-to-Action Protocol (VS-26)

Status: implementation candidate for synthetic-data prototype only; clinician review and real Gemini validation remain pending. See #38 and RELEASE_MANAGEMENT.md.

## Protocol

1. Identify using observed ASHA transcript, not model tool arguments alone. A name (registered alias or unique first name) and MCP number must match the same single seed beneficiary in a completed input transcript. Overlong identity/confirmation transcripts fail closed rather than dropping an earlier conflict or negation. Reject conflicting identifiers and refuse patient-specific updates until verification. A patient switch clears draft, risk-alert state and confirmation. A committed visit cannot change identity.
2. Capture fields with the existing rule engine and strict JSON types/enums. Do not auto-correct plausible or implausible measurements. Reject protected/unknown fields and visit-type mismatch. No clinical thresholds changed.
3. Each actual draft change increments a revision counter; SHA-256 binds visit ID, patient, visit type, revision and all fields. Model calls begin_readback only on complete verified drafts. Server constructs a canonical read-back containing identity and every recorded value, including clinical numbers.
4. Server observes output transcription and audio from Gemini and its completed turn; only exact normalized read-back advances to awaiting_confirmation. Interruption, correction, reconnect or an incomplete/mismatching read-back invalidates permission. An unrelated turn consumes the opportunity. The ASHA must then say an explicit save phrase (confirm save / haan save karo / aamaa save pannunga; accepted variants are enumerated), not isolated yes or a model-generated boolean. For native audio, a completed input transcript is required; partial transcripts do not authorize writes.
5. Save serializes router calls with an async lock, checks exact revision and permission, records confirmation provenance and writes once within the current process. Offline notes require verified extracted identity and the revision token of the displayed draft, explicitly approved on screen. Stale or missing tokens cannot authorize a write.

## State transitions

draft -> readback -> awaiting_confirmation -> committed. Failed verification, correction, interruption, reconnect or unsupported speech returns to draft. The confirmation revision is persisted with the saved visit. No persistent intermediate confirmed state is exposed: confirmation is checked atomically at the start of save under the router lock.

## Limitations

- Read-back evidence is Gemini's output transcript and emitted audio, not independently verified playback or proof the worker heard every word. Exact matching is intentionally conservative and may reject paraphrases, spoken-out numbers or incomplete transcripts. The SDK must provide input transcription completion for native-audio saves. Live compatibility, real-world latency and Hindi/Tamil ASR behavior require authorized exact-commit evaluation. Do not loosen the gate to pass a benchmark.
- Numeric verification requires worker review of exact digits. No algorithm independently knows the true measurement or guarantees recognition accuracy; 60 and 67 can both be valid measurements. A worker can still approve an incorrect record. Recheck with the worker; never infer a correction from history.
- Identity is transcript-based matching against synthetic seed records, not proof of a person's identity. Offline extraction transcript is model-produced and requires human review. Authentication, API simulation and cross-session trust are addressed in VS-28; clinical action-specific authorization and source-reviewed rules in VS-27; durable cross-process idempotency, transaction recovery and persistence in VS-30.
- Emergency ANM alerts still occur immediately after a verified patient's danger sign is captured, without a completed record or save. General urgent-care guidance must not wait for verification. Transport and other external actions remain simulated.
- Existing v0.1.0 source and live deployment are unchanged. No clinical certification or production safety guarantee is claimed.

## Validation

Deterministic tests exercise verified identities, conflicts, incomplete or altered read-backs, stale revisions, explicit and negative confirmation, partial transcripts, offline review, duplicate and concurrent writes, and the fake Gemini bridge. Actual CI and live results must be recorded separately for the exact candidate commit.
