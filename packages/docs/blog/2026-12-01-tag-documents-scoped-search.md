---
slug: tag-documents-scoped-search
title: "Tag Your Documents, Then Ask Only Those — Scoped Search in 10 Minutes"
authors: [denis]
tags: [graphrag, selfhosted, opensource, ai]
date: 2026-12-18
draft: false
description: Add two small sets of documents under two tags, ask a question they answer differently, then ask it again scoped to one tag — from the CLI, from chat and over MCP — and see that a tag matching nothing returns nothing, never everything.
---

You keep last year's handbook and this year's handbook in the same knowledge base, because sometimes you need both. Then someone asks "how long is the refund window?" and the answer comes back as a blend of two policies, one of which no longer applies.

The fix is to say which documents a question is about. Chaos Cypher lets you put tags on documents and then search, chat or query over MCP inside just those tags. This walkthrough builds the situation above on purpose, asks the question across everything, and then asks it again inside one tag, from three places. It takes about ten minutes on your machine.

<!-- truncate -->

## What you'll have at the end

- Two sets of documents, each under its own tag
- The same question answered across everything, then from one tag only — in the terminal, in chat and over MCP
- Proof that a tag no document carries returns nothing, rather than quietly searching everything
- The tag rule, in one line

## Before you start

You need **Python 3.14**, [pipx](https://pipx.pypa.io/) and [Ollama](https://ollama.com/). Install the CLI:

```bash
pipx install chaoscypher-cli
```

If 3.14 is not your default interpreter: `pipx install --python python3.14 chaoscypher-cli`.

![Terminal showing chaoscypher --help with the setup, source, graph, chat, lexicon and mcp commands](/img/screenshots/cli-overview.png)

The CLI is a complete install, not a client for a server: it keeps its own database under your user data directory. Point it at Ollama once, and pull the models it names:

```bash
chaoscypher setup --provider ollama
chaoscypher health
```

The wizard picks a chat, extraction and embedding model to suit your GPU and lists them in its **Configuration Complete** panel; `ollama pull` each one, and `health` confirms everything connects.

*In plain terms: install one command-line tool, point it at your local models, and you have a private knowledge base.*

## Step 1 — Two small document sets (2 minutes)

Make two folders, one handbook each. They say different things about the same subject on purpose:

```bash
mkdir -p handbook-2025 handbook-2026

cat > handbook-2025/refunds.md <<'EOF'
# Refunds (2025 handbook)
Customers may request a full refund within 30 days of purchase.
Refunds are issued to the original payment method by the support team.
EOF

cat > handbook-2025/support-hours.md <<'EOF'
# Support hours (2025 handbook)
Support answers email Monday to Friday, 9am to 5pm.
EOF

cat > handbook-2026/refunds.md <<'EOF'
# Refunds (2026 handbook)
Customers may request a full refund within 14 days of purchase.
After 14 days, the billing team can offer store credit instead.
EOF

cat > handbook-2026/support-hours.md <<'EOF'
# Support hours (2026 handbook)
Support answers chat and email every day, 8am to 8pm.
EOF
```

Swap in your own files if you like — any two groups of documents that answer one question differently will do.

## Step 2 — Add each set under its own tag (2 minutes, then wait)

```bash
chaoscypher source add ./handbook-2025/ --tag handbook:2025 -y
chaoscypher source add ./handbook-2026/ --tag handbook:2026 -y
```

`--tag` labels every file the command adds, and you can repeat it for several tags (`--tag handbook:2026 --tag policy`). `-y` accepts the auto-detected extraction packs instead of stopping to ask once per file. Each file is indexed (split into chunks and embedded — searchable from here on) and then extracted into the graph by your local model.

Check what you have, one tag at a time:

```bash
chaoscypher source list --tag handbook:2026
```

Only the two 2026 files come back, and because they carry tags the table gains a **Tags** column. To change a document's tags later, use `source tag`:

```bash
chaoscypher source tag <source_id> --add policy
chaoscypher source tag <source_id> --remove policy
```

It prints the document's tags after the change, for example `Tags of if_a1b2c3d4e5f6: handbook:2026, policy`.

*In plain terms: each document now carries a label saying which set it belongs to.*

## Step 3 — Ask across everything, then ask one tag (2 minutes)

First, the question with no scope:

```bash
chaoscypher source search "refund window"
```

![Terminal showing chaoscypher source search for Napoleon with two scored results in a table](/img/screenshots/cli-search.png)

*(The screenshot is from another database; yours has the same table shape.)*

Results come from both handbooks: the 30-day rule and the 14-day rule, side by side. That is correct — you asked everything — but it is not what you meant.

Now ask inside one tag:

```bash
chaoscypher source search "refund window" --tag handbook:2026
```

Only the 2026 handbook answers. Several tags work too: repeat `--tag`, and choose whether a document must carry **any** of them (the default) or **all** of them with `--match all`:

```bash
chaoscypher source search "refund window" --tag handbook:2026 --tag policy --match all
```

The scope is applied **inside** the search, before the result limit, not as a filter on whatever came back. So a scoped search returns a full page of matches from the tagged documents, instead of the few that happened to survive an unscoped top-20.

*In plain terms: add `--tag` and the search only looks at the documents carrying it.*

## Step 4 — Ask in chat, scoped to a tag (1 minute)

The same scope works for a conversation:

```bash
chaoscypher chat -t handbook:2026 "How long do customers have to ask for a refund?"
```

The CLI prints `Scoped to 2 source(s)` before the answer, and the model answers from the 2026 documents only. Drop `-t` and ask again to see the difference. You can combine a tag with specific sources (`-s <source_id> -t handbook:2025`); the two scopes are merged.

*In plain terms: `-t` tells chat which shelf of your library to read from.*

## Step 5 — Ask over MCP, scoped to a tag (2 minutes)

Serve the same database to an MCP client such as Claude Code:

```bash
claude mcp add chaoscypher -- chaoscypher mcp
```

The read-mode tools include `list_documents`, `search_chunks` and `graphrag_search`, and all three take `tags` and `match`. Ask your agent to look only at the 2026 handbook and it can call:

```text
search_chunks(query="refund window", tags=["handbook:2026"])
```

Every chunk that comes back is from a 2026 document, and carries its `source_title` beside the file name. `graphrag_search` is stricter still under a tag scope: the graph entities and relationships it uses all come from tagged documents, never from an entity you made by hand or a relationship only an untagged document states. `list_documents(tags=["handbook:2026"])` answers which documents those are, with each one's title, one-line summary, tags and date added.

With `chaoscypher mcp --mode write`, the agent also gets `tag_document`, so it can file what it reads: `tag_document(source_id="…", add=["policy"])` answers with the document's tags after the edit.

*In plain terms: your AI assistant can ask the same scoped question, and only gets answers from the documents you tagged.*

## Step 6 — A tag that matches nothing returns nothing (1 minute)

This is the part worth checking before you trust any scoped search. Ask inside a tag that no document carries:

```bash
chaoscypher source search "refund window" --tag handbook:2024
```

```text
Searching: refund window (hybrid mode)
No results found.
```

Nothing — not a fallback to everything. The same holds over MCP: a `search_chunks` or `graphrag_search` scope no document carries returns no chunks (`graphrag_search` says so with `retrieval_stats.scope_empty: true`).

Chat goes one step further and refuses to start. A tag that exists but sits on no document gets:

```text
Error: No sources carry the requested tag(s); refusing to chat unscoped.
```

and a tag name that does not exist at all gets `Error: Unknown tag(s): …` followed by the tags you do have. Either way, the conversation never silently widens to your whole knowledge base.

*In plain terms: a scope that matches nothing gives you an empty answer or a refusal, never a blended one.*

## Under the hood

```mermaid
flowchart LR
  Q["Question + tags"] --> R["Tag rule<br/>trim, lower-case, check"]
  R -->|refused| X["Error with the rule's message"]
  R --> S["Documents carrying<br/>any / all tags"]
  S -->|none| E["Empty result<br/>(chat: refused)"]
  S --> H["Hybrid search<br/>inside those documents"]
  H --> L["Limit applied last"]
```

Tags are resolved to documents first, and the search — keyword and vector together — runs inside that set, so the limit counts only matches from tagged documents. An empty set short-circuits to an empty result rather than to "no filter".

*In plain terms: the tag decides where to look before the search starts, not which results to hide after it ends.*

## The tag rule, in one line

A tag is trimmed and lower-cased, then must use only `a-z`, `0-9`, `:`, `_` and `-`, start with a letter or digit, and be at most 64 characters — so `Research` and ` research ` are the same tag `research`, and `Work Docs` is refused with the rule's own message rather than quietly rewritten. A document carries at most 32 tags. The same rule applies everywhere a tag is given: the web UI, the API, the CLI, MCP and package import.

## Try it yourself

```bash
# 1. Install (Python 3.14) and point at Ollama
pipx install chaoscypher-cli
chaoscypher setup --provider ollama

# 2. Add two document sets under two tags
chaoscypher source add ./handbook-2025/ --tag handbook:2025 -y
chaoscypher source add ./handbook-2026/ --tag handbook:2026 -y

# 3. Ask across everything, then inside one tag
chaoscypher source search "refund window"
chaoscypher source search "refund window" --tag handbook:2026
chaoscypher chat -t handbook:2026 "How long do customers have to ask for a refund?"

# 4. A tag nothing carries returns nothing
chaoscypher source search "refund window" --tag handbook:2024
```

## What's next

Prefer clicking to typing? The full app runs the same pipeline as the published image. Tag a document from the tag editor next to its title on the source's detail page, and filter the sources list by one or more tags, with **any** or **all**:

```bash
docker run -d --name chaoscypher \
  -p 80:80 \
  -p 443:443 \
  -v chaoscypher-data:/data \
  --add-host=host.docker.internal:host-gateway \
  ghcr.io/chaoscypherinc/chaoscypher:latest
```

<!-- optional screenshot: source detail page with the tag editor open next to the title, and the sources list filtered by a tag with the any/all toggle -->

Tags also travel. Export a package and each document's tags ride along as its keywords; import it elsewhere and the keywords become tags again, under the same rule (a keyword the rule refuses is skipped with a warning).

Every command here is covered in more depth in the docs: [Sources — Tags](/docs/user-guide/sources#tags), [`source tag`](/docs/reference/cli/sources#source-tag), [chat scoping](/docs/reference/cli/chat#scoping) and [MCP — documents, tags and summaries](/docs/user-guide/mcp#documents-tags-and-summaries).
