# Demo-day runbook (VS-20, #21; VS-37)

The existing URL https://vaaniseva.cloud.run is the historical deployed prototype. Do not assume it runs the candidate. Use an explicitly approved isolated running build and check its commit, revision and image digest. Synthetic data only. No real government registration, dispatch or patient SMS.

## Before rehearsal

- Verify exact-commit CI and record its URL. Obtain separate approval before paid quick/full Live smoke; quick is not the strict gate.
- Obtain clinician review of safety wording and prototype risk rules. Do not describe 150/100 as severe-range BP.
- Use a fresh authenticated synthetic workspace, not a destructive reset of durable or production data. Ensure microphone access, stable connection and a hotspot. Check the selected model and exact build.
- Rehearse each flow independently, record timing and actual receipts; keep a locally accessible backup video. Do not claim a video exists until recorded and reviewed.
- If recording a person's voice, obtain consent and use approved private storage; no recordings, credentials or raw clinical data in Git. See BENCHMARK.md.

## Four-minute target script (rehearse; times are planned)

| Target time | Action | Expected evidence, not an observed outcome |
| --- | --- | --- |
| 0:00 | Explain duplicate documentation and the synthetic prototype | Clear scope; medical officers decide care |
| 0:20 | Open Hinglish live session; use moderate synthetic noise if validated | Native audio, live status and meters |
| 0:30 | "Priya Devi ka visit hai, MCP card 4471." Wait for verification. | Correct beneficiary and history |
| 0:45 | "Thirty weeks, BP one-forty by ninety, Hb seven point two, weight sixty kilo. Koi danger sign nahi." | Complete ANC draft; high risk from rules |
| 1:15 | Interrupt read-back: "Ruko, BP one-fifty by hundred tha." Request fresh complete read-back. | Playback interruption, changed revision and BP |
| 1:40 | Wait for complete exact read-back, check each value, say "haan save karo". | Local FHIR and one illustrative incentive; do not bypass if refused |
| 1:55 | Ask for PHC referral proposal today and mock referral notification. If demonstrating transport, say separate "confirm 102 transport" only after explicit prompt and check risk. | Proposed appointment, mock SMS/follow-up and simulated 102, no actual dispatch |
| 2:30 | Start separate Tanglish visit: "Lakshmi baby visit, MCP 7730. Ezhu naal, weight 2400 grams, temperature 36.9, paal nalla kudikkudhu. Vera danger signs illai." Wait for full read-back, say "aamaa save pannunga". | Separate newborn record, local FHIR |
| 3:10 | Demonstrate retained offline recording, reconnect, edit and explicit current-revision confirmation. | Show queued/review/saved states; no duplicate visit |
| 3:30 | Show ANM dashboard, actual measurements and limitations | Quote only verified exact-build evidence |

Rehearse emergency as a separate test: urgent clinical care must not wait for identity or save; verified danger signs produce an internal alert before save, transport still requires separate authorization. Do not describe emergency simulations as real dispatch. If a gate fails, record the failure and use an honest labelled deterministic demo or previously recorded evidence; never loosen clinical rules to make the demo pass.

## Historical evidence only

The historical full run [47654789965](https://github.com/kartik-batta/vaaniseva/actions/runs/47654789965) at 9cbe0a1e reported 5/5 typed, 4/5 clean TTS, 5/5 10 dB TTS tasks; 680 ms audio p50 at 10 dB; one barge-in case 398 ms. Browser smoke had about 1.7 s response start and ₹0.20 estimated partial-session usage. These five distinct tasks and synthetic speech are not the expanded human benchmark, not exact-candidate results, and not all-in cost per visit. Do not quote historical values as release performance.

## Failure and backup

If connectivity/model access fails, use hotspot or explain offline capture and show clearly labelled deterministic evidence. If correction/read-back fails, do not confirm; recheck the original values and identity. If a durable save outcome is unknown, reconcile the same note ID/revision; never create a replacement to retry. Use the approved rollback procedure only with release-owner approval.

Record the rehearsed exact-build demonstration (target 4 min, 1080p) with consented audio; store privately with retention limits and a SHA-256 reference in the release evidence. Verify playback offline. Video has not been recorded by this PR. No secret, access code, real patient or unsupported performance claim in the video.
