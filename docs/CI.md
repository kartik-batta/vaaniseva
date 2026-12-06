# Testing with the real Gemini API in GitHub Actions

The **Live integration (Gemini)** workflow runs VaaniSeva against the real Gemini Live API on a GitHub runner, so nobody needs a local setup or a key on their laptop.

## One-time setup (repository owner)

1. Open **Settings → Environments → New environment** and name it `gemini-live`.
2. In that environment, under **Environment secrets**, add `GEMINI_API_KEY` with your Gemini API key.
3. Recommended:
    - Under **Deployment branches**, allow `main` only.
    - Optionally add yourself as a **required reviewer**, so every run waits for your approval.
4. Recommended: **Settings → Code security**, turn on **Secret scanning** and **Push protection**.

Never paste the key into an issue, pull request, chat, commit or workflow file.

## Running it

- **Manually:** go to **Actions → Live integration (Gemini) → Run workflow**. Optional inputs:
    - `model`: skip the smoke test's choice
    - `suites`: any of `smoke,text,audio,scenarios`
    - `strict`: fail the job on any scenario miss
- **Automatically:** on every push to `main` that touches `backend/app/`, `eval/` or the workflow.

## What it checks

| Step | What it checks | Fails the job when |
| --- | --- | --- |
| Smoke test | Which Live models work with the key; first-audio latency (typed and spoken); phantom turns from noise alone | No model works |
| Tasks, typed | The 5 benchmark tasks as typed turns: slots, risk level, referral, and no save without confirmation | Success < 60%, or any unconfirmed save |
| Tasks, spoken (clean / 10 dB noise) | The same tasks as synthetic speech, streamed in real time | Clean success < 40%, or any unconfirmed save |
| Scenarios | Barge-in correction, emergency alert plus 102, offline voice note (draft then confirm), Tamil newborn visit | Any unconfirmed save (always); any scenario miss (only with `strict`) |

The test audio is **synthetic**: Gemini TTS if the key can use a TTS model, otherwise espeak-ng. The noise is generated pink noise with rumble and clatter. That makes these runs functional checks, **not benchmark results**. Benchmark claims need human recordings made in the app's Benchmark recorder tab.

Results appear in the run's **Summary** tab, as an artifact (`live-integration-results`, kept for 7 days), and in `eval/results/` inside the artifact.

## How the key is protected

- **Where it lives:** only in the `gemini-live` environment, so only this job can read it.
    - The workflow never runs on `pull_request` or `pull_request_target`, so forks and pull-request code never see it.
    - Branch rules on the environment limit it further.
- **Where it goes:** it is passed only to the steps that call Gemini, as an environment variable. It is never written to a file, `.env` or the artifact. GitHub masks it in logs.
- **Redaction in code:** the app and the scripts run every error message through `backend/app/security.py`, which removes the key's exact value, Google key-shaped tokens, OAuth tokens, private keys and `key=` URL parameters. It does this before anything is logged, sent to the browser or saved.
- **Scan before upload:** the job redacts all results and the server log, then scans them with `scripts/secret_guard.py`. If the scan finds anything, the job fails and the summary and artifact steps do not run. The scanner reports only file and line, never the value.
- **Least privilege:** the job token is read-only, checkout does not keep git credentials, and the job uses only official `actions/*` actions. User inputs reach scripts through environment variables, not inline expressions, which prevents script injection.
- **Regular CI:** the normal CI also runs `secret_guard.py scan --tracked` on every pull request, so a committed key fails the build.
