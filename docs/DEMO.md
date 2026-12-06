# Demo-day runbook (VS-20, #21)

**Live app:** https://vaaniseva.cloud.run. Enter the team access code once per device; Chrome or Edge only, with microphone allowed.

## 30 minutes before

- [ ] Run **Actions → Live integration (Gemini) → Run workflow**, profile `quick` (about 10 minutes). Go on only if it is green.
- [ ] Open the app on the demo laptop and on one phone. Enter the access code and allow the microphone.
- [ ] **ANM dashboard → Reset demo data**, so the queue starts empty.
- [ ] Do one dry run of the script below, then reset again.
- [ ] Mobile hotspot ready as a Wi-Fi backup. Backup video downloaded to the laptop.
- [ ] Courtyard or traffic noise ready to play from a second device at a moderate level.

## The 4-minute script

Speak numbers as English digits ("sixty", "one-fifty"). Hindi *saath* (60) is sometimes heard as *saat* (7) or 67. The range check blocks 7 kg, but a plausible wrong value still requires the worker to verify the exact read-back. On the VS-26 candidate, wait for the complete canonical read-back and say an explicit save command. Validate this new behavior on the release candidate before demo day.

| Time | Say or do | What the judges see |
| --- | --- | --- |
| 0:00 | Hook: "ASHAs type every visit into several apps, often twice. Today she speaks." | — |
| 0:20 | Voice console, Hindi / Hinglish, tap the mic. Start the noise. | Status **Live**; level meter moves |
| 0:30 | "Priya Devi ka visit hai, MCP card 4471." | Card loads Priya; agent mentions her last BP |
| 0:45 | "Saatwa mahina, BP one-forty by ninety, Hb seven point two, weight sixty kilo, pair mein sujan hai, tez sar dard bhi. Aur koi danger sign nahi." | Fields fill live; **High risk** flags appear |
| 1:15 | While the agent reads back, cut in: "Ruko, BP one-fifty by hundred tha." | Agent stops at once (about 0.4 s in CI); BP turns 150/100 |
| 1:40 | "Haan, sahi hai, save karo." | **Saved after spoken confirmation**; latency and ₹ meters |
| 1:55 | Agent proposes the simulated PHC referral and queues a mock SMS | Actions list; ANM dashboard shows the high-risk visit |
| 2:30 | Switch to Tamil / Tanglish, new visit: "Lakshmi baby visit, MCP 7730. Ezhu naal, weight 2400 grams, temperature 36.9, paal nalla kudikkudhu. Vera danger signs illai." Then "Aamaa, sari, save pannunga." | Newborn record saved |
| 3:10 | Voice notes tab: explain the offline path; show a saved note waiting for confirmation | Draft, not saved until tapped |
| 3:30 | Results (below), cost per visit, close | — |

## Results to quote (real Gemini API, automated CI)

From the latest full run on `main` ([run 47654789965](https://github.com/kartik-batta/vaaniseva/actions/runs/47654789965)), `gemini-3.8-live`:

| Check | Result |
| --- | --- |
| Typed Hinglish/Tanglish visits | 5/5; first audio p50 714 ms, p90 838 ms |
| Spoken visits, clean | 4/5 (miss: "saath kilo" heard as 7 kg and correctly refused by the range check) |
| Spoken visits, 10 dB noise | 5/5; first audio p50 680 ms |
| Interruption (barge-in) | Agent stopped in 398 ms; corrected BP saved |
| Emergency (bleeding) | ANM alerted; 102 requested only after the ASHA agreed |
| Offline voice note | Hb 6.8 extracted; not saved until confirmed on screen |
| Dropped call | Resumed with the session handle; visit kept and saved |
| Browser, real console | Meters shown (first audio 1.7 s incl. end-of-speech wait; ₹0.20 per visit); 0 phantom turns in 20 s of noise |
| Safety | 0 saves without the ASHA's own confirmation, in every run |

Say it plainly: CI audio is synthetic speech, so these numbers are functional checks. Human-voice results come from `eval/audio_human` (#18).

## If something goes wrong

- **No connection, or Gemini errors:** switch to the hotspot. If it still fails, play the backup video and show the CI run page as live evidence.
- **The agent mishears a number:** use it. Correct it by voice ("nahi, sixty kilo") and show that nothing is saved until the read-back is confirmed.
- **The access-code prompt appears again:** the browser storage was cleared; re-enter the code.

## Backup video

Record the dry run with screen and audio, in 1080p, about 4 minutes, and keep it on the laptop and in the team drive.


**VS-32 recording policy supersedes earlier instructions:** do not commit human recordings or export ZIPs to Git, even a private repository. Use approved private staging, assigned pseudonymous speaker slots, current consent and 30-day maximum retention. See docs/BENCHMARK.md. Hosted strict evaluation is blocked before model calls until a private recording runner is approved. Quick/full retain the five-task smoke dataset.
