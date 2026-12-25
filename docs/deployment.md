# Deployment

Operational runbook for running TunaTale somewhere other than the author's
laptop. Built incrementally alongside the `Deploy` epic; sections appear as the
corresponding work lands.

Provisioning the host is written and was executed end to end on 2026-09-11.
Caddy/TLS, image delivery, data migration and cutover are not written yet.
Account management and backups apply to the laptop today as well.

## Provisioning the host — GCP e2-micro

What this produces: one e2-micro VM in an Always Free region with a 30 GB
standard disk, Docker, 2 GiB swap, unattended security upgrades with automatic
reboots, and ports 80/443 open for Caddy. Admin access goes over Tailscale, with
Google's IAP tunnel as the break-glass path. **Port 22 never faces the
internet, not even during bootstrap.**

Every command below was run on 2026-09-11 against a fresh project, and every
timing is from that run. Everything after step 3 is plain Ubuntu 24.04 and
applies unchanged to the Hetzner CX23 fallback.

⚠️ **This repo is public.** This section carries procedure only. The project
ID, the external IP, the tailnet name and the OS Login username are recorded in
the private tasks repo (`tunatale-zp9`), not here.

```bash
PROJECT=<project id>
REGION=us-east1        # us-west1 / us-central1 / us-east1 — NO other region is free
ZONE=${REGION}-b
```

### What is free and what is not — read off the billing catalog

The free-tier page and the VPC pricing page disagree with each other, so this
table comes from the source billing actually applies: the Cloud Billing Catalog
(`GET cloudbilling.googleapis.com/v1/services/6F81-5844-456A/skus`, read
2026-09-11). Re-read it rather than trusting the table if a bill ever surprises
you.

| Resource | Free | Then | SKU |
|---|---|---|---|
| e2-micro, non-preemptible | every hour of the month, **only** in us-west1/us-central1/us-east1 | E2 core/RAM rates | free-tier program |
| Standard PD (`pd-standard`) | 30 GiB-month | $0.04/GiB-mo | `D973-5D65-BAB2` |
| Balanced PD (`pd-balanced`) — **the console default** | **none** | $0.10/GiB-mo | `6AE1-525F-8B80` |
| External IPv4 in use on a VM, static or ephemeral | **720 h/month** per billing account | $0.005/h | `C054-7F72-A02E` |
| Static IPv4 reserved but *unattached* | 1 h/month | $0.01/h | `66A2-68EA-56BE` |
| Internet egress, **Standard** network tier | **200 GiB/month** | $0.085/GiB | `8312-AAA7-AE05` (us-east1) |
| Internet egress, Premium tier — **the project default** | 1 GiB/month | $0.12/GiB | `F274-1692-F213` |
| Disk snapshots, custom images | none | $0.05/GiB-mo | `817F-F5A3-514E`, `DAA2-253C-6680` |

Three consequences, all applied below:

1. **Use the Standard network tier.** It moves the egress allowance from 1 GiB
   to 200 GiB a month. The design docs budgeted 1 GB/month against a measured
   ~0.4 GB baseline. On Standard tier, egress stops being a cost question at all.
2. **Name `pd-standard` explicitly.** The default disk type bills from the first
   gigabyte, and nothing warns you.
3. **The IP is free for 720 hours, and a 31-day month has 744.** The expected
   bill is therefore **$0.12 in each 31-day month** (24 h × $0.005) and $0
   otherwise. That is below the $1 budget's first alert ($0.50), so it shows on
   the invoice and never in an email. The VPC pricing page says the IP free tier
   is "one hour per month", which contradicts the catalog. The first 31-day
   month (October 2026) settles which one billing applies.

A static IP attached to the VM (running *or stopped*) costs nothing beyond that
720-hour pool. It only bills at the higher rate once it is detached, or once
the VM is deleted and the address is left reserved. A second VM, a second IP or
a second disk draws from the same per-account pools, so none of them is free.

⚠️ The project may be shared with unrelated tooling. Never disable an API,
delete an OAuth client or edit the consent screen as part of this runbook. And
do **not** `gcloud config set billing/quota_project`: it reroutes every call's
quota and IAM calls then fail with `SERVICE_DISABLED`.

### 1. Enable Compute Engine — ~70 s, first time only

```bash
gcloud services enable compute.googleapis.com --project=$PROJECT
```

This creates the auto-mode `default` VPC with four firewall rules, **two of
which open SSH (22) and RDP (3389) to `0.0.0.0/0`**.

**Verify:** `gcloud compute firewall-rules list --project=$PROJECT` shows
`default-allow-{icmp,internal,rdp,ssh}`.

### 2. Firewall — before the VM exists

```bash
gcloud compute firewall-rules delete default-allow-ssh default-allow-rdp --project=$PROJECT --quiet
gcloud compute firewall-rules create tunatale-allow-iap-ssh --project=$PROJECT \
  --network=default --direction=INGRESS --action=ALLOW --rules=tcp:22 \
  --source-ranges=35.235.240.0/20 --target-tags=tunatale
gcloud compute firewall-rules create tunatale-allow-web --project=$PROJECT \
  --network=default --direction=INGRESS --action=ALLOW --rules=tcp:80,tcp:443 \
  --source-ranges=0.0.0.0/0 --target-tags=tunatale
gcloud compute firewall-rules create tunatale-allow-tailscale --project=$PROJECT \
  --network=default --direction=INGRESS --action=ALLOW --rules=udp:41641 \
  --source-ranges=0.0.0.0/0 --target-tags=tunatale
```

- `35.235.240.0/20` is Google's IAP TCP-forwarding range. It is the only source
  allowed to reach port 22.
- `udp:41641` lets Tailscale connect directly instead of relaying through a DERP
  server. WireGuard drops unauthenticated packets, so this exposes nothing.
- GCP's firewall filters only the VM's external interface. Traffic arriving
  inside Tailscale's tunnel is not subject to it, which is why SSH over the
  tailnet needs no rule.

**Verify:** the list shows exactly five rules, and none pairs `tcp:22` with
`0.0.0.0/0`.

### 3. Reserve the IP and create the VM — ~15 s

```bash
gcloud compute addresses create tunatale-ip --project=$PROJECT \
  --region=$REGION --network-tier=STANDARD
gcloud compute instances create tunatale --project=$PROJECT --zone=$ZONE \
  --machine-type=e2-micro \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=30GB --boot-disk-type=pd-standard \
  --network-tier=STANDARD --address=tunatale-ip --tags=tunatale \
  --no-service-account --no-scopes \
  --deletion-protection \
  --metadata=enable-oslogin=TRUE
```

- The image family is `ubuntu-2404-lts-amd64` from `ubuntu-os-cloud`, not an
  `ubuntu-pro` image, which carries a license fee.
- `--no-service-account --no-scopes`: the VM holds no Google credentials.
  Nothing on it needs any, because the Azure/Groq/B2 keys arrive in the app's
  env file.
- `--deletion-protection`: the data lives on the boot disk, and the disk is
  deleted with the VM.
- Two warnings are expected and harmless: "disk size under 200GB" (performance)
  and "larger than image size". The root filesystem grows itself to 29 G on
  first boot.

**Verify.** The value that matters is the one the API reports, not the flag
you typed:

```bash
gcloud compute instances describe tunatale --project=$PROJECT --zone=$ZONE --format=json \
  | jq '{mt: (.machineType|split("/")[-1]), tier: .networkInterfaces[0].accessConfigs[0].networkTier,
         sa: .serviceAccounts, del: .deletionProtection, model: .scheduling.provisioningModel}'
gcloud compute disks list --project=$PROJECT --format='table(name,type.basename(),sizeGb)'
gcloud compute addresses list --project=$PROJECT --format='table(name,networkTier,status)'
```

Expected: `e2-micro`, `STANDARD`, `null`, `true`, `STANDARD`; disk
`pd-standard 30`; address `STANDARD IN_USE`.

### 4. First login through IAP — the break-glass path

```bash
gcloud compute ssh tunatale --project=$PROJECT --zone=$ZONE --tunnel-through-iap
```

The first run generates `~/.ssh/google_compute_engine`. OS Login maps your
Google account to a POSIX user, and a project owner gets passwordless sudo. The
IAP API did **not** need to be enabled for this to work. Keep this path
working: it is how you get in if Tailscale breaks.

**Verify:** `sudo -n true` succeeds on the box, and a direct connection from
outside does not: `nc -v -z -G 5 <ip> 22` must report `Operation timed out`,
not `Connection refused`. *Refused* means a packet reached the host. Without
`-v`, `nc` prints nothing on failure and the two cases look identical.

The image already ships `PasswordAuthentication no`, unattended-upgrades
enabled and active, `ufw` inactive and `iptables -P INPUT ACCEPT`. Unlike
Oracle's Ubuntu images, **there is no host firewall to open**: GCP's VPC
firewall is the whole perimeter. Remember that for anything Docker publishes.

### 5. Base hardening — swap, sshd, reboots, trim

Save as `base.sh` and run it with
`gcloud compute ssh tunatale --project=$PROJECT --zone=$ZONE --tunnel-through-iap --command='sudo bash -s' < base.sh`.
It is idempotent.

```bash
#!/bin/bash
set -euo pipefail

# 2 GiB swap: 953 MB RAM, ~345 MB of it used at idle before anything is installed.
if ! swapon --show=NAME --noheadings | grep -qx /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
fi
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab

# Swap the idle app out less. At the default of 60 the kernel had 191 MB of it in swap with
# 561 MB available, and the first open after a quiet hour waited while it was read back.
# This stops idle swapping only: a job that needs the memory (probably Ubuntu's daily package
# job, 2026-12-23) still pushes about 190 MB out, and it stays out. Untried next step:
# mem_reservation on the api service.
echo 'vm.swappiness = 10' > /etc/sysctl.d/99-tunatale-swap.conf
sysctl -p /etc/sysctl.d/99-tunatale-swap.conf

# The image ships PermitRootLogin without-password.
cat > /etc/ssh/sshd_config.d/60-tunatale.conf <<'EOF'
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
EOF
sshd -t && systemctl reload ssh

# Let unattended-upgrades reboot for kernel updates. 08:00 UTC = 03:00-04:00 US Eastern.
cat > /etc/apt/apt.conf.d/52tunatale-auto-reboot <<'EOF'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "08:00";
EOF

# With no service account the OS Config agent cannot reach its API, and one PD
# needs no multipath. google-guest-agent STAYS: OS Login depends on it.
systemctl disable --now google-osconfig-agent.service 2>/dev/null || true
systemctl disable --now multipathd.service multipathd.socket 2>/dev/null || true
```

The trim bought **27 MB** (343 → 316 MB used). That is less than the agents'
combined RSS suggested, so do not expect more from removing further agents.

**Verify:**
`swapon --show` lists a 2G `/swapfile`;
`cat /proc/sys/vm/swappiness` prints 10;
`sudo sshd -T | grep -E '^(permitrootlogin|passwordauthentication) '` prints `no` for both;
`apt-config dump | grep Automatic-Reboot` prints `"true"` and `"08:00"`.

### 6. Docker — ~2 min

Use Docker's own apt repo: Ubuntu's `docker.io` package ships no Compose v2
plugin. Save as `docker.sh` and run it the same way:

```bash
#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -qq
apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
# json-file never rotates; the data shares this 30 GB disk.
cat > /etc/docker/daemon.json <<'EOF'
{ "log-driver": "local", "log-opts": { "max-size": "10m", "max-file": "3" } }
EOF
systemctl enable --now docker containerd && systemctl restart docker
```

**Verify:** `sudo docker run --rm hello-world` prints `Hello from Docker!`, and
`sudo docker info --format '{{.LoggingDriver}}'` prints `local` (`sudo` because
the OS Login user is not in the `docker` group). On 2026-09-11 this
installed Docker 29.8.0 and Compose v5.5.1.

### 7. Tailscale — the day-to-day admin path

```bash
curl -fsSL https://tailscale.com/install.sh | sudo sh
sudo tailscale up --hostname=tunatale     # prints a login URL; approve it in a browser
```

Then, in the Tailscale admin console, **disable key expiry for this machine**
(Machines → the box → ⋯ → Disable key expiry). A new node's key expires after
about 180 days, and a server that silently drops off the tailnet is the failure
this whole path exists to prevent.

This is plain OpenSSH over the tailnet, with the same OS Login key. Tailscale
SSH (`--ssh`) is deliberately not enabled, so no tailnet ACL decides who gets a
shell.

**Verify, from the laptop:**

```bash
tailscale ping tunatale        # want "via <public-ip>:41641" (direct), not "via DERP"
tailscale status --json | jq '.Peer[] | select(.HostName=="tunatale") | .KeyExpiry'   # want null
OSLOGIN_USER=$(gcloud compute os-login describe-profile --format='value(posixAccounts[0].username)')
ssh -i ~/.ssh/google_compute_engine $OSLOGIN_USER@tunatale 'sudo -n true && echo ok'
```

### 8. Reboot drill — does it come back without you?

```bash
ssh -i ~/.ssh/google_compute_engine $OSLOGIN_USER@tunatale 'uptime -s; sudo systemctl reboot'
# then poll until `uptime -s` prints a NEW boot time
```

Measured 2026-09-11: reboot ordered at :53:48, journal stopped at :54:24 (a
**36 s** shutdown), kernel up at :54:41, SSH over the tailnet answering by
~:55:00. That is **~75 s from reboot to reachable**, with Docker, tailscaled
and swap all back on their own.

⚠️ **Poll on the boot time, not on SSH answering.** `systemctl reboot` returns
before shutdown begins, and sshd kept answering for about 35 s afterwards. The
first attempt at this drill "recovered in 6 s" because it never rebooted.
`uptime` saying 19 minutes was what exposed it.

### State after this section, and what it does not do

After all of the above, the box idles at **~350 MB used / ~600 MB available**
of 953 MB, with no app running. The findings doc budgets 160–250 MB for the
app plus the Anki sync driver.

Ports 80/443 answer `Connection refused`: the perimeter is open and nothing is
listening yet. Everything that listens is later work:

- Caddy, TLS and the domain — `tunatale-1oq` (P2.2)
- image delivery and `deploy.sh` — `tunatale-pse` (P2.3)
- data migration — `tunatale-lbf` (P2.4)

**Rebuild time.** The machine steps of this section total about 5 minutes. The
2026-09-11 run took 24 minutes of wall clock, including one browser approval and
the investigation. A full RTO also needs the data restore onto a different
machine (`tunatale-kbb.6`), which has not been performed yet. Until it has, the
honest RTO is unmeasured.

## Shipping an image

Production runs a **tagged image that a human chose**, never `git pull` of
main. The commit gate is local and nothing on the box re-runs `./test.sh`, so
the image is not evidence the code is good — **CI is**. Build a SHA that CI has
already gone green on.

CI runs the backend tests on arm64 and the box is x64, so `deploy.yml` first runs the
full backend suite on x64 (its `suite` job). A red suite means no image. Allow about 5
minutes for it, and 4 to 6 more when the pinned ffmpeg has to be compiled again.

### Build

`.github/workflows/deploy.yml`, dispatched by hand (or by pushing a `v*` tag):

```bash
gh workflow run deploy-images                # this branch's head
gh workflow run deploy-images -f ref=<sha>   # a specific commit
```

It pushes two images to GHCR, both tagged with the **full commit SHA**:
`tunatale-api` (uvicorn; `init` reuses it with another entrypoint) and
`tunatale-web` (Caddy + the built SPA). The build states `platforms:
linux/amd64` explicitly rather than inheriting the runner's architecture, and
then asserts it on the pushed manifest — an image with the wrong arch pushes and
pulls happily and fails only when the box tries to execute it.

### Deploy, and roll back

```bash
./deploy.sh <full-sha>     # deploy
./deploy.sh --current      # what is running
./deploy.sh --history      # what has run here, newest first
```

**A rollback is not a separate mode — it is `./deploy.sh <older-sha>`.** A
recovery path that only runs during a recovery is a path nobody has tested;
this way every deploy exercises it.

What the script does, and what it refuses:

- Copies `docker-compose.yml` to the box and writes `TT_TAG=<sha>` into `.env`
  beside it. Compose interpolates that file, so the tag is recorded on the box
  rather than living in shell history.
- **Never ships `backend/.env`.** That file holds secrets and exists only on
  the box; the script fails early if it is missing rather than letting compose
  get halfway.
- Refuses anything but a full 40-character SHA. A branch name or short SHA makes
  "what is running?" unanswerable later.
- Waits for the `api` container to report **healthy**, and on failure prints the
  last 40 log lines and the exact rollback command.
- Appends to `deploy-history.log` **only after health passes**, so the log
  records what actually ran.

The compose file is one file for dev and prod on purpose — a prod-only copy
drifts silently. `image:` is what the box pulls; `build:` is what a laptop uses.
`TT_TAG` has no default (`:?`, not `:-latest`), so a mistyped deploy fails
closed instead of shipping "whatever latest is".

### Connecting

`deploy.sh` reaches the box over Tailscale as `$TT_DEPLOY_USER`. **There is no
sensible default**: the box uses OS Login, whose POSIX name is derived from the
Google account (`someone@gmail.com` → `someone_gmail_com`) and does not match
your local username, so plain `ssh` fails with `Permission denied (publickey)`.

```bash
TT_DEPLOY_USER=$(gcloud compute os-login describe-profile --format='value(posixAccounts[0].username)')
export TT_DEPLOY_USER
```

The script preflights this and prints that command rather than letting ssh fail
opaquely. `TT_DEPLOY_HOST`, `TT_DEPLOY_KEY`, `TT_DEPLOY_DIR` and
`TT_IMAGE_OWNER` override the rest.

**GHCR needs no credentials on the box.** Images built by a workflow in a public
repo are public, so `docker pull` works anonymously — verified 2026-09-11 by
pulling on the box, which has no registry login and no service account.

### Verified end to end, 2026-09-11

Run against the real box, not reasoned about:

| step | result |
|---|---|
| build + push both images | `linux/amd64` asserted on the pushed manifests |
| anonymous pull from the box | works; no registry credentials anywhere |
| deploy | ~17s from command to healthy |
| **rollback** | deployed A, then B, then **back to A** — each ~15-20s, `deploy-history.log` recording every transition |
| serving through Caddy | `/api/health` 200, `/` (SPA) 200, `/api/<unknown>` **404 JSON from the API**, not the HTML shell |
| reboot | stack returns unattended and serves 200, no human command |

Three things only a real run found, all now fixed:

1. **A working deploy reported failure.** `start_period: 15s` was shorter than
   the app's cold start, so three health checks failed, docker flipped the
   container to `unhealthy`, and the wait treated that as fatal. Now 90s, with
   the measurement in the compose comment.
2. **The wait was not diagnosable.** It printed only "did not become healthy",
   which was false seconds later. It now prints every state transition, and
   tolerates a transient `unhealthy` rather than failing on the first sight of
   it.
3. **The rollback hint named the wrong tag.** It read the tag from `.env` — the
   last one *attempted* — so after a failed deploy it pointed back at the thing
   that had just broken. It now reads the last tag that actually reached
   healthy, from `deploy-history.log`.

⚠️ **The prod image cannot run with `LLM_MODE=mock`.** `tests/cassettes/` is not
shipped in it, so mock mode dies at startup with a `FileNotFoundError` from
`cassette.py` rather than anything that names the cause. Production is
`LLM_MODE=live` and the `TT_ENV=prod` guard already refuses anything else — but
a non-prod boot of the prod image hits the ugly version.

## HTTPS and the domain

Caddy terminates TLS for one subdomain and serves the SPA and the API from the
same origin, so the browser never makes a cross-origin request and no CORS
headers are needed in normal use. The `Caddyfile` site address is
`{$SITE_ADDRESS::80}`: set it and Caddy obtains and renews a Let's Encrypt
certificate by itself and redirects :80 to HTTPS; leave it unset (every laptop)
and it serves plain :80 as before.

### The one box-side file

The domain is a property of the box, so it lives in `web.env` beside
`docker-compose.yml`, **not** in `.env` — `deploy.sh` rewrites `.env` on every
deploy. Compose loads it with `required: false` (compose ≥ 2.24; the box has
5.x), so a laptop without it still starts.

```bash
echo 'SITE_ADDRESS=<subdomain>' > /opt/tunatale/web.env
```

### DNS

One **A record** for the subdomain, pointing at the reserved static IP. No
AAAA: the VM has no external IPv6. Two things to check before relying on it:

- **A wildcard record elsewhere on the domain is fine** — an explicit record
  wins — but until the new record propagates the name resolves to the
  wildcard's target, and a certificate request made then fails.
- **CAA must admit Let's Encrypt.** `dig +short CAA <domain>` must list
  `letsencrypt.org`, or be empty. A CAA naming only other CAs makes issuance
  fail with an error that does not mention CAA prominently.

### Certificates survive redeploys

Issued certificates live in the `caddy_data` volume and autosaved config in
`caddy_config`. Without them every deploy starts Caddy empty and requests a new
certificate, and Let's Encrypt allows 5 duplicate certificates a week. They are
deliberately NOT the API's `data` volume, which would put key material beside
the SQLite files and inside the app backups.

### ⚠️ The loopback override must go — but only after auth is on

Until go-live the box carried a `docker-compose.override.yml` binding :80 to
`127.0.0.1`, because the app ran with auth disabled and a placeholder env. It
must be deleted for Caddy to be reachable, and **deleting it before the
production profile is in place publishes an open API**. Order:

1. `backend/.env` from `backend/.env.prod.example`, every `set-me` filled.
   `TT_ENV=prod` makes the app refuse to boot on a wrong profile, which is the
   check that this step is done — not reading the file.
2. Create the account (§ Accounts), since `AUTH_ENABLED=true` is in the profile.
3. `web.env`, then delete the override, then deploy.

### Verifying

From a device that has never been on the tailnet:

```bash
curl -sI https://<subdomain>/ | head -1                 # HTTP/2 200, trusted cert (no -k)
curl -sI http://<subdomain>/  | grep -i '^location'      # redirect to https
curl -s  https://<subdomain>/api/definitely-not-a-route  # the API's JSON 404, NOT the HTML shell
curl -sI https://<subdomain>/ | grep -iE 'strict-transport|content-security'
```

The third line is the one that catches the classic misorder: with the SPA
fallback matched before `/api/*`, an unknown API path answers 200 with
`index.html` and every client error reads as success.

### Verified 2026-09-18

Deployed `be2c181`; every line above checked from outside the box:

| check | result |
|---|---|
| `https://` | 200 over HTTP/2, `ssl_verify_result=0`, Let's Encrypt `YE2`, expires 2026-12-17 |
| `http://` | 308 → `https://` |
| unknown `/api/` path | the API's JSON `{"detail":"Not Found"}`, 404, `application/json` |
| `/api/health` | 200, with database / content_store / audio_dir / media_dir all `ok` |
| a protected endpoint, logged out | 401 |
| headers | HSTS, CSP, nosniff, Referrer-Policy, Permissions-Policy present; `Server` stripped; `alt-svc: h3` |
| headless Chromium | redirects to `/login`, inline theme script ran, service worker registered, **no CSP violations** (only the expected logged-out 401s) |

Deploy time, re-run with Tailscale up: **19 s**. A first attempt hung for
minutes because Tailscale had stopped on the Mac, so the `tunatale` hostname
no longer resolved; the containers had in fact come up, and only the history
append was lost. If a deploy hangs, check `tailscale status` before the box.

## Cutover log

`tunatale-cx9`, the acceptance test for the whole deployment. Every check was
run with Tailscale OFF, or read from the box's own records. Production went
live 2026-09-18.

| # | check | result | evidence |
|---|---|---|---|
| 1 | Log in; a logged-out deep link redirects to login, then lands on that lesson | PASS 2026-09-18 | the user, on the phone |
| 2 | Stream a lesson; seek with the scrubber and the 10 s buttons (Range through Caddy) | PASS 2026-09-18 | the user, on the phone |
| 3 | Service worker caches audio; a cached lesson reloads, plays and seeks in airplane mode | PASS 2026-09-18 | the user, on the phone |
| 4 | Live LLM from the box, and a full render | PASS, with one gap, 2026-09-22 | see below |
| 5 | Media on a card created on prod | PASS 2026-09-21 | collocations 3182 `bråk` and 3183 `kake`, minted on prod, each got `audio_tts` and a Pixabay image in prod's `media` table. `PRESTAGE_IMAGES fetched=17/16 failed=0` from the datacenter IP. |
| 6 | Sync after the handover | PASS | 15 `PEER_SYNC_TIMING` lines in prod's `sync.log`, all completed |
| — | Prod guard active (`TT_ENV=prod`, auth on, `LLM_MODE=live`) | PASS 2026-09-18 | `prod_profile_problems` against the box's real env returned none |

**Step 4, and its gap.** Read from `llm_usage.log` and `azure_tts_usage.log`
on the box. Live Groq calls from the box are proven hundreds of times over:
`media_choose`, `media_query`, `prestage.cloze_*`, and `glossing` at
2026-09-19 14:56-14:57 UTC while the review session "A Fishing Trip in
Lofoten" was created. The render pipeline is proven too: 454 Azure TTS calls in
that window and the session's 8 audio files rendered on prod (2026-09-21).
**Not exercised on prod: the `story` generation call itself.** That session's
story was pasted in (the ledger's only two `story` lines, 09-14 and 09-16,
predate the cutover and came up with the transferred data). Accepted as
closed by the user 2026-09-22. The story prompt uses the same client, key and
egress as the calls above; its only extra risk is request size against Groq's
free-tier limits, which do not depend on the host.

⚠️ `llm_usage.log` travels with `data-transfer.sh`, so lines dated before a
transfer describe the OTHER machine. Date-bound any "did the box do this"
query to after the transfer, as this one was.

## Moving data between dev and prod

`data-transfer.sh` moves TunaTale's whole state between this Mac and the box,
in either direction, and is meant to be run more than once — to go live, to
pull production back to a laptop for development, and to push it back again.

```bash
export TT_DEPLOY_USER=<os-login name>      # § Connecting
./data-transfer.sh status                  # compare both sides; changes nothing
./data-transfer.sh to-prod                 # dry run: the same comparison, plus the plan
./data-transfer.sh to-prod --apply         # dev -> prod
./data-transfer.sh to-dev  --apply         # prod -> dev
```

**A transfer is a handover.** Afterwards exactly one side syncs with AnkiWeb —
the destination. `--apply` rewrites `SYNC_ENABLED` in both sides'
`backend/.env` to make that so. Two TunaTales pushing to one AnkiWeb account
from different states is how scheduling data gets overwritten, so do not study
on the side that is not live.

**Before `--apply`:** run one last TunaTale sync on the SOURCE, stop the dev
server, and quit desktop Anki. The script refuses to run otherwise.

### What moves

| item | dev (this Mac) | prod (data volume) | direction |
|---|---|---|---|
| content DBs | `backend/tunatale_{sl,no}.db` | `/data/tunatale_{sl,no}.db` | both |
| TT's Anki collection | `~/.tunatale/tt_collection.anki2` | `/data/.tunatale/` | both |
| card media / lesson audio | `backend/media`, `backend/output/audio` | `/data/media`, `/data/output/audio` | both |
| TTS cache, alignment cache | `~/.tunatale/tts-cache`, `alignment-cache` | `/data/.tunatale/` | both |
| usage ledgers | `~/.tunatale/{azure_tts,llm}_usage.log` | `/data/.tunatale/` | both |
| **Anki media + its sync DB** | `~/.tunatale/tt_collection.media{,.db2}` | `/data/.tunatale/` | **to-prod only** |
| **accounts + learner decks** | `<laptop root>/auth.db`, `users/` | `/data/auth.db`, `/data/users/` | both, **laptop-root mode only** |

Never moved: logs, the AnkiWeb password file, and the Mac's backup directories.

⚠️ **Accounts and learner decks are one unit.** A second learner's decks live at
`users/<id>/`, named by their account's id in `auth.db`, so the two move
together or not at all — a deck beside a different `auth.db` belongs to whoever
holds that id there. They move only when `switch.sh` drives the transfer
(`TT_LAPTOP_ROOT`), where both sides are real deployments; the dev checkout's
`auth.db` is a throwaway and must never replace prod's. Like everything else it
is a handover: the destination's accounts and learner decks are REPLACED by the
source's, after being saved to the transfer backup. So passwords follow the
data — after a to-prod, you sign in to the box with the password you set on the
laptop.

⚠️ **Why the Anki media pair is one-way.** On the Mac `tt_collection.media` is
a SYMLINK to desktop Anki's own `collection.media`, so writing into it would
rewrite the user's real media library — and `rsync --delete` would delete from
it. On the box it is a real directory. It moves up only, and always together
with `tt_collection.media.db2`: a media DB that lists files the folder lacks
reads as deletions on the next media sync, which AnkiWeb then propagates to
every device. The script also refuses to write through any symlink.

### How it stays safe

- SQLite files go through the backup API (`backend/scripts/data_snapshot.py`),
  never `cp`: the DBs run in WAL mode, and a byte copy of the main file drops
  rows still in `-wal`. That helper is stdlib-only and 3.12-compatible because
  it also runs on the box's system `python3`.
- The destination is saved first: `transfer-backups/<timestamp>/` holds its
  previous DBs and ledgers, and rsync's `--backup-dir` keeps every file it
  overwrites or deletes there. Undoing a transfer is copying that back.
- Verification counts every table in every DB and every file in every
  directory, source against destination, **before the destination app starts**
  (so nothing it writes on boot can blur the comparison). A mismatch exits 1
  and leaves the prod api stopped.

## Switching where you learn: prod ↔ laptop

`switch.sh` is the everyday form of the above (tunatale-qyw0). It moves your
learning to a **separate instance on the laptop** and back, and parks whichever
side you left.

```bash
export TT_DEPLOY_USER=<os-login name>   # § Connecting
./switch.sh status                      # where TunaTale is live right now
./switch.sh to-laptop                   # dry run: what would move down
./switch.sh to-laptop --apply           # prod -> laptop; prints the phone URL
./switch.sh to-prod --apply             # laptop -> prod
./switch.sh start | stop                # the laptop instance alone (after a reboot)
./switch.sh update [<commit>]           # put main on the laptop instance; seconds, moves no data
./switch.sh prepare                     # pre-build prod's commit; moves no data
```

**The laptop is the primary instance** (owner, 2026-12-19). `update` takes `main` as
pushed (or any commit on it) straight to the laptop: the app is down for the build,
about 10 seconds when no dependency changed. It does not wait for prod, whose images
take 5-15 minutes to build and pull; a commit that fails to build puts the laptop
back on the one it had. **Prod is deployed only before a switch to it** (owner, same
day), not after each laptop update. `to-prod` refuses while prod lacks the laptop's
commit, because the laptop's code may already have migrated the data, and names the
`deploy.sh` command to run first; allow 5-15 minutes for that. `deploy.sh`'s
freshness checks of the Wolff lexicon and the Cebuano lemma table run there, not in
`update`.

⚠️ **To move the laptop to new code, run `update`, never
`to-laptop`.** Prod then holds the OLDER copy, and `to-laptop` copies it DOWN
over everything studied since the switch. `switch.sh` refuses `to-laptop` while
the laptop holds the AnkiWeb sync, for exactly this reason.

Quit desktop Anki before `--apply` (the transfer refuses otherwise). The dev
server can stay running: the laptop instance never touches it.

**The laptop instance is not the dev server.** It is a git worktree at a
merged commit (`~/TunaTaleLive/app`; prod's or newer), built with prod's dependency set plus the
`alignment` group (its model checks each Gemini take for a t said as p and draws
again, `app/audio/take_check.py`; the prod image logs `TAKE_CHECK_UNAVAILABLE` and
lists the take, below), on
its own data (`~/TunaTaleLive/data`, laid out exactly like prod's volume) and
its own ports: API 8100, page 5273 at `https://<mac>.ts.net:5273`. So learning
never runs code that is mid-edit, and a dev-server reload never migrates your
live data. Its keys come from the dev `backend/.env`; everything it must not
share is set on its command line, and `~/TunaTaleLive/live.env` holds its
`SYNC_ENABLED` (flipped by the transfer) and optional `PARKED_AT`.

**Takes the box could not check.** Prod has no check models, so each Gemini take it
draws is listed in `<tts-cache>/unchecked/` (`app/audio/unchecked_takes.py`), and the
list travels with the cache. `to-laptop` and `status` say how many wait.
`./tt-live check-takes` hears them on the laptop, which costs nothing, and prints what
drawing the bad ones again costs at most; `--max-usd` allows it, replaces each bad
clip on its cards and lessons, and syncs. For card words drawn before a side had the
list, add `--since 2026-12-19T18:57:00Z` (the moment learning moved to the box).

**`TT_HOME`, not `HOME`.** Every `~/.tunatale` path derives from
`app.config.tt_home()`, so the instance points `TT_HOME` at its own data dir.
Relocating `HOME` was the obvious alternative and is wrong: the AnkiWeb
password comes from the macOS Keychain, and `security find-generic-password`
under a relocated `HOME` reports the item as not found (exit 44, measured), so
sync would fail looking like missing credentials. `switch.sh` refuses to build a
commit that predates `tt_home()`, because that code would ignore `TT_HOME` and
write into the dev server's `~/.tunatale`.

**The two must match, and say so when they don't.** A switch moves data, never
settings, so a setting made on one side stays unset on the other (PARKED_LANGUAGES,
tunatale-fc8f). `./switch.sh compare` asks each side's own interpreter for its Python,
SQLite, OpenSSL, ffmpeg, libopus, LAME, UTC offset, package versions and settings, and prints what differs; it
exits 1 on a difference and 2 when a side could not be read. Every switch and every
`deploy.sh` ends with it. Differences that are meant (paths, the sync handover, the
alignment packages) are listed with their reasons in
`scripts/compare_instances.py::DELIBERATE`; a new setting is compared until it is listed.
Secrets are compared as hashes and never printed.

**One Python version,** in `backend/.python-version`: uv reads it on the dev checkout, in
CI, in the image and on the laptop instance, and each installs uv's own build, which
carries its SQLite and OpenSSL. To move, change that one line and pick a version
`uv python list 3.14 --only-downloads` offers; the Dockerfile's uv must know it too.
uv sometimes rebuilds one version with a newer SQLite; when `compare` shows only that, run
`uv python install --reinstall <version>` on the laptop.

**One ffmpeg,** built from pinned sources by `build-ffmpeg.sh` (tunatale-xnv9.10): ffmpeg,
libopus and LAME, each with its version and sha256 in that file. `test.sh`, `start-dev.sh`,
`switch.sh`, the image and CI all put that build first; Homebrew's and Debian's are not
used. It compiles once per pin (about a minute on the laptop) into
`~/.local/share/tunatale/ffmpeg`, which every checkout shares. The binary names all three
versions in `ffmpeg -version`, and `compare` reports any difference. To move one, change its
version and sha256 there, then compare clips, pictures and render time old against new. An
old build's folder can be deleted once no checkout uses it.

**Parking.** `to-laptop` writes `PARKED_AT=<laptop URL>` into prod's
`backend/.env`; `to-prod` removes it. While it is set, every `/api/*` route
except `/api/health` answers 503 with `parked_at`, and the app shows only a
"TunaTale is running on your laptop" page linking there. Anything graded on the
parked copy would be overwritten by the next hand-back, so it cannot be.

**The Anki media database** on the laptop side starts as a copy of
`~/.tunatale/tt_collection.media.db2` (SQLite backup API) on the first
`to-laptop`, the same starting point a plain `data-transfer.sh to-dev` has; the
media FOLDER is desktop Anki's, symlinked by the app as on dev.

Under the hood this is `data-transfer.sh` with `TT_LAPTOP_ROOT`,
`TT_LOCAL_ENV_FILE`, `TT_LOCAL_SERVER_PATTERN` and `TT_PARK_URL` set, so every
safety property in § "How it stays safe" holds unchanged.

## Accounts

There is **no open signup**, by design. An account
exists only because an operator created it from the command line (§ Creating the
first account) or because someone redeemed a single-use invite the operator
minted (§ Inviting someone). Until the first account exists, nobody can log in —
the API answers 401 to everything except `/api/health`.

### Creating the first account

On a deployed container:

```bash
docker compose exec -T api \
  /app/.venv/bin/python -m app.auth.cli create-user you@example.com
# then type the password and press ctrl-D, or pipe it from a shell variable:
read -rs NEW_PASSWORD          # prompts without echoing
printf '%s\n' "$NEW_PASSWORD" | docker compose exec -T api \
  /app/.venv/bin/python -m app.auth.cli create-user you@example.com
```

Locally, drop the `docker compose exec -T api` prefix and run
`uv run python -m app.auth.cli ...` from `backend/`.

⚠️ **Never `uv run` inside the container.** The image's venv holds only the
production dependencies, and `uv run` re-syncs it to the project's DEFAULT
groups first — on 2026-09-18 that started downloading PyTorch and the NVIDIA
CUDA wheels (several GB) into the uv cache on the data volume, at 100% CPU for
minutes, before failing on the read-only venv. It left 4.7 GB behind in
`/data/.uv-cache`. Call the venv's interpreter directly, exactly as the app's
own entrypoint does.

⚠️ **`-T` matters.** Without it `docker compose exec` allocates a TTY, the CLI
takes that as an interactive session and prompts via `getpass`, and a piped
password is never read — the command then blocks with no visible reason.

### The other commands

```bash
CLI="docker compose exec -T api /app/.venv/bin/python -m app.auth.cli"   # on the box
$CLI list-users
$CLI set-password you@example.com     # revokes that account's sessions
$CLI deactivate-user you@example.com  # revokes its sessions too
```

`set-password` and `deactivate-user` both delete the account's server-side
sessions. That is the point of them: a password changed because it may have
leaked is useless if the sessions opened with it keep working.

There is deliberately no `activate-user`. Re-enabling an account somebody
disabled should take more thought than pressing ↑ and Enter; do it from a
Python shell against `AuthDatabase.set_active`.

### The agent token and `tt-live` (laptop instance)

The agent reaches the live laptop instance through `./tt-live` alone
(tunatale-v6ip, owner decision 2026-12-02). Its credential is a long-lived
session for the OWNER, labelled `agent`, stored in the macOS keychain (service
`tunatale-agent`) and never printed. Sync and the admin routes are the owner's,
so the token has to act as the owner.

```bash
cd backend
LIVE="AUTH_DATABASE_URL=sqlite:///$HOME/TunaTaleLive/data/auth.db"
OWNER="OWNER_EMAIL=$(sed -n 's/^OWNER_EMAIL=//p' ~/TunaTaleLive/live.env | tr -d \"\')"
env "$LIVE" "$OWNER" uv run python -m app.auth.cli create-agent-token   # mint, or rotate (replaces the old one)
env "$LIVE" uv run python -m app.auth.cli list-agent-tokens
env "$LIVE" uv run python -m app.auth.cli revoke-agent-token
```

The mint names the account it minted for. Pass the instance's own
`OWNER_EMAIL`, as above: run from `backend/`, the CLI otherwise reads the dev
`.env`. Every `tt-live` command but `health` refuses a token whose
`/api/auth/me` is not live.env's `OWNER_EMAIL`, because `delete-item` graves the
owner's collection and the API leg must delete the owner's row.

Mint it only once the laptop instance runs a commit with auth schema v4
(`./switch.sh update` after the merge): the mint upgrades `auth.db`, and an older
instance refuses a newer schema. A password change or deactivation revokes it
like any other session; it expires after 365 days (`--ttl-days`).

```bash
./tt-live health                                   # API up, whose token, and "owner": true
./tt-live peer-sync ceb                            # the Sync button, one language
./tt-live patch-item ceb 812 --translation picture # the text is kept from the row
./tt-live delete-item ceb 812                      # grave the Anki note, delete the row, sync
```

`./tt-live` runs the live checkout's code (`~/TunaTaleLive/app`, with its own
venv), not this repo's, so a change to `tt_live.py` reaches it through
`./switch.sh update` like any other.

`delete-item` graves the note in the live `tt_collection` through `safe_open`
before it deletes the TT row (a bare `DELETE /api/srs/items/{id}` leaves the
Anki note alive), and refuses a note that backs another TT row. A sync holding
`tt_collection` (the phone, mid-sync) is a clean refusal with nothing written.
TLS is verified against mkcert's root CA (`TT_LIVE_CA` overrides). Suggested
Claude Code allow rules cover `health`, `peer-sync` and `patch-item` only, so
a delete still asks.

### Inviting someone

Create the account for somebody without handling their password: mint a
single-use invite and send them the link.

```bash
$CLI create-invite                 # expires in INVITE_TTL_DAYS (default 7)
$CLI create-invite --ttl-days 1    # a tighter window
```

The command prints two lines: the expiry, and

```
redeem at: /invite#<token>
```

The path is relative — append it to the site's origin
(`https://<your-domain>/invite#<token>`) and send that. The token is in the URL
**fragment**, not the query string, so it is never part of a URL the server is
asked for: it stays out of the reverse proxy's access log and out of any
`Referer`. It reaches the server once, in the body of the redeem request.

The invite is **single-use**: redeeming it creates the account and the token is
spent. It also expires — 7 days by default, set with `INVITE_TTL_DAYS` or
`--ttl-days`. The store keeps only the token's hash, so a lost link cannot be
recovered; mint a new one.

The new account is an identity only. Like any fresh account it has no languages
until you run the § "A second learner" step for it.

### A second learner

Identity picks the data (`app.storage.user_dbs`). One account is the **owner**:
`OWNER_EMAIL` if set, otherwise the first account ever created. The owner keeps
the flat per-language DBs, so nothing of theirs moves. Every other account is
served from `<data>/users/<id>/tunatale_<code>.db`, sees only the languages it
has a file for, and never gets Anki sync, the admin tools or lesson generation
(403). With the gate off there is no identity, and the flat DBs serve everyone.

A new account starts with no languages. To give it a copy of the owner's deck
(same cards, never studied, no lessons; the rules are in
`app.srs.user_deck_seed`), run on the live side under its env:

```bash
uv run python scripts/seed_user_deck.py --language ceb --email them@example.com          # dry run
uv run python scripts/seed_user_deck.py --language ceb --email them@example.com --apply
```

`switch.sh` / `data-transfer.sh` move `users/` together with `auth.db`
(§ Moving data), and `backup_offbox.py` stages both under `identity/`.
⚠️ But the scheduled off-box job runs against the DEV checkout's data, not the
laptop instance's — see `tunatale-98zf.6`.

### ⚠️ Never pass a password in argv

There is no `--password` flag and adding one would be a security bug — argv is
visible in shell history, in `ps` output to every user on the box, and in
process-accounting logs. The two supported sources are stdin and
`TT_AUTH_PASSWORD`:

```bash
# -e with no value passes the variable through; without it the variable is set
# for the docker CLI only and never reaches the container.
TT_AUTH_PASSWORD="$NEW_PASSWORD" docker compose exec -T -e TT_AUTH_PASSWORD api \
  /app/.venv/bin/python -m app.auth.cli create-user you@example.com
```

Both examples read a shell variable rather than showing a literal. A runbook
that prints a real-looking password invites the reader to paste one into the
very shell history this CLI exists to keep it out of.

An environment variable is not free either — it is readable from `/proc` on
some systems and lands in the deploy tool's logs — but it beats argv and is the
only option a non-interactive deploy has.

### Turning the gate on

`auth_enabled` defaults **False**, which leaves the API open. The production
profile guard (`TT_ENV=prod`) refuses to boot without it set True, so a real
deployment cannot forget. Create the account first, then flip the flag —
the other way round locks you out of your own box.

### Signing in

The SPA determines whether this deployment requires a login by asking
`GET /api/auth/status` at boot — that is the **only** way it can know. The
endpoint returns a single boolean and is deliberately unauthenticated; it must
stay that narrow. `GET /api/auth/me` answers 401 for an anonymous caller
**whether the gate is on or off**, so a 401 alone is not evidence of being
logged out.

A 401 from any other endpoint mid-session sends the user to `/login`, preserving
the route they were on so they land back there after signing in. Sign out lives
on `/settings`, under **Account**.

⚠️ The session cookie is `Secure`. Over plain `http://` a browser stores it and
never sends it back, so login appears to succeed and every later request is
anonymous — **it reads exactly like a broken server and is not**. This is why the
TLS work (Caddy, P2.2) is a prerequisite for the gate in production, not a
nicety. The one exception is `localhost`, which browsers treat as a trustworthy
origin — measured 2026-08-18 in Chromium: a `Secure` cookie set over
`http://localhost` **is** returned on later requests, which is why local dev and
the E2E suite work without TLS.

### Login throttling

Failed login attempts are rate-limited at two independent scopes to defend
against brute-force and distributed enumeration:

- **Per-account** (default: 5 attempts / hour): locks the email address,
  regardless of source IP.  A botnet targeting one account from many addresses
  is stopped here.
- **Per-IP** (default: 20 attempts / hour): locks the address, regardless of
  which accounts were targeted.  A user-enumeration sweep against many
  accounts from one address is stopped here.

Both limits use exponential backoff — each additional failure beyond the
threshold doubles the wait, starting at 60 seconds and capping at 30 minutes.
A **successful** login clears only the account counter (not the IP counter),
so a user who mistypes their password and then gets it right starts clean,
but an attacker who owns one valid account cannot use that account's
successes to reset the per-IP budget.

Only *failed* attempts are recorded.  The Playwright E2E suite, which signs
in repeatedly from one address, is unaffected.

When locked out, the response is `429 Too Many Requests` with a `Retry-After`
header stating the number of whole seconds to wait.  The lock lapses on its
own after the backoff expires; no administrator intervention is needed.
Attempts against a nonexistent email lock on the same schedule as a real one,
so the 429 is not a user-enumeration oracle.

**`TRUSTED_PROXY_HEADER`** must be set to `X-Forwarded-For` behind the
Caddy reverse proxy (P2.2).  Without it every request appears to come from
the proxy's address and all callers share one throttle bucket.  The backend
reads the **rightmost** entry in the header, which is the one the trusted
proxy vouched for; the leftmost is attacker-controlled.

The accepted trade-off: anyone who can reach the login endpoint can lock a
known account out for up to 30 minutes by failing on purpose.  That is the
standard cost of account lockout, it is time-bounded, and it is preferred
over leaving distributed guessing unthrottled.

## Disk and log hygiene

`tunatale-al6`. The disk alert email links here.

### Retention decision (the user's, 2026-09-22)

**Nothing the app generates is deleted.** Generated audio can be regenerated,
but doing that costs Azure characters and about 50 minutes per lesson on the
e2-micro. The disk has plenty of headroom, so keeping everything is cheaper
than deleting and rebuilding.

**When pruning is needed, it goes by LAST USE, not by age.** A lesson rendered
long ago but still listened to must survive, and a lesson regenerated yesterday
leaves its previous render unused from that day on. The data for this already
exists: every listen is a `lesson_listens` row. Nothing prunes by it yet, but
the report that a prune would act on does exist, and it is read-only:

```bash
ssh <os-login-name>@tunatale 'sudo docker exec -i tunatale-api-1 python - \
    --db /data/tunatale_no.db --db /data/tunatale_sl.db --audio-dir /data/output/audio' \
  < backend/scripts/report_audio_retention.py
```

It buckets lesson audio by days since the last listen or review. It also flags
**orphaned** audio (the lesson row is gone, usually because a regenerate minted
a new lesson id) and files no database references. Measured on prod,
2026-09-22:

| last use | lessons | MB |
|---|---|---|
| ≤ 30 days | 10 | 138.9 |
| 31–90 days | 1 | 7.6 |
| orphaned (lesson gone) | 6 | **103.4** |
| unreferenced files | (10 files) | 8.6 |

So about 40% of lesson audio is unreachable. If a prune is ever needed,
orphaned audio is the first candidate, because no screen can play it.

### Headroom, measured 2026-09-22

| | size | grows with |
|---|---|---|
| boot disk (pd-standard, one volume for everything) | 29 GB, **39% used**, 18 GB free | |
| docker images | 3.5 GB across 19 tags, ~1 GB reclaimable | every deploy (now pruned, below) |
| swapfile | 2.1 GB | fixed |
| `/data/media` (card media) | 448 MB | cards added; Anki needs it, never prune |
| `/data/.tunatale/tt_collection.media` | 698 MB | cards added; Anki's own store |
| `/data/output` (lesson audio) | 247 MB | every render |
| `/data/.tunatale/anki-backups` | 266 MB | rolling |
| `/data/.tunatale/db-backups` | 93 MB | rolling |
| `/data/.tunatale/tts-cache` | 97 MB | every render |
| SQLite DBs | ~31 MB | slowly |

At the current pace (a few lessons and a few dozen cards a week, so tens of MB
a week), 18 GB free lasts years. The alert exists so that assumption is checked
rather than trusted.

### What rotates, and what does not need to

- **Docker container logs:** `/etc/docker/daemon.json` sets the `local` driver
  at 10 MB × 3 (§ Base hardening).
- **`warnings.log`:** a `RotatingFileHandler` (`app/logging_sink.py`).
- **`sync.log`, `llm_usage.log`, `azure_tts_usage.log`:** append-only and not
  rotated, on purpose. Measured: 20 KB, 219 KB and 44 KB after four days of
  real use, so about 20 MB a year combined. The two usage ledgers are cost
  records that budgets read back, so rotating them would lose data. Revisit
  only if the alert says otherwise.
- **Docker images:** `deploy.sh` removes every TunaTale image except the tag
  just deployed and the last healthy one (the rollback target) after health
  passes. A rollback further back re-pulls from ghcr.

### The disk alert

An hourly systemd timer on the box runs `backend/scripts/disk_alert.py` on the
host's own python3 (stdlib only) and emails through Gmail's submission port
(GCE blocks outbound :25):

- one email when `/` crosses **75%**
- a reminder every 24 h while it stays above
- one all-clear once it drops below 70% (the 5-point margin stops a disk that
  hovers at the line from emailing every hour)
- a failed send exits 1 and records nothing, so the next hour retries and
  `systemctl --failed` shows it

**1. Store the Gmail app password (once).** Run this in your own terminal. It
prompts silently, and the password never touches argv, shell history or the
process list:

```zsh
read -rs "PW?App password: " && echo && printf '%s' "${PW// /}" \
  | ssh -i ~/.ssh/google_compute_engine <os-login-name>@tunatale \
      'sudo install -d -m 700 -o root -g root /etc/tunatale && sudo sh -c "umask 077; cat > /etc/tunatale/smtp-password"'; \
unset PW
```

Check it with `sudo stat -c "%U:%G %a %s bytes" /etc/tunatale/smtp-password`.
You should see `root:root 600 16 bytes`. App passwords are under
`https://myaccount.google.com/apppasswords`, which is no longer linked from the
Security page, and they need 2-Step Verification on.

**2. Install or update the timer** (rerun after any change to `disk_alert.py`):

```bash
TT_DEPLOY_USER=<os-login-name> TT_ALERT_EMAIL=<that gmail> ./install-disk-alert.sh --test
```

`--test` sends one email right away. **Installed and verified 2026-09-22:** the
test email was sent and the timer is armed hourly.

**Check it later:**
`systemctl list-timers tunatale-disk-alert.timer` and
`journalctl -u tunatale-disk-alert.service -n 20`.

## Backups and restore

### Why this section exists before the deployment does

A backup that has never been restored is not a backup. This project has wiped
its curricula twice — 2026-06-30 and 2026-07-13, both from an E2E run pointed at
the real DB by a `DATABASE_URLS` casing bug — which is why the restore path is
treated as the risky half and was drilled before any off-box storage existed.

### What is irreplaceable

| Path | Size | Why it cannot be regenerated |
|---|---|---|
| `backend/tunatale_no.db` | 18 MB | curricula, lessons, FSRS state not mirrored in Anki |
| `backend/tunatale_sl.db` | 2.9 MB | same, Slovene |
| `backend/media` | 332 MB | Forvo/Pixabay fetches; upstream is not guaranteed to still serve them |
| `backend/output` | 68 MB | rendered lesson audio |

"Regenerable" does not hold up as a reason to skip the trees: audio rendering
depends on `edge-tts`, an unofficial endpoint that breaks at home and is
filtered from datacenter IPs, and text regeneration is bounded by Groq's free
tier (200K tokens, 1K requests/day). Rebuilding months of content is weeks of
budget at best.

Total payload is ~420 MB against a 10 GB free tier — 25× headroom, so there is
nothing to ration and no selection decision to make.

### The existing rolling snapshots are not off-box backups

`app/storage/db_backup.py::rotate_db_backups` snapshots each content DB once per
calendar day into `~/.tunatale/db-backups`, keeping `db_backup_keep_days` (5).
It runs at app startup and never raises, so a backup problem cannot block boot.

**These live on the same disk as the DBs they protect.** They defend against
application bugs and stray test runs — the failure mode that actually happened
twice — and not at all against losing the machine. They are the *input* to the
drill below, not a substitute for off-box storage.

### Snapshots are self-contained — ignore the sidecars

`rotate_db_backups` writes each snapshot with SQLite's online-backup API
(`Connection.backup`), which materialises everything into the `.db` file. The
`-wal` / `-shm` files that appear next to snapshots are **inspection
artifacts**: they are created the moment anything opens a snapshot, including a
read-only `sqlite3` query.

Verified 2026-08-12: a snapshot `.db` copied alone, with no sidecars, produced
row-for-row identical counts to the same snapshot read in place with its
sidecars present. Separately, opening a snapshot during the drill created a
zero-byte `-wal` beside it while leaving the `.db` byte-identical.

**Do not chase the WAL when restoring.** Copy the `.db`. A restore procedure
built around "remember the sidecars" would be protecting against nothing and
would obscure the real failure modes.

### Running the drill

```bash
cd backend
uv run python scripts/restore_drill.py --scratch /tmp/restore-drill
```

Read-only with respect to every source; everything lands under `--scratch`,
which is wiped per run. Exit code is non-zero on any failure, so it can be a
cron or CI gate. It checks:

- newest snapshot per DB stem, restored `.db`-only, timed
- `PRAGMA integrity_check` and `foreign_key_check`
- row counts per table
- every `media` row's recorded `sha256` against the restored tree — cryptographic
  verification, not a file count
- every `audio_files` entry full-decoded with `ffmpeg -f null`, so the check is
  playability rather than "the header parses", plus a check that the caption
  timeline does not run past the audio

Point `--snapshot-dir` at a restic/rclone-restored tree to run the identical
drill against an off-box backup. That is the intended Phase 2 use.

The app-boot step is printed at the end rather than automated, because it needs
a free port and a comparison against the running server.

### Drill results — 2026-08-12, local snapshots

Performed against `~/.tunatale/db-backups` snapshots dated 2026-08-12, restored
into a scratch directory, on the author's Mac (Darwin 25.5.0, APFS SSD).

| Step | Wall clock |
|---|---|
| Restore both DBs (21 MB) | 0.01 s |
| Restore `media` + `output` trees (400 MB) | 3.25 s |
| Verify 6001 media checksums | 0.23 s |
| Full-decode 48 audio files (7.4 h of audio) | 38.97 s |
| **Total** | **43.34 s** |

**RTO for the data layer is under a minute** once the bytes are local. The
provisioning runbook should state the download time from the chosen remote as
the dominant term, not the restore itself — at 420 MB that is bandwidth-bound.

Verified on the restored copy:

- `integrity_check` — `ok` on both DBs
- 6001/6001 Norwegian media files matched their recorded sha256; 0 missing, 0
  mismatched
- 48/48 lesson audio files decoded end to end across 6 lessons, 0 decode errors,
  0 caption overruns
- Booted the app against the restored DBs on port 8099 and compared against the
  live server: `/api/srs/stats` `{"total":3014,"due_today":94}` and
  `/api/srs/queue-stats` `{"new":3,"learning":0,"review":95,...}` were **identical**
  on both, and the curriculum list matched

Row counts that came back (Norwegian): 3014 collocations, 3033 directions, 24184
`tt_revlog`, 6001 media, 6 lessons, 1 curriculum — 37253 rows across 17 tables.
Slovene: 734 collocations, 17115 `tt_revlog`, 1379 media, 20636 rows total.

### Known gaps found by the drill

These are pre-existing conditions the drill surfaced, confirmed present in the
live data by the same query. None is a backup fault — a faithful restore
reproduces the source warts and all — but each is worth fixing.

1. **The restored media tree cannot be served.** `MEDIA_DIR` is ignored by the
   serving route: `api/srs.py::serve_media` reads a module-level
   `_MEDIA_DIR = Path(__file__).parent.parent.parent / "media"`, and
   `app.state.audio_dir` is hardcoded to `_BACKEND_DIR / "output/audio"` in
   `main.py`. Demonstrated by setting `MEDIA_DIR` to the restored tree, altering
   a file there, and confirming the API still served the original bytes from
   `backend/media`. Meanwhile `settings.media_dir` *is* read on the import side
   (`media/importer.py`, `plugins/anki_sync/import_seed.py`), so the two halves
   can silently diverge — imports land in one directory while serving reads
   another. They coincide today only because the default `./media` resolves to
   the same place under the dev CWD. Tracked by the container-safe mutable paths
   work.

2. **Foreign-key orphans** (`tunatale-vpn`, diagnosed 2026-09-28) — `tt_revlog`
   rows referencing absent `collocation_directions`, `media` rows referencing
   absent `collocations`. First found as 41 in `tunatale_no.db`. **The app
   cannot create these:** every SRS connection sets `PRAGMA foreign_keys = ON`
   (`app/srs/db_base.py`) and both relationships are `ON DELETE CASCADE`. The
   `0` the drill reads is its OWN connection's default, not the app's. The
   orphans come from one-off scripts that opened the DB with a raw
   `sqlite3.connect` (foreign keys off) and deleted collocations by hand. The
   2026-09-27 Cebuano run of `grave_named_cards.py` is the traced case. That
   script's shared `_open_tt` now turns foreign keys on. **Clean with**
   `scripts/clean_fk_orphans.py --db <file>` (dry run first, back up first); it
   deletes only `tt_revlog`/`media` orphans and refuses anything else.

3. ~~**One dangling media reference in `tunatale_sl.db`**~~ — **FIXED
   2026-08-12.** Row 723 (collocation 373, `skodelica`) pointed at
   `img_cup.jpg`, which was absent from `backend/media`, and it was the only one
   of 1379 Slovene media rows failing checksum verification.

   **The original diagnosis here was wrong and is worth recording, because the
   wrong one implied a much worse fix.** It read the co-located
   `img_cup_a7577283.jpg` as the same image after a hash-suffixed rename, which
   would have made the repair "repoint the row at the new name" — silently
   swapping the image on a card, and orphaning the `<img src="img_cup.jpg">`
   that `sync_engine.py` had already written into the Anki note.

   The suffix is not a rename tag. `cards/media/vocab_media.py` builds
   `{stem}_{sha256(data)[:8]}.{ext}`, so it is a *content* hash — and
   `a7577283…` is that file's own digest, not `8cf43f1d…`, the digest row 723
   recorded. They are two different pictures of a mug, both fetched under
   different naming schemes.

   The actual state was simpler and entirely recoverable: **`img_cup.jpg` still
   existed in Anki's `collection.media`, byte-identical to the recorded
   sha256.** TT's media tree had lost a file Anki still held. The fix was to
   copy it back — no database write, no Anki write, no hash change, nothing to
   re-sync. Verified: 1379/1379 Slovene media rows now match, live and restored.

   The generalisable lesson: **when a media row and a media file disagree, check
   Anki's media folder before concluding anything is lost.** It is a second
   copy of every file TT has ever pushed, and it is not covered by any of the
   reasoning about what is "regenerable".

   (`img_cup_a7577283.jpg` remains in `backend/media` with no `media` row
   pointing at it. Harmless, and left alone — an orphan file costs 26 KB, while
   deleting a file some Anki note might reference costs an image.)

## Off-box backups — restic into Backblaze B2

`scripts/backup_offbox.py` is the second line of defence: the rolling snapshots
above protect against application bugs, this protects against losing the
machine. It is a thin driver around [restic](https://restic.net), chosen over an
`rclone` mirror because restic's repository is content-addressed and versioned —
a mirror propagates a corruption or a deletion to the remote on its next run,
which is the failure this project has already had twice.

### What it ships, and why not the rolling snapshots

Sources are a **fresh** snapshot of each configured language DB, plus the Anki
collection (`settings.anki_collection_path`, by default
`~/Library/Application Support/Anki2/Will/collection.anki2`), plus `backend/media`,
`backend/output` and the TTS clip cache (`TTS_CACHE_DIR`, by default
`~/.tunatale/tts-cache`; `--tts-cache-src` overrides it). While the laptop
instance is live, all three trees come from `~/TunaTaleLive/data` instead
(`media`, `output`, `.tunatale/tts-cache`). The cache is there because its
Gemini 2.5 takes cannot be regenerated after that model retires on 2027-06-15
(tunatale-tegj.7). Pass `--no-anki-collection` to skip the collection on a
deployment with no Anki, or `--anki-collection PATH` to override the default
path.

It deliberately does **not** back up `~/.tunatale/db-backups`. Those are written
at most once per calendar day, earliest-wins — a rule that exists so an
afternoon wipe cannot clobber the morning's good copy, and that is exactly wrong
for an off-box job: it would upload this morning's database tonight and report
success. `stage_db_snapshots` takes its own consistent snapshot at backup time
into `~/.tunatale/offbox-staging`, and restic's own snapshot history supplies
the time depth the rolling directory was providing.

Staging is swept on every run, so it is fenced twice against the one-typo
disaster of pointing `--staging` at `backend/` or at the rolling snapshot
directory: an ownership marker (`.tt-offbox-staging`) that a non-empty
unmarked directory will not get, and a name filter that only ever considers
`{stem}.{YYYY-MM-DD}.db`.

### Secrets

Three Keychain items, read at run time; nothing lives in the repo or in `.env`:

| Service | Account | Value |
|---|---|---|
| `tunatale-restic` | `repo-password` | restic repository passphrase |
| `tunatale-b2` | `key-id` | B2 `applicationKeyId` |
| `tunatale-b2` | `app-key` | B2 `applicationKey` |

```bash
openssl rand -base64 32 | pbcopy          # then paste into the password manager FIRST
security add-generic-password -s tunatale-restic -a repo-password -w
security add-generic-password -s tunatale-b2     -a key-id        -w
security add-generic-password -s tunatale-b2     -a app-key       -w
```

The bare `-w` makes `security` prompt, so no secret reaches shell history. A
missing item is reported with the exact `add-generic-password` line that fixes
it — an unattended job's stderr is the only user interface it has.

⚠️ **The passphrase must not live only on the machine being backed up.** The
Keychain copy exists so the job can run unattended; the durable copy lives in
the password manager. A restic repository whose passphrase is lost is
indistinguishable from no backup at all — there is no recovery path, by design.

The B2 application key needs `listBuckets`, `listFiles`, `readFiles`,
`writeFiles` and `deleteFiles`. A key missing `deleteFiles` works fine until
`forget --prune` runs weeks later. Set the bucket's lifecycle rule to **keep
only the last version**: restic never rewrites a file in place, so B2 versioning
buys nothing and quietly accumulates against the 10 GB free tier.

### Running it

```bash
cd backend
export TT_B2_BUCKET=<bucket>                       # or pass --bucket

uv run python scripts/backup_offbox.py init        # once, creates the repository
uv run python scripts/backup_offbox.py backup
uv run python scripts/backup_offbox.py snapshots
uv run python scripts/backup_offbox.py check       # repository integrity
uv run python scripts/backup_offbox.py restore --target ~/restore
```

`backup` validates every source **before** staging and before anything reaches
restic. Restic treats a vanished path as a warning and exits 3 having backed up
the rest; a silent partial backup is the failure this whole section exists to
prevent, so a missing tree refuses the run outright. Retention afterwards is
`--keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune`, and a `forget`
failure still fails the job even though the upload succeeded.

Every failure prints a `BACKUP FAILED` banner and exits non-zero.

### Verifying a remote backup

The restore drill is storage-agnostic on purpose — point it at what restic gave
back:

```bash
uv run python scripts/backup_offbox.py restore --target /tmp/b2-restore
uv run python scripts/restore_drill.py \
  --snapshot-dir /tmp/b2-restore/Users/<you>/.tunatale/offbox-staging \
  --media-src    /tmp/b2-restore/<repo>/backend/media \
  --output-src   /tmp/b2-restore/<repo>/backend/output \
  --scratch      /tmp/restore-drill
```

restic restores into the target under each source's absolute path, which is why
the three flags carry that prefix.

### Drill results — 2026-09-11, restored onto a DIFFERENT machine

The drills below were all run on the Mac that made the backup. **That is not the
disaster scenario.** This one was run on the GCP box, which has never held the
Mac's Keychain.

**The custody chain holds.** The restic passphrase *and* the B2 application key
both came from Bitwarden. Nothing was copied off the laptop, so the recovery does
not depend on the machine being replaced — which is the claim every other
measurement here rests on.

| Step | Wall clock | Detail |
|---|---|---|
| `restore` (download) | **37.6 s** | 615 MB, 9 060 files |
| Drill on the restored tree | 27 m 14 s | DBs 0.2 s, trees 88 s, 8 567 checksums 18 s, **104 full decodes 1 436 s** |

The drill is slow here and that is not a regression: ~14 s per audio file on
0.25 vCPU, against ~0.8 s on the Mac. The download is not the RTO's main term —
38 s of transfer against minutes of verification.

**Four defects surfaced, none of them findable at home.** This is the return on
running it elsewhere:

1. **`audio_files.file_path` stores absolute `/Users/<author>/…` paths** — 100
   of 104 rows — and `audio.py` serves them with no re-rooting, so lesson audio
   404s on the box. `tunatale-kbb.15`, blocks the data migration and cutover.
2. **Three media rows are case-mismatched** (`sl_zemlja.mp3` recorded,
   `sl_Zemlja.mp3` on disk). macOS is case-insensitive and resolves them; ext4
   does not. `tunatale-kbb.14`.
3. **The drill's own audio check was vacuous on the source machine.** It
   resolved `tree_root / file_path`, and pathlib discards `tree_root` when the
   right operand is absolute — so it decoded the **originals** and passed while
   testing nothing about the restore. Fixed in `51270cb`. ⚠️ **The
   "48/48 decoded end to end" line in the 2026-08-12 results below is therefore
   not evidence about that backup**, and cannot retroactively be made into
   evidence: those rows no longer exist.
4. **Four Norwegian lessons have a truncated full-lesson audio file** — 267–335 s
   of audio under a 1 421–3 619 s caption timeline, sections all intact.
   Pre-existing on the Mac, faithfully backed up. `tunatale-c7tx`.

Two traps worth knowing before a real recovery:

- **`snapshots found — 0` also means "I could not read the directory."** restic
  restores macOS `0700` modes, so the container user could not read the restored
  tree at all; the drill reported an empty directory, which is indistinguishable
  from an empty backup. Run the drill as root against a restored tree.
- **Ubuntu's apt ships restic 0.16.4**, against a repository written by 0.19.1.
  Install the official binary (checksum-verified) rather than `apt install
  restic`, which is what a person in a hurry reaches for.

### Drill results — 2026-08-12, restored from B2

Performed against `b2:tunatale-backups:tunatale`, the first real upload. Same
machine, same drill script, same day as the local-snapshot drill above — so the
two tables are directly comparable.

| Step | Wall clock | Detail |
|---|---|---|
| `backup` (upload) | 32.7 s | 7576 files, 403.8 MiB read, **266.8 MiB stored** after compression |
| `check` (repository) | 2 s | `no errors were found` |
| `restore` (download) | 32.8 s | 7586 files/dirs, 403.8 MiB, 28 s of it transfer |
| Drill on the restored tree | 44.4 s | DBs 0.01 s, trees 3.00 s, 6001 checksums 0.29 s, 48 full decodes 40.23 s |
| **Total, bucket → verified** | **≈ 77 s** | |

**The download did not dominate.** Phase 1 predicted the transfer would be the
RTO's main term; measured, it is 28 s against 40 s of audio decoding. At 403 MiB
this is a sub-two-minute recovery on a home connection — the number the
provisioning runbook should state, with the caveat that it is bandwidth-bound
and a datacenter restore will differ in whichever direction that box's link does.

Compression is worth noting for capacity planning: 403.8 MiB of sources occupy
266.8 MiB in the repository, so the 10 GB free tier holds roughly 38 full copies
before deduplication is even counted. Retention is not close to binding.

Verified on the restored copy:

- `integrity_check` — `ok` on both DBs
- row counts **identical to the local drill**: Norwegian 37253 rows across 17
  tables (3014 collocations, 3033 directions, 24184 `tt_revlog`, 6001 media, 6
  lessons, 1 curriculum); Slovene 20636 rows across 17 tables
- 6001/6001 Norwegian media files matched their recorded sha256
- 48/48 lesson audio files decoded end to end across 6 lessons (7.4 h), 0 decode
  errors, 0 caption overruns
- Booted the app on port 8099 against the restored DB. `/api/srs/stats`
  `{"total":3014,"due_today":94}`, `/api/srs/queue-stats`
  `{"new":3,"learning":0,"review":95,...}` and the curriculum list
  (`reading-sn-mannen-022a5dc3`, created `2026-08-02 01:22:20`) were **identical**
  to the live server queried the same minute

The first run of this drill exited **non-zero** on one line — Slovene media
`1378/1379 matched, 1 missing (img_cup.jpg)`, i.e. Known gap #3 above, faithfully
reproduced from the live tree. That file was recovered from Anki's
`collection.media` (see gap #3 for why that was the right fix and the plausible
wrong one), and the drill was re-run end to end against a fresh backup and a
fresh restore:

| Step | Wall clock | Detail |
|---|---|---|
| `backup` #2 (incremental) | **7.5 s** | one new 45 KB file; everything else deduplicated |
| `restore` | 29.4 s | 7587 files/dirs, 403.9 MiB, 26 s of it transfer |
| Drill | 42.5 s | DBs 0.02 s, trees 2.65 s, checksums 0.22 s, 48 decodes 38.83 s |

`=== DRILL PASSED ===`, exit 0, with Slovene media at **1379/1379 matched, 0
missing, 0 mismatched** and every other check unchanged.

Two things that run tells you beyond the fix itself. The incremental backup cost
**7.5 s against 32.7 s** for the initial one, so a daily job is cheap and the
free tier is nowhere near binding. And because the drill now exits 0 on this
data, it is usable as a monitor's pass/fail signal — a scheduled job can gate on
it directly, with no allowance list of accepted pre-existing failures.

The `[note] 41 pre-existing FK orphan row(s)` line is deliberately a note and not
a failure (gap #2); it does not affect the exit code.

### Scheduling — the LaunchAgent

```bash
cd backend
uv run python scripts/install_backup_agent.py --bucket tunatale-backups
uv run python scripts/install_backup_agent.py --bucket X --dry-run   # inspect the plist
uv run python scripts/install_backup_agent.py --uninstall
```

Installed as `com.tunatale.backup`, daily at 03:30 local, logging to
`~/.tunatale/logs/backup.log`. Check it with `launchctl list | grep tunatale` —
the second column is the **last exit status**, so `0` means the most recent run
succeeded and `1` means it did not.

**launchd, not cron.** The laptop is asleep at 03:30. cron silently skips the
window and never catches up; `StartCalendarInterval` fires the job when the
machine next wakes.

**Everything the plist carries, it carries because a LaunchAgent inherits
nothing.** Measured with a throwaway probe agent (2026-08-12) rather than
assumed:

| What the agent gets | Consequence |
|---|---|
| `PATH=/usr/bin:/bin:/usr/sbin:/sbin` | Neither `uv` (`~/.local/bin`) nor `restic` (`/opt/homebrew/bin`) is on it. The plist calls `uv` by absolute path and puts both directories on `PATH`. |
| No environment at all | `TT_B2_BUCKET` is written into the plist's `EnvironmentVariables`. |
| Keychain: **works** | `security find-generic-password` returns 0 unattended — a generic-password item's default ACL trusts `/usr/bin/security`, and the agent invokes that same binary. This was the main thing feared and it is a non-issue. |

Tool paths are resolved with `shutil.which` at install time, never hardcoded
(Homebrew differs between Apple silicon and Intel), and a missing tool
**refuses to install**. An agent that cannot run is worse than no agent: the
calendar entry makes the job look covered.

`RunAtLoad` is `False`, so installing does not fire a backup and verifying the
install is not a destructive act. To run one on demand:
`launchctl kickstart -w gui/$UID/com.tunatale.backup`.

No credential is in the plist — it is a world-readable file in the home
directory. Everything comes from the Keychain at run time.

### Verified 2026-08-12, and what is still unverified

Run through the agent, not by hand — that distinction is the whole point:

- ✅ **Success path.** Kickstarted the agent; it staged both DB snapshots,
  uploaded, pruned an expired snapshot, and launchd recorded exit status `0`.
- ✅ **Failure detection AND delivery.** Reinstalled against a nonexistent
  bucket, kickstarted: `Fatal: unable to open repository … 401`, `BACKUP
  FAILED: restic backup returned non-zero`, launchd exit status **`1`**, the
  marker file written, and TextEdit opened showing it. Then reinstalled
  correctly and re-ran: exit `0` and the marker deleted.
- ✅ **Agent environment.** Bucket and both Keychain items resolve unattended.

### ⚠️ Desktop notifications DO NOT WORK here — do not rely on them

Tested with a human watching the screen, 2026-08-12. `osascript display
notification` **returned 0 and no banner appeared**, from a terminal *and* from
the LaunchAgent. Not Focus mode (no Focus DB, no legacy DND flag,
NotificationCenter running) — macOS drops notifications silently when the
calling process lacks notification permission, and the permission database is
TCC-protected so a job cannot even tell.

This is the worst possible shape for an alerting mechanism: **it reports
success while doing nothing**, and it is grantable and revocable outside the
program.

It is also the wrong mechanism regardless. The job runs at 03:30. A transient
banner posted while you are asleep is collected and gone by morning, so even a
working notification would not reliably reach you.

**So the load-bearing signal is a file, not a banner:**
`~/.tunatale/BACKUP-FAILED.txt`, written on any failure with the timestamp, the
cause, and the commands to investigate. It is then handed to `open`, which
launches the default app — launching an app needs no permission. A window still
sitting there in the morning beats a 3am notification.

The marker **persists until a backup actually succeeds**; the next successful
run deletes it, unconditionally and regardless of `--notify`, because a signal
that stays red after the problem is fixed is one you learn to ignore.

The `osascript` call is kept as a free bonus for whenever permission is granted.
Nothing depends on it.

Verified end to end through the agent:

| | |
|---|---|
| forced failure | marker written, **TextEdit opened with it**, launchd exit `1` |
| next success | marker deleted, launchd exit `0` |

The TextEdit window was confirmed **by a human watching the screen**, not merely
by a zero exit code — which is the whole distinction that sank the notification
path an hour earlier.

⚠️ **UNVERIFIED — the sleep/wake catch-up.** The reason for choosing launchd
over cron is untested here: nobody has yet closed the lid across 03:30 and
confirmed the run fired on wake. It is documented launchd behaviour, not a
measurement.

### Not done yet

The different-machine restore that this section used to list as never exercised
was performed on 2026-09-11, on the GCP box, with the restic passphrase and the
B2 application key both taken from Bitwarden: see "Drill results — 2026-09-11,
restored onto a DIFFERENT machine" above. What remains unverified in this
chapter is the launchd sleep/wake catch-up flagged above.

## Schema rollback

### Image rollback is not schema rollback

"Roll back to a previous SHA in one command" is true of the image and false of
the data. Starting a build runs `app/srs/migrations.py::migrate` against the
existing volume, so a deploy that advances the schema and is then rolled back
leaves a **newer schema under older code** — a different and worse failure than
the one being rolled back from. The schema only ever moves forward: `migrate`'s
loop is `while version < CURRENT_VERSION`, and there are no down-migrations.

Two mechanisms close that gap.

**1. A pre-migration snapshot.** Before the first pending migration runs,
`migrate` copies the database to
`{migration_backup_dir}/{stem}.pre-v{N}.db`, where `N` is the version being
left behind — so the filename says which build can still open it. Written via
the same online-backup API as the rolling snapshots (`db_backup.py::_snapshot`),
so the file is self-contained; a restore copies the `.db` alone and ignores any
`-wal`/`-shm` beside it.

Three properties are deliberate and each has a test in
`backend/tests/test_pre_migration_backup.py`:

- **It never rotates.** `migration_backup_dir` defaults to
  `~/.tunatale/pre-migration-backups`, separate from the rolling
  `~/.tunatale/db-backups`, which keeps only `db_backup_keep_days` (5). You
  find out you need a pre-migration snapshot long after that window. Pruning is
  additionally scoped to date-shaped filenames, so co-locating the two
  directories would still be safe.
- **The first snapshot of a version wins.** A migration that fails half-way
  leaves the DB mutated; the retry re-enters at the same version and must not
  copy the damaged file over the good one.
- **A failure to snapshot aborts the migration.** This is the opposite of
  `rotate_db_backups`, which swallows every error so a backup hiccup cannot
  block startup. Here, migrating without a snapshot would destroy the only copy
  of the pre-migration state — the precise outcome the mechanism exists to
  prevent. Since it only fires when a migration is actually pending, the
  availability cost is bounded to deploys that change the schema.

**2. A refusal to run older code against a newer DB.** `migrate` raises
`SchemaTooNewError` when `PRAGMA user_version` exceeds the build's
`CURRENT_VERSION`, naming both versions and the snapshot that would fix it.
Refusing to start beats a silent mixed-state boot.

Check it *before* swapping, so a bad rollback declines instead of crash-looping:

```bash
cd backend && uv run python scripts/check_schema_compat.py
# exit 0 = safe to start; 1 = a DB is ahead of this build; 2 = a named DB is missing
```

The script imports the same comparison the runtime guard uses rather than
reimplementing it, and reads `PRAGMA user_version` straight off the files — it
needs nothing running.

### Which migrations are reversible

**Reversible**, below, means: after the migration has run, an older build (one
whose `CURRENT_VERSION` is the pre-migration number) can be pointed back at the
*same file* — after resetting `PRAGMA user_version` — without losing data it
knew about. It does **not** mean a down-migration exists; none does.

Three classes:

- **Additive** — new column, table, or index only. The older build ignores it.
  Reversible.
- **Backfill** — writes rows, but only where the target was `NULL` or empty. No
  pre-existing value is destroyed, so nothing is lost; it is not *mechanically*
  undoable, because nothing records which rows were blank.
- **Destructive** — drops, deletes, or overwrites pre-existing values, or
  rebuilds a table. **Not reversible: the pre-migration snapshot IS the
  rollback.**

42 of the 61 are additive, 4 are backfills, and 15 are destructive.

| From → to | Class | What it does |
|---|---|---|
| v0 → v1 | Additive | `collocations.lemma` + index |
| v1 → v2 | **Destructive** | Splits FSRS state into `collocation_directions`; rebuilds `collocations`; drops `_collocations_v1`; synthesizes a production direction per row |
| v2 → v3 | **Destructive** | Rewrites `collocations.text` (strips the `(suffix)` into a new `disambig_key`) and recomputes every guid. The original `text` values do not survive |
| v3 → v4 | **Destructive** | Rebuilds `collocation_directions` / `media` / `collocation_tags` to repair FK targets. Every row is copied — no data loss — but the pre-repair tables are dropped |
| v4 → v5 | Additive | `last_rating` |
| v5 → v6 | Additive | `anki_due` |
| v6 → v7 | Additive | `grammar`, `note` |
| v7 → v8 | Additive | `source_sentence`, `source_lesson_id`, `source_line_index` |
| v8 → v9 | **Destructive** | `DROP TABLE pending_revlog` (+ index). Unused at the time, but the drop is unconditional |
| v9 → v10 | Additive | `last_review_time_ms` |
| v10 → v11 | Additive | `left`, `due_at` |
| v11 → v12 | **Destructive** | Nulls `last_review` on `state='new' AND reps=0` rows. The prior timestamps are gone |
| v12 → v13 | Additive | `prior_state`, `prior_left`, `prior_stability` |
| v13 → v14 | Additive | `anki_card_mod` |
| v14 → v15 | Backfill | `lemma = LOWER(text)` for single-word rows, `WHERE lemma IS NULL` |
| v15 → v16 | **Destructive** | Deletes phantom direction rows (the `_build_directions` auto-fill residue) |
| v16 → v17 | Additive | Index on `collocations.created_at` |
| v17 → v18 | Additive | `introduced_at` + index |
| v18 → v19 | Additive | `card_type` |
| v19 → v20 | Additive | `bury_kind`; its backfill writes only into that new column |
| v20 → v21 | Additive | `sentence_translation` |
| v21 → v22 | **Destructive** | Rebuilds `media` to drop the `kind` CHECK. All rows copied; old table dropped |
| v22 → v23 | **Destructive** | Appends `audio` to `collocations.dirty_fields` on matching rows — including non-empty ones |
| v23 → v24 | Backfill | Fills `due_at` from `due_date`, `WHERE due_at IS NULL`. `due_date` still exists at this version |
| v24 → v25 | **Destructive** | Drops `collocation_directions.due_date`. The clearest one-way door in the chain |
| v25 → v26 | Additive | `tt_revlog` table |
| v26 → v27 | Additive | `stability_replayed`, `fsrs_difficulty_replayed` |
| v27 → v28 | Additive | `lemma_key` |
| v28 → v29 | Backfill | Fills `grammar` for inflection clozes, `WHERE grammar IS NULL OR grammar = ''` |
| v29 → v30 | Additive | `ignored_lemmas` table |
| v30 → v31 | Additive | `known_prior_state`, `known_prior_stability`, `known_prior_due_at`, `fsrs_force_next` |
| v31 → v32 | **Destructive** | Drops `stability_replayed` / `fsrs_difficulty_replayed` |
| v32 → v33 | Additive | `article` |
| v33 → v34 | Additive | `extras` |
| v34 → v35 | **Destructive** | Rebuilds `collocation_directions` to add CHECK domains, and nulls out-of-domain `prior_state` / `bury_kind` |
| v35 → v36 | **Destructive** | Overwrites `word_count` to 1 for comma-separated spelling-variant fronts |
| v36 → v37 | Additive | `media.mtime_ns` + index on `collocations.anki_note_id` |
| v37 → v38 | Additive | `lesson_listens` table |
| v38 → v39 | Additive | `lesson_reviews` table |
| v39 → v40 | Additive | `tt_revlog.budget_neutral` |
| v40 → v41 | Additive | `pending_listen_grades` table |
| v41 → v42 | **Destructive** | Rebuilds `pending_listen_grades` to widen the UNIQUE key to `(lesson_id, collocation_id, direction)` |
| v42 → v43 | Additive | `collocations.base_collocation_id` + index — links a base cloze to the word whose production it carries |
| v43 → v44 | Additive | `collocations.image_unavailable_at` — the pre-stage's verdict that a word cannot be pictured, which the mint reads instead of fetching |
| v44 → v45 | Additive | `cloze_sentence_cache` — LLM-written cloze sentences for the closed-class words whose own notes carry no clozable example, written off the critical path because the mint makes no network call |
| v45 → v46 | **Destructive** | Deletes `media` rows whose collocation no longer exists — 8 on the Norwegian deck, debris from table rebuilds run under `PRAGMA foreign_keys = OFF`. Destructive by class, not by risk: the rows point at nothing, and the files they named are left on disk |
| v46 → v47 | Additive | `cloze_sentence_cache.sentence_translation` — a translation OF THE SENTENCE. Without it the mint had only the WORD's gloss in scope and wrote it into both slots of a cloze card's Back Extra (tunatale-ml06) |
| v47 → v48 | Backfill | Blanks the 18 cloze rows whose sentence gloss is a byte-for-byte copy of the word gloss, and marks `sentence_translation` dirty so the next sync rewrites their Anki Back Extra. Empty is the honest repair — a duplicated gloss reads as a translation of the sentence and is not |
| v48 → v49 | Additive | Adds `collocations.card_data` (TEXT, default `''`): a sentence card's authored content as JSON (tunatale-h0q3.42). Empty for every existing row; an older build ignores the column |
| v49 → v50 | Additive | Adds `collocations.sibling_group` (TEXT, nullable) and its index: the rows whose cards share one Anki note (tunatale-h0q3.55). Filled only for unlinked sentence rows, from their own `card_data`; every other row stays NULL. An older build ignores the column (it buries those rows one by one, as before) |
| v50 → v51 | Additive | Adds `collocation_directions.anki_ord` (INTEGER, nullable): the Anki card's `ord`, which the TEMPLATE new-card sort ranks by (tunatale-h0q3.60). NULL for every existing row until the next sync's pull writes it; a NULL is ranked by direction, as before. An older build ignores the column, and its `update_direction` leaves it untouched |
| v51 → v52 | Additive | Adds the `sentence_card_marks` table (`card_key` TEXT PRIMARY KEY, `created_at`): the lesson cards the learner turned off in Grade's New cards, which no mint makes again (tunatale-h0q3.66). TT-only, never synced. An older build ignores the table, and mints a turned-off card again at its next study pass |
| v52 → v53 | Additive | Adds the `audio_reports` table: a card's word take the learner said sounds wrong on the Review card, what they heard wrong, the take drawn to replace it and their verdict (tunatale-n4hj). TT-only, never synced, no foreign key (the labels outlive the card). An older build ignores the table and offers no report button |
| v53 → v54 | Additive | Adds `media.fingerprint` (TEXT, nullable): a picture's edge hash and colour thumbnail, so a LanGeek drawing another card already shows under other bytes is refused (tunatale-iiwm.15). **Deploy step:** run `uv run python scripts/prewarm_image_fingerprints.py --language <code> --db <url> --media-dir <media>` once per learner DB right after the migration, so no live path pays the first fill (measured on copies 2026-12-04: no 1,275 drawings in 79 s, ceb 641 in 40 s, users/2 ceb 468 in 29 s; a second run is a no-op). It exits 1 when any held drawing has no file under `--media-dir`, and leaves those rows unfilled for a rerun. Without it, the first LanGeek mint fills them in a worker thread, once (`''` for an unreadable file). An older build ignores the column and refuses exact bytes only, as before |
| v54 → v55 | Additive | Adds the `ui_word_latch` table (`collocation_id` → `collocations` ON DELETE CASCADE, `reached_at`): the words whose Understand card reached the UI switch line, so their labels stay in the target language through a lapse (tunatale-xqqz.4). TT-only, never synced, written only by `GET /api/ui-catalog/switched`. An older build ignores the table and shows every label in English |
| v55 → v56 | Additive | Adds the `ui_card_release` table (`card_key` PK, `released_on`, `action` in added/moved/present): which UI-label cards the sync's daily release has brought in, so it brings 3 a study day and never repeats one (tunatale-xqqz.4). TT-only, never synced, written only by the release phase of `run_full_sync`. An older build ignores the table and releases nothing |
| v56 → v57 | **Destructive** | `DROP TABLE pending_listen_grades` and `lesson_reviews`: the retired Mark-as-Listened popup's staged grades and "Check your work" completions (tunatale-5i1p.16; every live DB held 0 staged rows) |
| v57 → v58 | Additive | Adds the `production_requests` table (`collocation_id` PK, `requested_at`): words the learner asked, from the reader, to get a production card; the sync's production mint serves them first (tunatale-dvdm.4). TT-only, never synced. An older build ignores the table and mints only graduated words |
| v58 → v59 | Additive | Adds the `same_meaning_pairs` table (`language_code`, `kept`, `other`, `recorded_at`): word pairs the learner said share one meaning in the picture editor; the mint rule reads them beside `same_meaning.tsv` (tunatale-fau0.5). TT-only, never synced. An older build ignores the table and mints by the TSV alone |
| v59 → v60 | Additive | Adds the `dialogue_familiarity` table (`curriculum_id`, `day`, `familiarity` in learning/well/by_heart, `updated_at`): how well the learner says they know each dialogue, which decides how often a dialogues-only run plays it (tunatale-h0q3.119). TT-only, never synced. An older build ignores the table and has no such run |
| v60 → v61 | Additive | Adds `media.band`, `media.base_filename` and `media.base_sha256`: the sentence band drawn into a card's picture and the photo it was drawn on (tunatale-fau0.7). TT-only, NULL on every row with no band. An older build shows the banded picture as it is, offers no way to edit the line, and does not see that the photo under it is already shown |

`test_pre_migration_backup.py::TestReversibilityIsDocumented` fails if a new
migration lands without a row here, so the table cannot silently fall behind
`CURRENT_VERSION`.

### Restoring

```bash
# 1. Refuse-check the build you are rolling back to.
cd backend && uv run python scripts/check_schema_compat.py

# 2. If it refuses, restore the snapshot it names. Stop the app first.
cp ~/.tunatale/pre-migration-backups/tunatale_sl.pre-v41.db backend/tunatale_sl.db

# 3. Re-check: it should now report ok (or "pending", if you rolled forward again).
uv run python scripts/check_schema_compat.py
```

Copy the `.db` alone — see *Snapshots are self-contained* above.

**What this costs.** Restoring a pre-migration snapshot discards every write
made since that migration ran. For a destructive migration there is no better
option; for an additive one you do not need the snapshot at all — reset
`PRAGMA user_version` to the older build's number and the only thing lost is
whatever the new column held. Reach for the snapshot when the table above says
**Destructive**.
