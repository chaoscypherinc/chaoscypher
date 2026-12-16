---
slug: coding-agent-memory-who-said-it
title: "Give Your Coding Agent a Memory That Says Who Said It — in 10 Minutes"
authors: [denis]
tags: [mcp, ai, selfhosted, opensource]
date: 2026-11-24
draft: true
description: Serve Chaos Cypher's five memory tools to Claude Code, tell your agent three facts, and get each one back tagged with who said it and from when — then correct one and forget it. What works with no model at all, and what a local extraction model adds.
---

Your coding agent forgets everything when the session ends. The usual fix is a notes file it appends to, and a month later that file is a pile of sentences with no names and no dates. "The staging database runs on db-01" — says who? Since when? Is it still true?

This walkthrough gives Claude Code a memory that answers those questions. Every fact it stores carries **who said it** and **from when it holds**, and every answer it gives back shows both. It takes about ten minutes, runs on your machine, and the memory is a local database you can read, export and delete.

<!-- truncate -->

## What you'll have at the end

- Claude Code with five memory tools: `remember`, `recall`, `list_memories`, `digest` and `forget`
- Memories tagged `[maya 2026-10-01]` — who said it, from when — on every line they come back on
- Memories filed under a scope (a project, a team), so you can ask about one and leave the rest out
- A way to forget one memory and see exactly what goes with it
- A clear picture of what works with no model at all, and what a local extraction model adds

## Before you start

You need:

- **Python 3.14** and [pipx](https://pipx.pypa.io/)
- **[Claude Code](https://docs.claude.com/en/docs/claude-code/overview)** (any MCP client works; the commands below are Claude Code's)
- **[Ollama](https://ollama.com/)**, optional — it is what turns memories into linked facts. Everything in steps 1–4 works without it.

Install the CLI:

```bash
pipx install chaoscypher-cli
```

If 3.14 is not your default interpreter: `pipx install --python python3.14 chaoscypher-cli`.

![Terminal showing chaoscypher --help with the setup, source, graph, chat, lexicon and mcp commands](/img/screenshots/cli-overview.png)

The CLI is a complete install, not a client for a server. It keeps its own database under your user data directory, and the `mcp` command serves that database to your agent over stdio.

## Step 1 — Serve the memory tools to Claude Code (1 minute)

```bash
claude mcp add memory -- chaoscypher mcp --profile memory --mode write
```

Two flags matter:

- `--profile memory` lists the five memory tools and nothing else, so your agent's tool list stays short.
- `--mode write` adds the two tools that change things, `remember` and `forget`. In read mode (the default) the agent gets only `recall`, `list_memories` and `digest`.

Start a Claude Code session and ask it which memory tools it has; it should name all five.

*In plain terms: one command hands your agent a memory it can write to and read from.*

## Step 2 — Tell it three things (2 minutes)

Every call and every answer from here to the end of step 4 is copied from one run on 2026-11-24 with `chaoscypher` 0.7.2. I ran it **with no extraction model set up**, on purpose, so you can see exactly what you get before a model is involved.

You can say these in plain words ("remember that Maya said the staging database runs on db-01, since October 1st, for the infra project") and the agent makes the call. Here are the calls it makes and what comes back.

A memory with **who said it** (`by`), **from when** (`valid_from`) and a **scope**:

```
remember(text="The staging database runs on db-01.", by="maya", valid_from="2026-10-01", scope="infra")
```

```
Remembered [maya 2026-10-01] "The staging database runs on db-01."
Not linked yet: no extraction model is set up. Kept as a note; it links once one is.
```

A memory with a different author and no date — it holds from today:

```
remember(text="Deploys are frozen on Fridays after 3pm.", by="priya", scope="infra")
```

```
Remembered [priya 2026-11-24] "Deploys are frozen on Fridays after 3pm."
Not linked yet: no extraction model is set up. Kept as a note; it links once one is.
```

And one with nothing but the text — no author, no date, no scope:

```
remember(text="The web app uses pnpm, not npm.")
```

```
Remembered [user 2026-11-24] "The web app uses pnpm, not npm."
Not linked yet: no extraction model is set up. Kept as a note; it links once one is.
```

The first line of every answer is the memory's tag: `[who date]`. With no `by`, the author is `user` (a setting, `mcp.memory.default_by`); with no `valid_from`, the date is today. The second line says the memory is stored but not yet turned into facts — that is the part a model does, and step 5 covers it.

The memory tools also refuse to store anything that looks like a key or a password: the text is checked before it is written, and nothing is kept.

*In plain terms: every memory is saved with a name and a date attached, even when no model is running.*

## Step 3 — Ask for it back (2 minutes)

```
recall(query="Where does the staging database run?")
```

```
Notes:
  [maya 2026-10-01] "The staging database runs on db-01."
```

That is the point of the whole exercise: the answer is not just "db-01", it is "Maya said db-01, as of October 1st". Your agent can weigh that — and so can you, when it quotes it back.

To see everything, newest first:

```
list_memories()
```

```
[user 2026-11-24] "The web app uses pnpm, not npm." (not linked yet: no extraction model)
[priya 2026-11-24] "Deploys are frozen on Fridays after 3pm." (not linked yet: no extraction model)
[maya 2026-10-01] "The staging database runs on db-01." (not linked yet: no extraction model)
```

Just one scope:

```
list_memories(scope="infra")
```

```
[priya 2026-11-24] "Deploys are frozen on Fridays after 3pm." (not linked yet: no extraction model)
[maya 2026-10-01] "The staging database runs on db-01." (not linked yet: no extraction model)
```

And what the last seven days added to it:

```
digest(scope="infra")
```

```
Since 2026-11-17: 2 memories, 0 facts added.
Replaced: none
Forgotten: 0
Not linked yet: 2 (2 no model, 0 failed, 0 interrupted)
```

*In plain terms: you can ask a question, list what's stored, or get a weekly summary — and every line says who and when.*

## Step 4 — Correct it, then forget the correction (2 minutes)

Maya moves the database:

```
remember(text="The staging database moved to db-02.", by="maya", valid_from="2026-11-20", scope="infra")
```

```
Remembered [maya 2026-11-20] "The staging database moved to db-02."
Not linked yet: no extraction model is set up. Kept as a note; it links once one is.
```

Ask again:

```
recall(query="Where does the staging database run?", scope="infra")
```

```
Notes:
  [maya 2026-10-01] "The staging database runs on db-01."
  [maya 2026-11-20] "The staging database moved to db-02."
```

Without a model, both notes come back, and the dates are what tell you which one is current. (Step 5 shows what changes with a model.)

Now say the move was a mistake. `forget` with a query does not delete anything — it previews what matches, with a short handle for each memory:

```
forget(query="db-02")
```

```
1. 05b48e [maya 2026-11-20] "The staging database moved to db-02." - 0 facts go, 0 stays
2. 1eed43 [maya 2026-10-01] "The staging database runs on db-01." - 0 facts go, 0 stays
To forget one: forget(handle="05b48e", confirm=true)
```

The query matched both memories, which is why the preview exists: you pick the one you mean by its handle.

```
forget(handle="05b48e", confirm=true)
```

```
Forgotten 05b48e: 0 facts removed, 0 kept.
```

No facts were removed because, with no model, the memory never had any — it was a note.

```
recall(query="Where does the staging database run?", scope="infra")
```

```
Notes:
  [maya 2026-10-01] "The staging database runs on db-01."
```

The digest keeps count — `Forgotten: 1` — but never the forgotten text: each forget leaves an audit row with the handle, who, and the counts, and nothing else.

*In plain terms: forgetting is a two-step preview-then-confirm, and the record of what was forgotten never holds what it said.*

## Step 5 — Add a model, and the notes become facts

Everything above is text search over notes with names and dates. Point the CLI at a local model and each memory is also **linked**: the people, places and things it names are matched to the ones your graph already knows, and the facts it states are stored as relationships — each still tagged with who said it and from when.

```bash
chaoscypher setup --provider ollama
```

The wizard tests the connection, then picks a chat and an extraction model for your GPU. Its **Configuration Complete** panel names three models — chat, extraction and embedding; pull all three with `ollama pull`. Memories stored before the model existed are not lost or retyped — link them now:

```bash
chaoscypher memory relink
```

(A write-mode server also links them in the background the next time it starts.) Check what is still waiting at any time with `chaoscypher memory relink --dry-run`; on the run above, before any model, it printed:

```
Not linked yet: 3 (0 pending, 0 linking now, 0 interrupted, 3 no model, 0 failed). Linked empty: 0.
```

With linking on, three things change, all described on the [Memory](/docs/user-guide/memory) page:

- **`recall` answers with facts, not just notes.** A question about one thing returns a card for it, each fact on one line as `SUBJECT relation OBJECT [who DATE] "the sentence that states it"`. Memories no fact covered still come back under `Notes:`.
- **A newer fact replaces an older one** on relations that hold one value at a time — where something lives or is located, who someone works for, whom they are married to. The older fact is kept and marked replaced from the newer memory's date; `recall` with `as_of` shows the facts as they stood on an earlier day.
- **Forgetting the newer memory reopens the older fact.** The earlier one comes back as current, and the `forget` preview tells you, per memory, how many facts would go and how many stay because another memory or a document also states them.

I couldn't run this half for this post — the machine I drafted it on has no model available — so there is no output to paste here, and I won't paste the docs page's examples as if they were mine. Run step 4 again after `relink` and you will see it on your own graph.

<!-- optional screenshot: terminal showing a recall card for a linked memory, with a fact line ending in [maya 2026-11-20] and the earlier fact marked replaced -->

*In plain terms: without a model you get notes with names and dates; with one, those notes also become connected facts that know when they were replaced.*

## What needs a model, and what doesn't

| | No model | With an extraction model |
|---|---|---|
| Store a memory with who / when / scope | ✅ | ✅ |
| Refuse text that looks like a key or password | ✅ | ✅ |
| `recall` returns the memory as a note | ✅ | ✅ |
| `list_memories`, `digest`, `forget` | ✅ | ✅ |
| Facts linked to things your graph already knows | — | ✅ |
| A newer fact replaces an older one | — | ✅ |
| Forgetting a correction reopens the earlier fact | — | ✅ |

A memory is always stored before it is linked, so a busy, failing or missing model never loses one: the answer says `Not linked yet` and why, and it links later.

## Under the hood

- A memory is a source of type `memory` in the same local SQLite database the rest of Chaos Cypher uses. Its text is searchable the moment it is stored.
- Several processes can write one memory database at once — an MCP server per agent, CLI commands, a timer — on one machine with the database on a local disk. A memory links whole or not at all.
- A scope's memories travel as a `.ccx` package: `chaoscypher memory export --scope infra infra.ccx` writes them with their facts and provenance, and `chaoscypher graph package load infra.ccx` brings them into another database still tagged `[maya 2026-10-01]`.

*In plain terms: it's an ordinary local database, safe to share between agents on one machine, and you can carry a project's memories to another one.*

## Try it yourself

```bash
# 1. Install
pipx install chaoscypher-cli

# 2. Give Claude Code the memory tools
claude mcp add memory -- chaoscypher mcp --profile memory --mode write

# 3. Optional: a local model, so memories become linked facts
chaoscypher setup --provider ollama
chaoscypher memory relink
```

Then, in Claude Code: *"Remember that Maya said the staging database runs on db-01, since October 1st, for the infra project."* — and next week: *"Where does the staging database run, and who told us?"*

## What's next

- The [Memory](/docs/user-guide/memory) page covers every argument, scopes that steer how names are matched, and the full forget rules.
- The [memory CLI reference](/docs/reference/cli/memory) covers `memory export` and `memory relink`.
- Want your agent to see your documents too? [A folder of PDFs to a cited answer, entirely from the terminal](/blog/folder-of-pdfs-to-cited-answer-terminal) builds a graph from files. Add them to the same database and `recall` brings back up to three matching document passages alongside your memories.
