# Pushing `last-seen-sealed` Tonight (and Switching From Local Timers to GitHub Actions)

Run these commands yourself once you are ready to publish `spectre-codes/last-seen-sealed` (one push). No agent has pushed anything or logged into GitHub.

## Sealed rounds ready in `main`

| Round ID | Sealed (UTC) | Buoys | `t_target` window (UTC) | Predictors | Proofs | SHA-256 |
|---|---|---:|---|---|---|---|
| `2026-12-24T19-47Z` | `2026-12-24T19:47:31Z` | 105 (1 scored) | `2026-12-25T15:00Z` .. `17:30Z` | app + `plain_current`, `part_way_75` | RFC 3161 verified, OTS Bitcoin confirmed | `8bb436fd12baa129d775371db85a60e1ab298bbff743f7606544c8d080be76d4` |
| `2026-12-25T17-17Z` | `2026-12-25T17:17:30Z` | 92 | `2026-12-26T14:00Z` .. `16:00Z` | app + `plain_current`, `part_way_75` | RFC 3161 verified, OTS Bitcoin confirmed | `bd69c7e4770b36bb5d5c6919301e61f2dc84d05eef3c88420f95b7190028d3b2` |
| `2026-12-25T18-56Z` | `2026-12-25T18:56:21Z` | 105 | `2026-12-26T15:00Z` .. `17:04Z` | app + `plain_current`, `part_way_75`, **`next-method-1`** | RFC 3161 verified, OTS submitted (pending block) | `0bc0a68d861630c7e83198507a04960487d67a653ec893e8558191d01cc0d479` |

Raw Open-Meteo wind forecast responses for Round 3 are saved in `data/rounds/2026-12-25T18-56Z/wind_raw.json`.

---

## 1. Stop the local timers BEFORE pushing (critical)

This prevents the local laptop timers and GitHub Actions from racing on the same `05:17` / `17:17` UTC seal slot or `*/3:47` score slot. (`seal.py` also enforces a 4-hour same-slot guard.)

```bash
systemctl --user disable --now last-seen-seal.timer last-seen-score.timer
systemctl --user list-timers --all "last-seen-*"
```

## 2. Optional: upgrade Round 3's OpenTimestamps proof before pushing

Round 1 and Round 2 `.ots` proofs are already Bitcoin-confirmed. If at least ~1 hour has passed since `18:57 UTC`, you can upgrade Round 3's `.ots` proof locally before pushing:

```bash
cd ~/Projects/GenHacks/last-seen-sealed
.venv/bin/python3 scripts/timestamp_round.py --upgrade-only
if [ -n "$(git status --porcelain data/)" ]; then
  git add data/
  git commit -m "Upgrade confirmed OpenTimestamps proofs"
fi
```

## 3. Create the public GitHub repository and push `main`

Create an **empty public repository** named `last-seen-sealed` under `spectre-codes` on https://github.com/new (do **not** initialize README, LICENSE, or `.gitignore` on GitHub — they are already committed locally).

### Option A: HTTPS or SSH push (with fine-grained PAT)

Use a fine-grained Personal Access Token scoped to `spectre-codes/last-seen-sealed` with permissions **Contents: read and write** and **Workflows: read and write**:

```bash
cd ~/Projects/GenHacks/last-seen-sealed
git remote add origin https://github.com/spectre-codes/last-seen-sealed.git
# (or: git remote add origin git@github.com:spectre-codes/last-seen-sealed.git)
git push -u origin main
```

If rejected because commits already exist on the remote, stop — do not use `--force`.

### Option B: If you use `gh` CLI

```bash
cd ~/Projects/GenHacks/last-seen-sealed
gh repo create spectre-codes/last-seen-sealed --public --source=. --remote=origin --push
```

## 4. Enable GitHub Actions & verify proofs / attestations

1. Open `https://github.com/spectre-codes/last-seen-sealed/actions` and ensure Actions are enabled (both `seal.yml` and `score.yml` declare explicit minimal permissions; `seal.yml` now seals both the app predictor and `next-method-1` in every future round).
2. Check that the public index is live for the app's `#/sealed` page:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/spectre-codes/last-seen-sealed/main/data/index.json | head -n 40
   ```
3. Verify the local cryptographic timestamps on Rounds 1–3 (locally sealed rounds keep `attestation_url: null` and are verified via RFC 3161 + OpenTimestamps):
   ```bash
   cd ~/Projects/GenHacks/last-seen-sealed
   openssl ts -verify -data data/rounds/2026-12-25T18-56Z.json \
     -in data/rounds/2026-12-25T18-56Z.json.tsr \
     -CAfile certs/freetsa/cacert.pem -untrusted certs/freetsa/tsa.crt
   .venv/bin/ots verify data/rounds/2026-12-24T19-47Z.json.ots
   .venv/bin/ots verify data/rounds/2026-12-25T17-17Z.json.ots
   ```
4. Once GitHub Actions seals a round on GitHub (`05:17` / `17:17` UTC, or manually via `gh workflow run seal.yml --repo spectre-codes/last-seen-sealed` once at least 4 hours have passed since `18:56 UTC`), that round carries a Sigstore/GitHub attestation (`attestation_url`) verified via:
   ```bash
   gh attestation verify data/rounds/<round_id>.json --repo spectre-codes/last-seen-sealed
   ```

## 5. To re-enable local timers later (only if GitHub Actions workflows are disabled)

```bash
systemctl --user enable --now last-seen-seal.timer last-seen-score.timer
```
