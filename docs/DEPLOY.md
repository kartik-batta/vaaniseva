# Deploy and record without a local setup

Everything here happens in a browser: Google Cloud Shell, GitHub, and the deployed app.

## 1. One-time Google Cloud setup (about 5 minutes)

1. Open [Google Cloud Shell](https://shell.cloud.google.com). It has `gcloud` installed and is already signed in.
2. On GitHub, open `deploy/setup_github_deploy.sh` and copy its contents.
3. In Cloud Shell, run `nano setup.sh`, paste, and save (Ctrl+O, Enter, Ctrl+X).
4. Run `bash setup.sh <your-project-id>`.
    - When asked, paste your Gemini API key. The input is hidden, and the key goes straight into Secret Manager.
    - Note the **team access code** it prints. That code is what protects the deployed app.
5. In GitHub, add the four values it prints, `GCP_PROJECT`, `GCP_REGION`, `GCP_DEPLOY_SA` and `GCP_WIF_PROVIDER`, as variables of the `production` environment (**Settings → Environments → production**). Repository variables also work. They are identifiers, not secrets.

**What the setup does, and why it is safe**

- **No keys.** It creates no service-account key. GitHub proves its identity with a short-lived OIDC token, which Google accepts only for this repository's `main` branch (Workload Identity Federation).
- **Narrow deployer.** The deployer account can only build and deploy Cloud Run services and act as the Cloud Run runtime account.
- **Secrets stay in Secret Manager.** The Gemini key and the access code live there, and only the running service can read them.

## 2. Deploy

Go to **Actions → Deploy to Cloud Run → Run workflow** on `main`.

- **Inputs:** `public` (default yes, still behind the access code) and `model` (default `gemini-3.8-live`).
- **Result:** the run summary shows the URL. It checks both the Cloud Run URL and the custom domain **https://vaaniseva.cloud.run** (set another with an `APP_URL` variable), and confirms that each refuses API requests without the access code.
- **Opening the app:** enter the access code once in the browser; it is remembered on that device.

**Cost.** The service keeps one instance always on, which bills continuously. After demo day, delete it from Cloud Shell:

```
gcloud run services delete vaaniseva --region asia-south1
```

**If something fails**

| Symptom | Fix |
| --- | --- |
| `allUsers` policy refused | Your organisation blocks public services. Re-run with `public` off, then open the app with `gcloud run services proxy vaaniseva --region asia-south1` in Cloud Shell and **Web preview** on port 8080. |
| `Secret …/gemini-api-key/versions/latest was not found` | The secret is missing or empty. In Cloud Shell, run `read -rs v; printf '%s' "$v" \| gcloud secrets versions add gemini-api-key --data-file=-` and paste the key; if it does not exist yet, use `gcloud secrets create gemini-api-key --replication-policy=user-managed --locations=asia-south1 --data-file=-` instead. |
| First build fails with a permission error | Grant the Compute Engine default service account the **Cloud Run Builder** role in IAM. |

## 3. Record the human-voice benchmark (#18)

1. Open the deployed app → **Benchmark recorder**.
2. Set your speaker ID (for example `spk-kartik`), tick the consent box, and record all 18 lines in a quiet room.
3. Click **Download my recordings (.zip)** and unzip it. You get a folder named after your speaker ID.
4. Stage the downloaded folder in approved access-controlled private storage outside Git.
5. Follow the private benchmark runner instructions in `docs/BENCHMARK.md`.
6. After it is merged, the **Live integration** workflow benchmarks every speaker folder, clean and at 10 dB noise. Results appear as `ci-human-<speaker>-clean` and `ci-human-<speaker>-snr10` in the run summary.

Recordings on the deployed app are temporary (the instance's memory), so download them before redeploying. Never commit these recordings to Git; remove private exports on withdrawal or expiry.

VS-31 replaces CREATE_FHIR_STORE with a separate approved provisioning script and explicit runtime settings for an existing store. Keep local by default. For the candidate configuration and dedicated service-account permissions see CLOUD_FHIR.md; no cloud provisioning is performed by normal CI.


**VS-32 recording policy supersedes earlier instructions:** do not commit human recordings or export ZIPs to Git, even a private repository. Use approved private staging, assigned pseudonymous speaker slots, current consent and 30-day maximum retention. See docs/BENCHMARK.md. Hosted strict evaluation is blocked before model calls until a private recording runner is approved. Quick/full retain the five-task smoke dataset.

VS-34: SMS connectivity tests are disabled by default. Only configure the dedicated test gateway after approval in an isolated durable workspace; see docs/EXTERNAL_ACTIONS.md. Never set credentials in Git or send patient data.
