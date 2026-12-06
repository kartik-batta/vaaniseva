# VS-27: clinical screening and action safeguards

Status: synthetic-data prototype only; clinician review and exact-commit Gemini Live acceptance pending. Related #39, #8, #11, #12, #13. No medical threshold was changed.

## Screening and provenance

The existing numerical thresholds and severity mappings in backend/app/rules.py are preserved as prototype-vs27-1. The original repository identifies MoHFW PMSMA high-risk pregnancy and Home-Based Newborn Care (HBNC) guidance as inspiration, not verified clause-level clinical evidence. A clinician must review each rule, units, severity, symptom combinations and actions against the current official guidance, record source edition/page/section, reviewer/date and approval before any real field use. In particular, verify severe BP and headache/visual symptom combinations, Hb, neonatal weight/temperature/respiratory rate and plausible measurement ranges. This PR does not certify them or make them clinical recommendations.

Every risk flag records rule basis and ruleset version; saved visit records the review status, screening status, unassessed fields and exact confirmed revision. FHIR screening Conditions remain provisional, not a diagnosis. Missing danger sign list is unknown and blocks routine save; [] means explicitly reported none, nonempty valid list means reported present. Invalid fields cannot be saved. Oedema and newborn respiratory rate can remain unassessed, are displayed as such and must not be represented as normal. A model may still misinterpret speech or fabricate a negative finding; human review is required. The ANM emergency alert is not gated by complete screening or save once verified identity and a danger sign are captured. A valid explicit emergency sign still raises an internal alert when another field in the same tool call is rejected as malformed; no malformed draft is saved.

## Action policy

- Referral: verified saved high/emergency visit only, known facility and urgency; emergency proposals cannot be delayed to within_24h. Actual appointment availability is unknown. The FHIR Appointment is proposed, never booked. The deterministic reason derives from risk flags. Duplicate proposals do not create a second appointment; different proposals require supervisor review.
- Transport: high/emergency flags and explicit completed user utterance (e.g. confirm 102 transport), independently bound to current draft revision and invalidated at end of turn, correction, interruption or reconnect. Save permission is not transport consent. The offline review-screen action requires the exact saved offline revision. One mock request per patient per router; no real dispatch. ServiceRequest is a draft proposal.
- Notification: saved verified visit; referral requires existing proposal; routine ANC reminder is not available for high/emergency or newborn visits. Known templates/languages only; no medication instructions. Communication is in preparation, no sent timestamp. Outbox explicitly mock and queued, follow-up simulated. Duplicate template calls do not send twice within the process.
- ANM escalation: urgent care guidance must not wait for identity or complete records; patient-specific alert requires verified identity. Alert is internal, not proof a clinician received or acknowledged it. The original automatic alert remains available before save and is not duplicated at save.
- Never claim a real booking, dispatch, delivery or clinical diagnosis. Actual integration, durable retries/receipts and independent provider authorization are VS-30/VS-34; authentication, simulator trust and role isolation are VS-28. This is not a production consent mechanism.

## Amendment design (not yet implemented)

Committed records remain immutable in the router. A correction requires a new supervisor-reviewed amendment linked to the original visit ID, encounter, bundle, confirmed revision, reason, author, timestamp, rule version and new confirmation. Preserve original versions; do not silently replace records or re-trigger incentives/actions. Use append-only provenance and explicit supersession; separate action reconciliation and clinician review are needed. Durable amendments and authorization require VS-28/30/31. Never claim amendment support until implemented and tested.

## Validation

Deterministic tests cover unknown versus reported none, malformed inputs, early alerts, explicit and stale transport authorization, role-independent offline revision binding, high-risk referral restrictions, notification prerequisites, duplicate actions and truthful FHIR states. Update benchmark tasks to explicitly report danger signs and repeat read-back after reconnect; previous TTS recordings/results are not equivalent to the revised protocol. Human recordings must use the current task script. No paid model run is implied by CI. The release owner must approve live evaluation; clinician review and human review remain acceptance blockers for #39.
