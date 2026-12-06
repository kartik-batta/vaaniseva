# VS-34 — External actions and receipt verification

Status: candidate implementation, no actual provider requests or delivery evidence. The existing voice agent continues to create local simulated actions only. Synthetic patient data exclusively; never send a synthetic seed phone number to a provider.

## Workflow and scope

Existing register, referral, 102, SMS and voice follow-up entries stay mock. New entries carry source visit, revision, owner and simulated flag; older snapshots are not silently granted new authorization. Referral proposals include a fixed fixture lookup (PHC test slot available, CHC test slot unavailable, district hospital unknown). The fixture is not live facility inventory and never confirms a booking; emergency care must not wait. The appointment remains proposed even when the fixture says available.

A distinct test SMS intent can be proposed from a committed, revision-bound mock SMS. Only a scoped durable admin workspace can initiate this operation. The destination is the single configured consenting test recipient, never the mock patient phone. The provider payload is a fixed generic connectivity message plus random action ID; no patient name, clinical information, visit or workspace identifier is sent. The dashboard masks the recipient and requires explicit attestation of permission. Authorization is bound to revision and destination fingerprint and expires after 15 minutes if not submitted. This attestation is not clinical consent or independently verified recipient identity.

States: proposed -> authorized -> queued -> confirmed or failed. Queue state is durably committed before any POST. POST acknowledgement gives a receipt SID and provider status, not delivery. An authenticated GET with matching account, sender, recipient, body and SID must report delivered before confirmed. Failed/undelivered/canceled are terminal. A missing SID or unknown submission outcome stays queued/unverified; never resend automatically. Examine provider logs under authorized access. No automatic unknown-outcome resolution or user-provided SID injection. Test credentials that simulate sends do not establish carrier delivery; use an approved live account and test recipient only for actual verification. A confirmed state means provider-reported delivery, not a guarantee the recipient read the message.

Network calls stay outside CAS. Each action state and audit entry is committed together. A stale worker fails its version check before sending. If the result is lost, an already queued action without a SID cannot issue another POST. A known SID supports bounded manual GET retries with durable exponential backoff (2–256 seconds, up to 20 checks). The shared workspace operation lock prevents competing local changes while awaiting the provider. There is no automatic worker or Pub/Sub delivery in this candidate: manual bounded processing avoids autonomous side effects and preserves the existing single-worker workspace design. Future Pub/Sub should carry only an opaque action ID, revalidate authorization, use CAS and acknowledge after recording the result; never treat redelivery as permission to resend. Cross-process recovery remains subject to Firestore validation.

## Follow-up and incentive

Supervisor can record one enumerated demo follow-up outcome, linked to the original committed revision and owner. It is a manual report, not a completed voice call, verified attendance or health outcome. Repeated identical reports are idempotent, conflicting reports require a separate amendment. Mock follow-up schedule remains illustrative, no auto-dialing.

One illustrative incentive per eligible committed ANC/HBNC visit, matching ASHA owner, visit type and revision. Amounts Rs 300/250 are prototype constants, not government rates or payment eligibility. No duplicate accrual on retry, no payment. Grader checks exact amount, owner, revision and mock status; historical entries lacking provenance cannot pass the new strict check. Eligibility does not verify real-world service delivery or official scheme conditions.

## Opt-in configuration and acceptance (not executed)

Keep TEST_SMS_ENABLED=false by default. For an isolated non-production deployment only, configure TEST_SMS_ACCOUNT (dedicated account SID), TEST_SMS_TOKEN (Secret Manager injected), TEST_SMS_SENDER (approved sender), TEST_SMS_RECIPIENT (one consenting operator-owned E.164 phone). No request body permits recipient, sender or arbitrary message text. Require STATE_BACKEND=firestore and admin access code. Configure runtime secrets through approved release-owner procedure; normal deploy script does not provision these secrets. Verify billing, sender eligibility, country-specific messaging requirements and recipient permission before enabling. Use the least privileged dedicated provider identity available for the message create/fetch contract; current HTTP adapter authenticates with account SID/token, so isolate the account and rotate credentials. Never store token in Git, logs or receipts. Disable gateway after testing.

On an approved running build, save a synthetic visit, queue a mock notification, switch to admin, propose and authorize the generic test, then deliberately press send once. Record the provider acknowledgement and authenticated GET delivery status; verify the recipient's own device separately. Restart/reopen and check the same SID, no duplicate POST; simulate lost acknowledgement only against a fake gateway, not a paid test. Verify wrong-role and workspace rejection. Exercise fixture facility availability and mock follow-up outcome, confirm incentive owner and exact amount. Keep #46 open until acceptance. No real ambulance/government integration or automatic delivery worker.

References:
- https://www.twilio.com/docs/messaging/api/message-resource
- https://www.twilio.com/docs/iam/test-credentials
- https://www.twilio.com/docs/messaging/guides/outbound-message-logging
