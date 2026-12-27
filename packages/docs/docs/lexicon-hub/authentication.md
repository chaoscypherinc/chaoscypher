---
title: Authentication
description: Connect to Lexicon Hub to publish packages or access private content — login via CLI, web UI, or API token. Browsing public packages requires no account.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';
import CallingTheApi from '../_partials/_calling-the-api.md';
import PreviewBanner from "@site/src/components/PreviewBanner";

<PreviewBanner service="Lexicon Hub" />

# Authentication

Connect to Lexicon Hub to search, download, and publish knowledge packages.

:::tip

Browsing and downloading public packages does not require authentication. You only need to log in to publish packages or access private content.

:::

<CallingTheApi />

## Login

<Tabs>
<TabItem value="cli" label="CLI">


```bash
chaoscypher lexicon login
```

This starts the **Device Authorization** flow (recommended) — a browser window opens for secure authentication.

</TabItem>
<TabItem value="api" label="API">


```bash
# Start device authorization flow
curl -X POST "http://localhost/api/v1/lexicon/auth/device" \
  -H "Content-Type: application/json" \
  -d '{}'
```

</TabItem>
</Tabs>


## Authentication Methods

### Device Authorization (Recommended)

The default and most secure method. Uses OAuth 2.0 Device Authorization Grant (RFC 8628).

```bash
chaoscypher lexicon login
```

``` { .text .no-copy }
Lexicon Login

╭──────────── Browser Authentication ────────────╮
│                                                 │
│ To authenticate, visit:                         │
│                                                 │
│   https://lexicon.example.com/device?code=ABCD  │
│                                                 │
│ Code expires in 15 minutes.                     │
╰─────────────────────────────────────────────────╯

Open browser automatically? [Y/n]: y
Browser opened. Complete authentication there.

⠋ Waiting for browser authentication...

✓ Logged in as jane
  Lexicon: https://lexicon.example.com
  Credentials saved to: ~/.local/share/chaoscypher/settings.yaml
```

If you can't open a browser (e.g., SSH session), use `--no-browser` and copy the URL manually:

```bash
chaoscypher lexicon login --no-browser
```

### Token Authentication (CI/CD)

For automated pipelines, provide an API token directly:

<Tabs>
<TabItem value="cli" label="CLI">


```bash
chaoscypher lexicon login --token ghp_xxxxx
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl -X POST "http://localhost/api/v1/lexicon/auth/token" \
  -H "Content-Type: application/json" \
  -d '{"token": "eyJhbGciOiJIUzI1NiIs...", "username": "ci-bot"}'
```

</TabItem>
</Tabs>


## Check Status

Verify your current authentication state:

<Tabs>
<TabItem value="cli" label="CLI">


```bash
chaoscypher lexicon whoami
```

``` { .text .no-copy }
Logged in as: jane
  Lexicon: https://lexicon.example.com
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl "http://localhost/api/v1/lexicon/auth/status"
```

```json
{
  "authenticated": true,
  "username": "jane",
  "lexicon_url": "https://lexicon.example.com",
  "token_present": true
}
```

</TabItem>
</Tabs>


## Logout

<Tabs>
<TabItem value="cli" label="CLI">


```bash
chaoscypher lexicon logout
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl -X POST "http://localhost/api/v1/lexicon/auth/logout"
```

</TabItem>
</Tabs>


## Credential Storage

The login is stored in [`settings.yaml`](../getting-started/configuration.md) in the data directory, beside your other keys (permissions `0600` on Unix). `chaoscypher lexicon login` prints the exact path. The CLI and the web app share the login when they use the same data directory; a container has its own.

- **It belongs to one Hub.** The token is sent only to the Hub that issued it. Changing the Hub address in the settings removes the login, and logging in to another Hub makes that one the Hub in the settings.
- **It is one login for the whole installation.** Everybody who uses its web app, every API key and the background worker act on the Hub as that Hub user.
- **It is not sent unencrypted.** Over plain `http://` a login or token goes only to a Hub on this computer or a private network. Mesh VPN addresses (`100.64.0.0/10`) count as private.
- **It is not shown.** The web app and the API answer with the username only, and the token is masked in the settings, the logs and the diagnostics.
- **It can end.** When the token has expired or the Hub refuses it, the web app shows **Sign in again** and the CLI tells you to log in again. Public packages stay available meanwhile.
- **Logging out** removes it from `settings.yaml`. The Hub is not told, so the token itself stays valid there until it expires.

A copy of `settings.yaml` contains the token, as it contains your API keys. Database backups and exported packages do not.

To provide a token without a login, set both `CHAOSCYPHER_LEXICON__TOKEN` and `CHAOSCYPHER_LEXICON__SIGNED_IN_HUB` (the address of the Hub it is for). That token stays in use after a login, and the login tells you so.

:::note[Upgrading]

Up to version 0.8 the CLI stored the login in `auth.json` in the config directory. The first `lexicon`, `push`, `pull` or `compose` command moves it into `settings.yaml` and deletes the file. If your settings name a different Hub, the file stays and `chaoscypher lexicon whoami` tells you; log in again to replace it. A leftover `credentials.json` is never read and can be deleted.

:::

## Hub URL Configuration

By default, the CLI connects to `https://lexicon.chaoscypher.com`. To use a different Hub instance:

**Per-command:**

```bash
chaoscypher lexicon login --url https://lexicon.example.com
```

**Environment variable:**

```bash
export LEXICON_URL=https://lexicon.example.com
```

**Settings file** ([`settings.yaml`](../getting-started/configuration.md)):

```yaml
lexicon:
  url: https://lexicon.example.com
  api_path: /api/v1
  timeout: 60
```
