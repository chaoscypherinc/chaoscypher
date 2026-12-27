---
title: Self-Hosted Threat Model
description: What Chaos Cypher defends against — and what it explicitly doesn't, in single-user self-hosted mode.
---

# Self-Hosted Threat Model

Chaos Cypher's all-in-one container is designed for **single-user self-hosted deployment** — typically a homelab, personal LAN, or a single VM behind a reverse proxy you control.

This page lists the threats Chaos Cypher defends against, the threats accepted by design, and how to harden further if your deployment shape diverges from the defaults.

## What Chaos Cypher Defends Against

- **Auth bypass via direct Cortex hits.** Cortex refuses any `X-Auth-User` header that doesn't come paired with the deployment-local edge-auth token. Direct port-8080 access (in dev compose, behind a misconfigured proxy, etc.) returns 401.
- **Session theft via stale cookies after logout.** Logout bumps `session_epoch`, invalidating every outstanding cookie for that user.
- **Prompt-injection-driven secret exfiltration.** [Model Context Protocol](https://modelcontextprotocol.io/) (MCP) file ingest is sandboxed to `/data/mcp`; the LLM cannot read anything under `/data/secrets/` (queue password, session secret, edge auth token, supervisor password, TLS material). Hidden files (dotfiles) and everything in hidden folders are explicitly rejected even inside the sandbox.
- **Container blast radius.** Cortex and Neuron run as `appuser` with `no-new-privileges`. The supervisor password file is root-only at `/data/secrets/supervisor_password` (`root:root 0600`), so an `appuser` process cannot read or rewrite the file; the value itself is exported into the environment of supervisord and its `cortex` and `neuron` children, which need it to reach supervisord's RPC endpoint, so any `appuser` process can read it from `/proc/<pid>/environ`. It is a local service credential, not a cross-tenant boundary — the supervisord socket is already `appuser`-reachable by design. Other deployment secrets under `/data/secrets/` are owned `root:appuser 0640` — readable by services that need them, but a compromised appuser process cannot tamper with them. Static nginx config lives in root-owned `/etc/nginx/conf.d`; only ephemeral runtime state lives in the appuser-writable `/run/chaoscypher/` dir.
- **Common archive attacks.** Archive extraction — the source-loader path for user uploads and the `.ccx` package import path — enforces path containment (`is_relative_to`), a total decompressed size cap, a member-count cap, and rejects symlinks, devices, and FIFOs. The two are separate implementations enforcing the same limits rather than one shared helper. Both caps are enforced **per extraction call**, not cumulatively: a nested archive gets a fresh budget, and nesting is bounded by `max_nesting_depth` (default 3) rather than by a cumulative byte ceiling. Database backups are plain SQLite file copies, not archives, so no extraction happens on restore.
- **Credential leaks via diagnostic exports.** Log files, compressed rotations included, are scrubbed before zipping: `Authorization` headers of any scheme, bearer tokens, values named as a password, secret, API key or token (`DB_PASSWORD=`, `"api_key": "…"`), the password in a connection string, and well-known key formats. A secret that stands alone in a sentence is not recognised, so read a bundle before you share it. Secret-bearing settings render as `"configured"` rather than partial reveals.
- **`dev_mode` shipping to production by accident.** Only the environment (`DEV_MODE=true`) can turn it on; `dev_mode` in `settings.yaml` is ignored with a warning. Cortex then refuses to start unless the operator has explicitly set `CHAOSCYPHER_ALLOW_DEV_MODE=1` to acknowledge.
- **CPU exhaustion through the API-key auth path.** nginx runs `/auth/verify` as an `auth_request` subrequest on every `/api/` request, so the `Authorization: Bearer` arm is reachable by any unauthenticated LAN host at the full permitted request rate. It does not bcrypt-scan stored hashes: each key is indexed by a keyed HMAC selector, so an unrecognised key is rejected after one hash computation and no bcrypt work. Keys minted before selectors existed are the one exception — until such a key has been presented once and migrated, it stays in a small scanned set, so revoke old keys you no longer use rather than leaving them to be scanned. On top of that, 5 failed bearer verifies from one client address within 60 seconds block that client's bearer attempts for 60 seconds. The nginx rate limit deliberately stays off this location — it fires on every legitimate `/api/` call too — so the cap lives in Cortex where it can be scoped to bearer *failures*: session-cookie verification and valid keys are never throttled. The throttle is per Cortex process and keys on the client address that the matching nginx config forwards; run Cortex behind an older edge config and it degrades to a single shared bucket (see [Upgrading](../getting-started/upgrading.md)) — bearer auth pauses for everyone for 60 seconds instead of for the offending address, which is a nuisance, not a bypass. The same degraded mode applies behind any *additional* proxy — a Cloudflare Tunnel, Caddy, or Tailscale Serve in front of nginx — because nginx then sees that proxy as `$remote_addr` and forwards the same address for every caller, so all callers again share one bucket; teaching nginx the true client address via `real_ip_header`/`set_real_ip_from` is future work.
- **Somebody else creating your account first.** Until the account exists, `POST /auth/setup` needs a one-time setup code from everybody who is not known to be on the same computer. The code is in the server's log or terminal, in no API answer and in no diagnostics export. See [Who can reach the installation](#who-can-reach-the-installation) for who is spared it.
- **DNS rebinding on URL import.** `POST /api/v1/sources/url` validates each hop and then dials the *resolved IP* it validated, carrying the original `Host` header and TLS SNI, so a name that re-resolves to an internal address between the check and the connection cannot redirect the fetch. Redirect targets are re-validated the same way. This closes the check-then-reconnect window that earlier releases listed as an accepted residual. Requests to your Ollama servers and the hub also go to the address that was checked, except through a proxy (`HTTP_PROXY`), which looks the name up itself.

## What Chaos Cypher Explicitly Doesn't Defend Against

These are pragmatic deferrals for the single-user self-hosted posture. The enterprise build addresses each.

| Threat | Why it is accepted | If you need protection |
|---|---|---|
| **A wrong `CHAOSCYPHER_PUBLISHED_ON`.** | The container cannot see where its port is published, so it believes the start command. If that names `127.0.0.1` beside a port that is open to the network, a device whose address the container engine hides can create the account without the setup code. | Give the variable the address from `-p`, or leave it out. |
| **Programs and other accounts on the same computer.** | "Only this computer" means the computer, not you: whoever has an account on it can open the page. They still need your password, except before the account exists. | Finish the setup right after the first start. |
| **Online password brute-force beyond bcrypt + nginx rate-limit.** | Account lockout would lock the owner out. Self-hosted single-user attacker doesn't get many guesses through `5r/m` + bcrypt. This applies to the **password login** route (`/api/v1/auth/login`) only. The API-key bearer path is a different shape — a `cc_live_` key is 192 bits of random, not a guessable secret — and is covered by the selector lookup and the per-client bearer throttle described above, not by this `5r/m` limit. | Set a 16+ char password; put the box behind a VPN or Tailscale; don't expose `0.0.0.0` without TLS. |
| **Tampered backup restores.** | The operator only restores backups they made themselves. | Verify backup file integrity out-of-band (e.g., compare `sha256sum` to a copy you trust). |
| **Disguised file uploads** (e.g. SVG-with-script labeled as PDF). | The operator uploads their own files. | Don't upload files you didn't create. |
| **Username enumeration via login timing.** | The operator knows the username. | N/A. |
| **Per-session cookie revocation list.** | Logout invalidates all sessions; the single-user model treats "log out" as "log out everywhere." | Use a different account for short-lived shared access. |
| **Windows file ACLs on `secrets/session_secret`.** | Windows is a development target only. | Run on Linux for any non-dev deployment. |
| **HTTP/2 / HSTS preload.** | Both only matter once TLS is on; the operator opts into TLS. | Enable TLS in Settings, then run a Mozilla Observatory check and tune the headers. |

## Who can reach the installation

The setup asks once: *Let other computers on my home network reach this installation*. It is not ticked by default. The answer is saved together with the account and counts from the next request on.

| Answer | Who is served | Who is refused |
|---|---|---|
| Not ticked (`this_computer`) | Callers on this computer, by a name on the allow-list (`localhost`) | Other host names (`421`); callers that are visibly another device or come through a proxy (`403`) |
| Ticked (`home_network`) | Also other computers (on a computer with a public internet address, the internet too), by address (`192.168.1.20`) or by a name on the allow-list | Names that are not on the list (`421`): DNS rebinding needs a name |
| Never asked (`unanswered`), an installation from before the question | As before: whoever uses a name on the allow-list, or everybody with `allow_external_access` | Other names (`421`) |

### What the app can and cannot see

- **Without a container** the server sees the caller's address, and with "this computer only" it listens on `127.0.0.1` alone. That is a real border.
- **In a container** the engine may hide the address: Docker and Podman give some callers the address of their own gateway. A caller with its own address from your network is refused. One that arrives with the engine's address cannot be told from you. There the **published port** is the border: `-p 127.0.0.1:80:80`.
- **`CHAOSCYPHER_PUBLISHED_ON` is a statement, not proof.** The app cannot check it. It opens nothing and lets nobody in who would be refused otherwise. All it does is spare the setup code, when it names a loopback address and the caller uses `localhost`, shows no other device's address and came through no proxy.
- **`X-Forwarded-For` proves nothing.** Anybody can send it. A forwarding header only ever takes trust away: the caller then counts as another computer. The one exception is the `X-Real-IP` of the container's own nginx, which carries the secret edge token.
- **A proxy, tunnel or VPN gateway on the same computer** that adds no forwarding header and asks for `localhost`, as some do by default, looks like this computer. Whoever comes through it is then spared the setup code too, and could create your account. Finish the setup before you start such a proxy. Give such a setup the answer "home network" and a strong password, and do not count on "this computer only".

### Before the account exists

The setup page opens under any name, so that a server without a screen can be set up from a laptop. Creating the account from there needs the [setup code](../getting-started/first-login.md#the-setup-code). It has 10 random characters (49 bits), is made once, is kept in a file only the server can read, and is deleted when the account exists.

After 10 wrong codes in a minute from one address, further wrong ones get a `429`. The right code passes, because callers can share one address in a container, and somebody's guesses must not lock you out. So the limit does not slow down a guesser who goes on; the 49 bits do. A code you chose with `CHAOSCYPHER_SETUP_CODE` may be weaker, so there the limit holds for the right code too.

### Changing the answer

*Settings → General → Network access* changes it at once. With more than one web server process (`services.uvicorn_workers`), the others follow only after a restart. It asks first if you would lock out the device you are on, and the API refuses such a change unless you say that you mean it. A reset of the settings keeps the answer. In a terminal, `cc-cortex network-access` (container) or `chaoscypher network-access` changes it with a restart; that is also the way back.

Installations from before the question keep the switch they had. It turns the check of host names off, and with it the protection against DNS rebinding. Choosing one of the two answers replaces it.

## Hardening checklist for the home network

If other computers may reach the installation:

1. **Set up on this computer, or with the setup code.** Do not set `CHAOSCYPHER_PUBLISHED_ON=127.0.0.1` beside a port that is open to the network.
2. **Set a 16+ char password** at `/setup` (the minimum is 8).
3. **Turn TLS on** under **Settings → General → TLS / HTTPS**; without it, your password crosses the network in the clear.
4. **From outside your home, use a VPN** such as WireGuard or Tailscale. The installation is designed for a small trusted network, not for the open internet.
5. **Restrict `/api/v1/health` to your monitoring source** with a dedicated nginx `allow … ; deny all;` block if you don't want LAN scanners to fingerprint your stack. (Note: unauthenticated `/health` returns only `{healthy, status}` — the detailed per-subsystem payload requires auth.)
6. **Rotate the API keys** you've minted (`/api/v1/auth/keys`) on a cadence that matches your threat model.

A refused browser sees a page that says what to do; API clients receive the `{error, message, details}` JSON envelope.

## Diagnosing auth misconfiguration

If nginx's `auth_request` is misconfigured, `X-Auth-User` may not arrive at Cortex, producing silent 401 storms. Hit `GET /api/v1/health/auth` for diagnostics (Cortex itself requires no auth for it, but through nginx it sits behind `auth_request` like every `/api/` route, so call it while signed in, with an API key, or directly on Cortex's port):

```json
{
  "x_auth_user_present": false,
  "recent_failed_attempts": 142,
  "last_failure_at": "2026-05-06T18:32:11.000000+00:00"
}
```

When `recent_failed_attempts` is non-zero on requests that should be authenticated, the nginx `auth_request` forward isn't reaching Cortex. Check your nginx logs and verify the `auth_request` directive points to the correct upstream and that the edge-auth token is set.

Note: `x_auth_user_present` reflects the **current** request only — hit the endpoint while also making an authenticated API call to compare the two states.

## Reporting issues

Security issues: see `SECURITY.md` in the repo root.

## See also

- [API reference: Authentication](../reference/api/auth.md) — login, logout, API key management, and the nginx auth_request flow
- [Security: Plugin trust model](./plugin-trust.md) — what user-installed plugins can do and how to restrict them
