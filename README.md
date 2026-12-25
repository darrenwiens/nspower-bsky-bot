[![NS Power Bluesky DM Bot](https://github.com/darrenwiens/nspower-bsky-bot/actions/workflows/bot.yml/badge.svg?event=schedule)](https://github.com/darrenwiens/nspower-bsky-bot/actions/workflows/bot.yml)
# NS Power Outage Bluesky DM Bot

A privacy-first Bluesky bot that polls the [Nova Scotia Power Outage Map](https://outagemap.nspower.ca/external/default.html) every 10 minutes and sends **private Direct Message** alerts when an outage starts, changes (ETR, cause, crew status, customer count), or resolves at a user's watched location.

Designed to run for **$0/month on a public GitHub Actions repository** with **Fernet-encrypted state stored in a secret GitHub Gist** and **zero-PII workflow logs**.

---

## How Users Interact With It (via Bluesky DM)

- **Watch a location:** DM coordinates (`44.6488, -63.5752`) or paste a Google/Apple Maps link.
  - Optional fallback radius for pin-only outages: `44.6488, -63.5752 3km` (default `2km`, range `0.5–25km`).
- **Check right now:** DM `status`
- **Unsubscribe & delete coordinates:** DM `stop`
- **Help:** DM `help`

> The bot matches each watched pin against NS Power's decoded outage polygons (`geom.a`) first, then falls back to proximity distance against the outage pin/vertices (`geom.p`). Outages are declared resolved after **2 consecutive snapshots** without a match to avoid false alarms.

---

## Privacy & Security Design

1. **No public coordinates:** Everything happens over Bluesky DMs (`chat.bsky.convo`).
2. **Encrypted secret Gist:** `state.enc` is encrypted with AES-128-CBC + HMAC-SHA256 (`cryptography.fernet`) before being uploaded to a secret Gist. The Gist ID and encryption key live only in GitHub Actions Secrets.
3. **Zero-PII logs:** Because public repo Actions logs are publicly readable, the bot logs only aggregate counts (snapshot directory, outage count, DM counts, active watch count)—never handles, DIDs, conversation IDs, DM text, or coordinates.

---

## Setup Guide (Step by Step)

### 1. Configure Your Bot's Bluesky Account
1. In Bluesky, go to **Chat → Settings** and set **"Allow new messages from"** to **Everyone** so anyone can DM your bot.
2. Go to **Settings → Privacy and Security → App Passwords** and create a new App Password.
   - **Important:** Check **"Allow access to your direct messages"** when creating it. (You cannot enable DM access on an existing App Password after creation.)

### 2. Create a Secret GitHub Gist
1. Go to [https://gist.github.com/](https://gist.github.com/).
2. Create a **Secret Gist** with:
   - Filename: `state.enc`
   - Content: `{}`
3. Copy the **Gist ID** from the URL: `https://gist.github.com/<your-username>/<GIST_ID>`.

### 3. Create a GitHub Token for the Gist
1. Go to **GitHub → Settings → Developer settings → Personal access tokens**.
2. Create a token with **Gist** (`gists` read/write) permission only.
   *(Note: Classic PATs have a simple `gist` scope; Fine-grained PATs also support account-level Gist read/write.)*

### 4. Generate a Fernet Encryption Key
Run locally (requires `cryptography`):
```bash
python -m src.main --generate-key
```
Copy the printed base64 key. Keep a backup copy somewhere safe—if lost, the bot won't be able to decrypt existing watches.

### 5. Push to a **Public** GitHub Repository & Add Secrets
Standard Linux runners on GitHub Actions are **free and unlimited on public repositories** (private repos have a 2,000 min/month cap, which a 10-minute cron exceeds).

1. Create a new **public** repository on GitHub and push this folder to `main`.
2. In the repo, go to **Settings → Secrets and variables → Actions → New repository secret** and add all 5 secrets:
   - `BSKY_HANDLE` — e.g. `nspower-alerts.bsky.social`
   - `BSKY_APP_PASSWORD` — the DM-enabled App Password from Step 1
   - `STATE_GIST_ID` — the Gist ID from Step 2
   - `STATE_GIST_TOKEN` — the Gist PAT from Step 3
   - `STATE_ENCRYPTION_KEY` — the Fernet key from Step 4

### 6. Test It
1. Go to the **Actions** tab → **NS Power Bluesky DM Bot** → **Run workflow** (`workflow_dispatch`).
2. DM your bot account `help` or a Nova Scotia coordinate pair, trigger the workflow again (or wait for the next 10-minute cron tick), and confirm you get a DM reply.

---

## Operational Notes
- **60-day inactivity rule:** On public repos, GitHub automatically disables `on: schedule` workflows if there are no commits/activity on the repository for 60 days. Since state is stored in a Gist rather than committed to the repo, remember to push a small commit (or re-enable the workflow in the Actions tab) every couple of months if the repo is otherwise untouched.
- **Cron timing:** GitHub Actions scheduled workflows are best-effort and can experience 5–15 minutes of delay during peak load. The schedule (`3-59/10 * * * *`) is offset from the top of the hour to minimize queue delays.

---

## Running Tests Locally
```bash
python -m unittest discover -s tests -v
```
