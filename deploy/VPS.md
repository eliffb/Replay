# Running Replay on a small server

The production compose file, behind HTTPS and a token, on one cheap Linux
server. It was run this way on an Oracle Cloud Always Free Arm VM (Ubuntu 24.04,
2 vCPU, 12 GB, Amsterdam) with a free DuckDNS name: the stack started, the
certificate was issued, a mock run and real Claude runs (one with approval)
succeeded, the SDK worked over HTTPS with the token, and a backup restored.
The whole stack used about 420 MB of RAM when idle.

## What you need
- A Linux server with 2 GB or more (1 vCPU is enough; the image builds for
  both x86 and Arm). Hetzner CX/CAX plans or Oracle's Always Free Arm VM both
  work; Oracle's free Arm capacity is sometimes "out of capacity" and its limits
  have been reported to change, so check the console.
- A domain name pointing at the server's public IP. A free DuckDNS subdomain
  is enough: Caddy gets the certificate by itself.
- Ports 80 and 443 reachable from the internet.

## Pitfalls met on Oracle Cloud
- **Pick the image version yourself.** The default Ubuntu image can be 20.04
  (out of support). Choose 24.04 under *Change image*.
- **Shape size.** Check that the OCPU field says what you meant: a typo such as
  `20` instead of `2` goes beyond the free limit. For 12 GB with 2 OCPU, set the
  OCPU first, then the memory.
- **Network first.** The "new VCN" shortcut in the instance form can refuse the
  public IP switch. Create the network with *Networking, Virtual cloud networks,
  Start VCN Wizard, Create VCN with Internet Connectivity*, then pick its public
  subnet.
- **Two firewalls.** Open 80 and 443 in the subnet's Security List *and* on the
  machine: the Oracle Ubuntu image ends its iptables chain with a REJECT rule.
  ```bash
  sudo iptables -I INPUT 5 -p tcp --dport 80 -m state --state NEW -j ACCEPT
  sudo iptables -I INPUT 5 -p tcp --dport 443 -m state --state NEW -j ACCEPT
  sudo apt-get install -y iptables-persistent && sudo netfilter-persistent save
  ```
- **DuckDNS fills in your own IP.** Its form pre-fills the visitor's address:
  type the server's public IP, and check it with `nslookup <name>.duckdns.org`.

## Steps
```bash
# on the server (Ubuntu): updates, Docker, the code
sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get -y install unattended-upgrades git curl
curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker "$USER"
git clone https://github.com/eliffb/Replay.git && cd Replay
cp .env.prod.example .env.prod && chmod 600 .env.prod
```
Edit `.env.prod`:
```
POSTGRES_PASSWORD=<a long random password>      # openssl rand -hex 16
REPLAY_API_TOKEN=<a long random token>          # openssl rand -hex 24
REPLAY_DOMAIN=replay.example.com
LLM_PROVIDER=anthropic                          # or gemini / openai; add that key
ANTHROPIC_API_KEY=...
```
```bash
docker compose --env-file .env.prod -f docker-compose.prod.yml -f docker-compose.caddy.yml up -d --build --wait
```
The first build takes a few minutes. Open `https://replay.example.com/panel`.
The browser asks for a password: that is `REPLAY_API_TOKEN` (the user name is
ignored). The SDK and curl send it as `Authorization: Bearer <token>`:
```bash
REPLAY_API_URL=https://replay.example.com REPLAY_API_TOKEN=... uv run replay runs list
```
Check it: `/panel` without a token must answer 401; a run with a real model:
`docker compose ... exec -T api replay llm check <model>`.

## Backups
```bash
mkdir -p ~/backups
(crontab -l 2>/dev/null; echo '15 3 * * * cd ~/Replay && sg docker -c "bash deploy/backup.sh" >> ~/backups/backup.log 2>&1') | crontab -
```
`deploy/backup.sh` writes a compressed dump and keeps seven days. A dump that
is nearly empty is thrown away and reported as a failure. Restoring was tried
into a scratch database: the run count matched. The backups live on the same
disk as the data: see *Off-site backups*.

## Off-site backups
The server keeps its own backups, which die with the server. Copy them to your
own computer: `deploy/pull-backups.sh` pulls the new files over SSH, checks
that each is a readable gzip and keeps 30 days there.
```bash
REPLAY_SSH=ubuntu@<server ip> REPLAY_SSH_KEY=~/.ssh/<your key> bash deploy/pull-backups.sh
```
Run it by hand now and then, or on a schedule (Windows: Task Scheduler running
`bash deploy/pull-backups.sh`; Linux and macOS: cron). It only works while your
computer is on, so it is a second copy, not a service. The dumps hold prompts
and results: keep them where only you can read them.

## An alarm when the server is down
`.github/workflows/uptime.yml` looks at the server from GitHub every 15
minutes: the API answers over HTTPS with a valid certificate, the database
answers (with a token), and the token is still required. A failed run is the
alarm: GitHub emails whoever last edited the schedule, if Actions notifications
are on. Nothing runs until you set, in the repository's *Settings, Secrets and
variables, Actions*:
- variable `REPLAY_URL` = `https://replay.example.com`
- secret `REPLAY_API_TOKEN` = the token (optional; it adds the database check)

GitHub may delay scheduled runs by several minutes and turns them off after 60
days without any push to a public repository. It cannot tell you that a worker
died while the API is up; look at the panel for that.

## One token per person
Instead of one shared secret, give each person their own in `.env.prod`:
```
REPLAY_API_TOKENS=alice:<openssl rand -hex 24>,bob:<openssl rand -hex 24>
```
The name behind the token is who is acting. When someone answers an approval
the record says who really did, whatever the client wrote in `decided_by`, and
runs, approvals and requeues are logged with the name. To take someone out,
delete their entry and restart the API. These are named secrets, not accounts:
no roles (everyone can do everything), no expiry, no password reset.

## What protects it, and what does not
- Only Caddy listens publicly. The API still publishes `127.0.0.1:8000` only.
- Every request but `/healthz` needs a token (shared, or one per person). There
  are no roles and no rate limiting.
- The model keys are in the worker's environment. Anyone who can run commands
  on the server can read them. Use keys with a spending limit set at the
  provider. Any setting also accepts a `_FILE` form (a Docker secret), not
  wired into the compose files yet.
- Security updates install themselves (`unattended-upgrades`). Outside checks
  tell you when the API is down; nothing watches the workers or the disk.
