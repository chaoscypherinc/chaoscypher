---
title: Lexicon Hub CLI
description: Authenticate with Lexicon Hub and manage knowledge packages from the CLI — login, search, download, and publish CCX packages using chaoscypher lexicon.
---

# Lexicon Hub

The `lexicon` command group manages authentication and packages on the Lexicon Hub registry.

```bash
chaoscypher lexicon --help
```

---

## Authentication

### Login

```bash
chaoscypher lexicon login
```

Authenticates with Lexicon Hub. The default flow uses **OAuth Device Authorization (RFC 8628)**, which opens a browser for secure authentication without entering credentials in the terminal.

#### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--url` | `-u` | Lexicon Hub URL (default: `lexicon.url` from settings, which `LEXICON_URL` overrides). Logging in to another Hub stores its URL in the settings, for the web app too |
| `--token` | `-t` | API token for CI/automation (skips interactive auth) |
| `--no-browser` | | Don't auto-open the browser; copy URL manually |

#### Device Authorization Flow (Default)

The recommended authentication method. A device code is generated and the user completes authentication in the browser.

```bash
chaoscypher lexicon login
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
  Credentials saved to: /home/jane/.local/share/chaoscypher/settings.yaml

You can now use:
  chaoscypher pull <package>            - Download packages
  chaoscypher push                      - Upload packages
  chaoscypher lexicon search <query>    - Search packages
```

#### Token Auth (CI/Automation)

Use `--token` to provide an API token directly, bypassing the interactive flow.

```bash
chaoscypher lexicon login --token ghp_xxxxx
Username (for display): ci-bot
✓ Logged in as ci-bot
  Lexicon: https://lexicon.chaoscypher.com
  Credentials saved to: /home/jane/.local/share/chaoscypher/settings.yaml
```

---

### Logout

```bash
chaoscypher lexicon logout
```

Removes the login from the settings, for the web app on the same data directory too.

```bash
chaoscypher lexicon logout
✓ Logged out (jane)
  Credentials removed from: /home/jane/.local/share/chaoscypher/settings.yaml
```

If no credentials are stored:

```bash
chaoscypher lexicon logout
Not logged in.
```

---

### Check Identity

```bash
chaoscypher lexicon whoami
```

Shows the currently authenticated user and the Lexicon Hub URL.

```bash
chaoscypher lexicon whoami
Logged in as: jane
  Lexicon: https://lexicon.example.com
```

If not authenticated:

```bash
chaoscypher lexicon whoami
Not logged in.

Use 'chaoscypher lexicon login' to authenticate.
```

---

## Package Management

### Search Packages

```bash
chaoscypher lexicon search <QUERY>
```

Searches the Lexicon Hub for packages matching the query. The search covers package names, descriptions, and tags.

#### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--limit` | `-n` | Maximum results to show (default: `20`) |
| `--tag` | `-t` | Add tag terms to the search query (can be repeated) |
| `--author` | `-a` | Filter the returned results by author username (applied after `--limit`) |
| `--sort` | `-s` | Sort results: `relevance` (default), `downloads`, `stars`, `newest`, `updated`, `name` |

#### Examples

```bash
chaoscypher lexicon search "medical ontology"
Searching Lexicon Hub: medical ontology

            Found 3 package(s)
┏━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┓
┃ Package             ┃ Version ┃ Owner   ┃ Description                        ┃ Downloads ┃
┡━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━┩
│ medical-ontology    │ 2.1.0   │ john    │ Comprehensive medical terminology  │      3.2k │
│ clinical-terms      │ 1.0.3   │ sarah   │ Clinical terminology knowledge...  │       890 │
│ pharma-entities     │ 0.9.1   │ john    │ Pharmaceutical entity definitions  │       412 │
└─────────────────────┴─────────┴─────────┴────────────────────────────────────┴───────────┘

Install with: chaoscypher pull john/medical-ontology
```

Search with filters:

```bash
chaoscypher lexicon search "nlp" --author john --sort downloads
chaoscypher lexicon search "research" --tag biomedical --limit 10
```

---

### List Installed Packages

```bash
chaoscypher lexicon list
```

Lists locally installed and cached packages (`.ccx` files in the packages directory).

#### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--all` | | Show each package's file path in the table |
| `--format` | `-f` | Output format: `table` (default), `json`, `simple` |

#### Table Format (Default)

```bash
chaoscypher lexicon list
Installed Packages

Packages directory: /home/jane/.local/share/chaoscypher/packages

┏━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━┓
┃ Package             ┃    Size ┃ Path ┃
┡━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━┩
│ medical-ontology    │  245.3KB│      │
│ research-corpus     │  1.2MB  │      │
│ nlp-toolkit         │   89.7KB│      │
└─────────────────────┴─────────┴──────┘

Total: 3 package(s)
```

#### JSON Format

```bash
chaoscypher lexicon list --format json
[
  {
    "name": "medical-ontology",
    "path": "/home/jane/.local/share/chaoscypher/packages/medical-ontology.ccx",
    "size": 251187
  },
  {
    "name": "research-corpus",
    "path": "/home/jane/.local/share/chaoscypher/packages/research-corpus.ccx",
    "size": 1258291
  }
]
```

#### Simple Format

```bash
chaoscypher lexicon list --format simple
medical-ontology
research-corpus
nlp-toolkit
```

When no packages are installed:

```bash
chaoscypher lexicon list
Installed Packages

Packages directory: /home/jane/.local/share/chaoscypher/packages

No packages installed yet.

To install packages:
  chaoscypher pull <package>
```

---

### Package Info

```bash
chaoscypher lexicon info <PACKAGE>
```

Shows detailed information about a package from the Lexicon Hub or a local `.ccx` file.

`PACKAGE` can be:

- A hub package in `owner/name` format (e.g., `john/medical-ontology`)
- A local file path with the `--local` flag (e.g., `./my-package.ccx`)

#### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--version` | `-v` | Show info for a specific version |
| `--local` | `-l` | Show info for a local `.ccx` file instead of a hub package |

#### Hub Package Info

```bash
chaoscypher lexicon info john/medical-ontology
Package: john/medical-ontology

╭───────────────── Package Info ─────────────────╮
│ medical-ontology                               │
│ Version: 2.1.0                                 │
│ Owner: john                                    │
│ Comprehensive medical terminology ontology     │
╰────────────────────────────────────────────────╯

Details:
  Conformance: ccx-core
  Signed: no
  Downloads: 3,200
  Stars: 48
  Versions: 5
  Created: 1750415400000
  Updated: 1768918920000

To install:
  chaoscypher pull john/medical-ontology
```

Specific version:

```bash
chaoscypher lexicon info john/medical-ontology --version 1.2.0
```

#### Local File Info

```bash
chaoscypher lexicon info ./my-package.ccx --local
Package: my-package.ccx

╭───────────── Package Info ─────────────╮
│ my-package.ccx                         │
│ Compressed: 245.3 KB                   │
│ Uncompressed: 1.2 MB                   │
╰────────────────────────────────────────╯

Files: (12 total)
  - mimetype
  - manifest.json
  - context.jsonld
  - knowledge.jsonld
  - graphs/chaoscypher.templates.jsonld
  ... and 7 more

Archive size: 245.3 KB
```

---

### Download a Package

```bash
chaoscypher lexicon pull <PACKAGE>
```

Downloads a package from the Lexicon Hub. `PACKAGE` should be in `owner/name` format or just `name` for official packages.

The file is saved in the packages directory, so [`lexicon list`](#list-installed-packages) shows it and [`lexicon remove`](#remove-a-package) deletes it. `graph package load` and `mount` accept its file name from any folder. With `--output` the file is saved there instead, and those commands do not see it.

#### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--version` | `-v` | Specific version to pull (default: latest) |
| `--force` | `-f` | Overwrite existing files |
| `--output` | `-o` | Output directory (default: the packages directory) |
| `--extract` | `-x` | Also unpack it, into the `--output` directory or the current one |

#### Examples

```bash
chaoscypher lexicon pull john/medical-ontology
Pulling package: john/medical-ontology
  Version: latest
  Output: /home/jane/.local/share/chaoscypher/packages

Downloading john/medical-ontology... ━━━━━━━━━━━━━━━━━━━━━ 245.3KB

✓ Downloaded john/medical-ontology v2.1.0
  File: /home/jane/.local/share/chaoscypher/packages/john-medical-ontology.ccx
  Size: 245.3 KB

Next steps:
  chaoscypher graph package load /home/jane/.local/share/chaoscypher/packages/john-medical-ontology.ccx
  chaoscypher mount /home/jane/.local/share/chaoscypher/packages/john-medical-ontology.ccx
```

Download a specific version and extract:

```bash
chaoscypher lexicon pull john/medical-ontology --version 1.2.0 --extract --output ./packages/
Pulling package: john/medical-ontology
  Version: 1.2.0
  Output: ./packages/

Downloading john/medical-ontology... ━━━━━━━━━━━━━━━━━━━━━ 198.1KB

✓ Downloaded john/medical-ontology v1.2.0
  File: packages/john-medical-ontology-1.2.0.ccx
  Size: 198.1 KB

Extracting to packages/john-medical-ontology...
✓ Extracted to packages/john-medical-ontology

Next steps:
  chaoscypher graph package load packages/john-medical-ontology-1.2.0.ccx
  chaoscypher mount packages/john-medical-ontology-1.2.0.ccx
```

The extracted directory is for inspection only — `graph package load` and `mount` read the `.ccx` archive.

If the file already exists:

```bash
chaoscypher lexicon pull john/medical-ontology
✗ File already exists: /home/jane/.local/share/chaoscypher/packages/john-medical-ontology.ccx
Use --force to overwrite
```

---

### Upload a Package

```bash
chaoscypher lexicon push <PATH>
```

Uploads a package to the Lexicon Hub. `PATH` must be a pre-built `.ccx` archive file (build one with `chaoscypher graph package export`). Directories are not accepted.

Requires authentication. Run `chaoscypher lexicon login` first.

#### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--message` | `-m` | Release message |
| `--public` / `--private` | | Package visibility (default: `--public`) |
| `--file-names` / `--no-file-names` | | Whether documents without a title keep the file name they are named by (default: `--file-names`). The command lists them before it asks; `--no-file-names` leaves the names out of the upload. File names on the entities of a package from 0.8 or earlier are always removed, or listed when the package is signed |
| `--force` | `-f` | Skip confirmation prompt |

#### Examples

Upload a `.ccx` file:

```bash
chaoscypher lexicon push ./my-package.ccx
Pushing package: my-package
  File: my-package.ccx
  Size: 245.3 KB
  Visibility: Public

Proceed with upload? [Y/n]: y

Uploading my-package... ━━━━━━━━━━━━━━━━━━━━━ 245.3 KB

✓ Upload queued for my-package v1.0.0
  Status: queued
  Job ID: job_1a2b3c

Once processing completes, share with:
  chaoscypher pull my-package
```

Upload with a release message:

```bash
chaoscypher lexicon push ./my-package.ccx --message "Major update" --private
Pushing package: my-package
  File: my-package.ccx
  Size: 312.7 KB
  Visibility: Private
  Message: Major update

Proceed with upload? [Y/n]: y

Uploading my-package... ━━━━━━━━━━━━━━━━━━━━━ 312.7 KB

✓ Upload queued for my-package v1.0.0
  Status: queued
  Job ID: job_4d5e6f

Once processing completes, share with:
  chaoscypher pull my-package
```

The hub processes uploads asynchronously — the push returns as soon as the
upload is queued, and the package becomes visible once processing completes.

---

### Remove a Package

```bash
chaoscypher lexicon remove <PACKAGE>
```

Removes a package file from the packages directory. This does not remove it from the Lexicon Hub, or from a database it was imported into.

`PACKAGE` is `owner/name`, or a name as `lexicon list` shows it. When more than one file of a package is installed, the command lists them and asks for `--version`, `--all`, or one file name.

#### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--version` | `-v` | Remove a specific version only |
| `--all` | | Remove every installed version |
| `--force` | `-f` | Skip confirmation prompt |

#### Examples

```bash
chaoscypher lexicon remove john/medical-ontology
Package to remove: john/medical-ontology
  → /home/jane/.local/share/chaoscypher/packages/john-medical-ontology.ccx

Are you sure you want to remove? [y/N]: y
✓ Package removed successfully
```

Remove a specific version:

```bash
chaoscypher lexicon remove john/medical-ontology --version 1.2.0
```

Remove without confirmation:

```bash
chaoscypher lexicon remove my-package --force
```

---

## Quick Commands

The top-level `pull` and `push` commands are shortcuts that map directly to their `lexicon` counterparts:

```bash
# These are equivalent:
chaoscypher pull john/medical-ontology
chaoscypher lexicon pull john/medical-ontology

# These are equivalent:
chaoscypher push ./my-package.ccx
chaoscypher lexicon push ./my-package.ccx
```

All options and flags work identically with both forms.
