---
id: first-login
title: First login
description: Set the local operator password and sign in for the first time.
---

# First login

When you start Chaos Cypher for the first time, the UI redirects to `/setup` to run a three-step setup wizard.

## What the wizard covers

| Step | What you configure |
|---|---|
| **1. Account** | Username and password for the local operator account, and who may reach the installation |
| **2. LLM Provider** | Your LLM provider, model, and API key |
| **3. Embeddings** | Embedding provider, model, and dimensions |

With Ollama, step 2 asks how much GPU memory you have and fills in a chat, an extraction and a vision model for it. A model Ollama does not have yet shows a download button.

## Account rules

- **Username** — minimum 3 characters, maximum 64. Any string is valid.
  Stored as the local operator identity; forwarded to every API request as `X-Auth-User`.
- **Password** — minimum 8 characters, maximum 128.
  Hashed with bcrypt (12 rounds) and stored at `<data-dir>/credentials.json`.
  There are no complexity requirements beyond length.

## Steps

1. Open http://localhost (all-in-one) or http://localhost:3000 (dev).
2. The browser redirects to `/setup`.
3. **Step 1 — Account:** Enter a username and password (confirmed twice). Click **Create Account**.
   If a **setup code** is asked for, see [below](#the-setup-code). Leave *Let other computers on my home network reach this
   installation* unticked if you use Chaos Cypher on this computer only.
   The credential is created immediately; steps 2 and 3 use auth-gated endpoints.

   ![Setup wizard step 1 — create the local operator account](/img/screenshots/setup-account.png)

4. **Step 2 — LLM Provider:** Choose a provider and model (with Ollama: your GPU memory, which sets the models). Click **Continue**.
   **Test Connection** verifies the provider is reachable before you commit to it — for
   Ollama inside Docker, the pre-filled `http://host.docker.internal:11434` reaches an
   Ollama instance running on the host machine.

   ![Setup wizard step 2 — LLM provider with a successful Ollama connection test](/img/screenshots/setup-llm-provider.png)

5. **Step 3 — Embeddings:** Choose an embedding provider and model. Click **Finish**.

   ![Setup wizard step 3 — embedding provider, model, and dimensions](/img/screenshots/setup-embeddings.png)

6. You're redirected to the home page, signed in.

## Who can reach it

*Let other computers on my home network reach this installation* is not ticked by default.

- **Not ticked:** only the computer Chaos Cypher runs on can open it. Any other device is refused, before and after you sign in.
- **Ticked:** other computers on your home network can open it, and need your username and password. If this computer has a public internet address, that includes the internet.

Change it later under **Settings → General → Network access**, or in a terminal:

```bash
# container (add a restart: docker restart chaoscypher)
docker exec -u appuser chaoscypher cc-cortex network-access home-network

# pip or pipx install
chaoscypher network-access home-network
```

`this-computer` in place of `home-network` closes it again; without either the command shows the setting. This is also the
way back if you locked out the device you are on.

Environment variables win over the answer and the list of names: `CHAOSCYPHER_SECURITY__NETWORK_ACCESS`,
`CHAOSCYPHER_ALLOWED_HOSTS`, or `CHAOSCYPHER_SECURITY` for the whole section. If one of them contradicts what you choose,
the setup names it and creates no account. A variable can change a saved answer, but not take it away: one that leaves
no answer is ignored, with a warning in the log.

With a container, the published port decides first: see [Who can reach it](installation.md#who-can-reach-it).

## The setup code

Until the account exists, whoever opens the setup first could create it. So the setup asks for a code, unless it can tell
that you are on the same computer: without a container it sees that itself, with a container the start command says it
(`CHAOSCYPHER_PUBLISHED_ON=127.0.0.1`).

The code is in the container's log (`docker logs chaoscypher`, or `docker compose logs`) or in the terminal the server
runs in. `docker exec chaoscypher cc-cortex setup-code` shows it too. It works until the account is created. After ten
wrong codes in a minute from one address, further wrong ones are refused for a minute; the right one still works.

The log also shows an address with the code in it. The code is after the `#`, a part browsers do not send to the server.

For setting up with a script, choose a code of your own of 10 characters or more with `CHAOSCYPHER_SETUP_CODE`. Make it a
random one. The limit on wrong codes then holds for the right one too.

## Logout

Click your username in the top-right and choose **Logout**. This invalidates every outstanding session cookie. To wipe the credential store entirely, see [uninstalling](./uninstalling.md).

## Multi-device

Single-user model: one credential, used on every device. There is no per-device session beyond the browser cookie. Logging out from one device invalidates all sessions.

## Forgot the password?

The bcrypt hash is irrecoverable. Recovery means deleting `<data-dir>/credentials.json` and navigating to `/setup` to re-run the wizard. It asks who may reach the installation again, and may ask for a new [setup code](#the-setup-code). Existing data (sources, graph, chats) is unaffected — only the credential file is removed. Every browser that was signed in has to sign in again, and API keys have to be created again.
