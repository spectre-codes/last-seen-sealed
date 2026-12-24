# Pushing `last-seen-sealed` (and Switching From Local Timers to GitHub Actions)

Run these commands yourself when you are ready to publish to GitHub (`spectre-codes/last-seen-sealed`).

## 1. Stop the local seal timer BEFORE pushing (critical)

This guarantees the local laptop timer and GitHub Actions never both seal the same `05:17` / `17:17` UTC slot. (`seal.py` also enforces a 4-hour same-slot guard as a second safety check.)

```bash
systemctl --user disable --now last-seen-seal.timer last-seen-score.timer
systemctl --user list-timers --all "last-seen-*"
```

## 2. Optional: upgrade any pending OpenTimestamps proofs before pushing

If your Round 1 `.ots` proof has confirmed in a Bitcoin block (~1–2 hours after sealing), upgrade and commit it locally first:

```bash
cd ~/Projects/GenHacks/last-seen-sealed
.venv/bin/python3 scripts/timestamp_round.py --upgrade-only
if [ -n "$(git status --porcelain data/)" ]; then
  git add data/
  git commit -m "Upgrade confirmed OpenTimestamps proofs"
fi
```

## 3. Create the public GitHub repository and push `main`

Create an **empty public repository** named `last-seen-sealed` under `spectre-codes` (do not initialize README/LICENSE on GitHub — they are already committed locally).

### Option A: Using GitHub web UI + git over HTTPS or SSH

```bash
cd ~/Projects/GenHacks/last-seen-sealed
git remote add origin https://github.com/spectre-codes/last-seen-sealed.git
# (or: git remote add origin git@github.com:spectre-codes/last-seen-sealed.git)
git push -u origin main
```

### Option B: If you install and log into `gh` later

```bash
cd ~/Projects/GenHacks/last-seen-sealed
gh repo create spectre-codes/last-seen-sealed --public --source=. --remote=origin --push
```

## 4. Enable GitHub Actions & trigger the next GitHub-attested round (optional)

1. Open `https://github.com/spectre-codes/last-seen-sealed/actions`.
2. Ensure Actions are enabled and workflow read/write permissions are allowed (both `seal.yml` and `score.yml` declare explicit minimal permissions).
3. Wait for the next scheduled slot (`05:17` or `17:17` UTC) — or trigger **Seal 24h Buoy Predictions** manually once at least 4 hours have passed since the last sealed round:
   ```bash
   gh workflow run seal.yml --repo spectre-codes/last-seen-sealed
   ```
4. Note: Locally sealed rounds (like Round 1 `2026-12-24T19-47Z`) keep `attestation_url: null` and are verified via RFC 3161 (`openssl ts -verify`) and OpenTimestamps (`ots verify`). Rounds sealed by GitHub Actions will carry a non-null `attestation_url` verified via:
   ```bash
   gh attestation verify data/rounds/<round_id>.json --repo spectre-codes/last-seen-sealed
   ```

## 5. To re-enable local timers later (only if GitHub Actions workflows are disabled)

```bash
systemctl --user enable --now last-seen-seal.timer last-seen-score.timer
```
