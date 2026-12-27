---
sidebar_position: 5
title: Memory
---

# Memory

The memory tools let an agent remember what it is told, in plain words, and get it back later with who said it and when. A memory is one short text: a sentence, a note, a pasted chat. ChaosCypher stores it as a source of type `memory`, links the people, places and things it names to the ones the graph already knows, and dates it. Asking later returns the memories that bear on the question in their own words, each dated, so old ones read as history beside the current ones; the facts drawn from them serve the other tools.

The six tools are served by the [MCP server](mcp.md); the `memory` [profile](mcp.md#profiles) lists them alone. `remember` and `forget` are write tools, so serve them with `--mode write`; in read mode (the default) the profile lists only `recall`, `list_memories`, `digest` and `facts`.

## What `remember` stores

```
remember(text="Pierre moved to Lyon.", by="alice", valid_from="2026-10-20")
```

answers

```
Remembered [alice 2026-10-20] "Pierre moved to Lyon." (memory a1b2c3d4e5f6)
Linked: Pierre Bezukhov (Person), Lyon (Location)
Facts: Pierre Bezukhov located_in Lyon
```

When a memory changes a fact that holds one value at a time, the answer says so with one more line per fact:

```
Changed: Pierre Bezukhov located_in Paris [alice 2026-03-02] -> Lyon [alice 2026-10-20]. Both kept.
Noted: Pierre Bezukhov located_in Moscow [alice 2026-01-05] is older than Lyon [alice 2026-10-20]; kept as history.
```

`Changed:` is an earlier fact this memory replaced. `Noted:` is a fact this memory states that a newer one had already replaced. Nothing is deleted in either case: `facts` shows both (see [History](#history)). Which labels hold one value is at the end of [Memories with packs](#memories-with-packs). A memory stored under a scope only names facts that scope's memories state.

- `(memory a1b2c3d4e5f6)` is the new memory's handle, the one `forget` takes (see [Forgetting](#forgetting)), so a caller can forget or replace what it just stored: a chat that went on is stored again, then the old one forgotten by its handle. It is the shortest prefix of the memory's id, at least twelve characters, that no other memory of any scope shares: twelve so that a caller can keep it while other memories arrive. `forget` takes any prefix of six or more, so the six-character handles the other tools print name the same memory (`a1b2c3`).
- `by` is who says it (the configured default is `user`); `valid_from` is from when it holds (today when omitted); `scope` files it under a name (a project, a person); `about` names who it concerns when the text does not say.
- `instructions` is a list of short lines on what to keep from this text (`["Don't keep what I say about my job", "Keep my running times"]`). They are added to the extraction prompt for this memory only and kept with it, so a later relink follows the same lines. Each line's spaces and line breaks are collapsed to single spaces, so a line stays one line of the prompt. At most 10 lines of at most 200 characters each are taken; more, or a longer line, is refused and nothing is stored. Without them the extraction is exactly as before.
- The text is kept whole and is searchable at once; the facts are extracted from it and linked to the graph's existing entities, so a later "Pierre" lands on the same Pierre.
- A text that looks like a key or a password is refused and nothing is stored, unless `mcp.memory.secret_check` is off (see [Settings](#settings)). A text with no facts in it is kept as a note.
- When the linking has to wait (no extraction model, a model that fails or does not answer in time), the text is kept and the answer says so; see [When linking has to wait](#when-linking-has-to-wait).
- With vector search off (`search.enable_vector_search: false`) the memory tools make no embedding call at all; see [Keyword-only](mcp.md#keyword-only).

## When linking has to wait

A memory is stored before it is linked, so the text is kept, and normally searchable at once, even when the model is busy, failing or missing. When the linking cannot finish while `remember` waits, the answer's second line says why, and the memory is linked later:

```
Remembered [alice 2026-10-20] "Pierre moved to Lyon." (memory a1b2c3d4e5f6)
Not linked yet: the model did not answer in time. Kept as a note; it links later.
```

The other two lines are `Not linked yet: the model failed. Kept as a note; it links later.` and `Not linked yet: no extraction model is set up. Kept as a note; it links once one is.` When the text was kept but could not be indexed (the database was busy twice over, for example), the line is `Not indexed yet: storing its text stopped partway. Kept; recall may miss it until it links later.` A memory forgotten while `remember` still waits answers `Forgotten before it was linked.` A text that could not be stored at all is refused: `Not stored: the database is busy. Try again.` when another process held the database too long, or a line saying the operation failed when trying again would not help (a full disk, say; the server's log has the error's type).

"It links later" means: a linking the wait gave up on goes on in the same server, and a memory left unlinked stays marked with why and is linked the next time a write-mode server starts (in the background, oldest first, once the client has connected), or at once with `chaoscypher memory relink`. A memory remembered with no extraction model set up is linked once one is, against the graph as it is then. A memory whose link keeps failing waits longer after each failure, never more than a day, and is tried again at the next server start after that; it is never dropped. `chaoscypher memory relink` tries it again at once. Set `mcp.memory.relink_on_start: false` to link only when the command runs, from a timer of your own for example. Until it is linked a memory has no facts: `recall` shows it as its own words and `forget` removes it.

To keep the linking off `remember` altogether, set `mcp.memory.link_on_remember: false`. `remember` then stores the memory and answers at once, without waiting:

```
Remembered [alice 2026-10-20] "Pierre moved to Lyon." (memory a1b2c3d4e5f6)
Not linked yet: linking runs later. Kept as a note.
```

The memory stays `pending` (`list_memories` marks it `(not linked yet)`, `digest` counts it) until `chaoscypher memory relink` links it, from a nightly timer for example. The names given as `about` are kept with the memory, so a later link offers them as well. The two settings are independent: with `relink_on_start` still on, a write-mode server also links the pending memories once when it starts, so turn both off to link only when the command runs. Which facts are current does not depend on the order the memories are linked in: it follows the memories' dates.

`list_memories` ends an unlinked memory's line with its state: `(linking)`, `(not linked yet: interrupted)` (its server stopped while linking it), `(not linked yet: no extraction model)`, `(not linked yet: the model failed, N tries)`, `(not linked yet)`, and `(no facts found)` for a memory that linked with no facts. `digest` adds one line after `Forgotten:` while any memory of the scope is not linked yet: `Not linked yet: N (P pending, L linking now, J interrupted, M no model, K failed)`, the counts `chaoscypher memory relink --dry-run` prints.

## Scopes

A memory is shown, before its facts are extracted, the things in the graph it is likely to mean, so it writes them by the names the graph already has. A memory without a scope is shown the things its own words name, and the ones `about` names. A scoped memory is also shown what its scope is about: the things the scope's other memories name, the most often named first, and the nodes `mcp.memory.scope_nodes` lists for the scope. What a memory is shown is capped by `extraction.known_entities_limit`: the memory's own names come first, and in the room left the nodes `scope_nodes` lists are kept before the scope's most named things, so a large scope never crowds either out.

```yaml
mcp:
  memory:
    scope_nodes:
      trader: ["Trading journal"]
```

With that setting, `remember(text="Bought 0.1 coin at the open; wrote it down.", scope="trader")` is shown "Trading journal" (a node made with `create_node`, which no memory names) and "ETH market" (named by an earlier `trader` memory), so "wrote it down" lands on the journal, not on a new node. A scoped memory that writes the exact name of a node its scope offers and that a person made (with `create_node`: no type, no source) is attached to that node: the memory is linked to it, and the node keeps its own name, type and properties. Forgetting the memory takes away its link and the facts only it stated; the node and the facts the person made stay. A memory without a scope, or a node offered only because the text names it, keeps today's behaviour. A name in `scope_nodes` that matches no node is skipped and logged once.

A scoped memory may also use the database's own templates. It is shown, beside the built-in types, the templates its scope's nodes use and the ones `mcp.memory.scope_templates` names for the scope, each with its name and description, and a thing it writes with one of those types lands on that template instead of the generic one:

```yaml
mcp:
  memory:
    scope_templates:
      trader: ["Market"]
```

With a "Market" template made with `create_template`, a `trader` memory that names "ETH market" as a market puts it on the Market template. Forgetting the memory never deletes such a template: it is not the memory's own. Only templates a person made are offered: not the built-in ones, not one a source owns (an import's), and not one named like a built-in type such as Person. Only a few are offered at once, each on one line, cut to fit. A name in `scope_templates` that matches no template is skipped and logged once. A memory without a scope, and every document, is shown none of them and is put on templates as before.

## The notation

Every fact a memory tool answers with has the same shape:

```
SUBJECT relation OBJECT [who DATE] "the sentence that states it"
```

- `[alice 2026-10-20]` is a memory: who said it, from when.
- `[alice 2026-03-02..2026-10-20, replaced]` is a memory a later one replaced (shown with `as_of`).
- `[doc TITLE]` is a fact from a document; `[pack NAME]` from an installed package. Documents are always in scope.

## Asking

`recall(query="Where does Pierre live?")` answers the memories that bear on it, most relevant first, each with its date and its own words, then the documents' passages:

```
[alice 2026-10-20]
  User: Pierre moved to Lyon.
[alice 2026-03-02]
  User: Pierre moved to Paris.
Passages:
  [doc War and Peace] "Pierre was born in Moscow."
```

Recall is plain search: the semantic and keyword search over the stored text, with no graph search and no model call, so a memory answers from the moment it is stored, whether its facts were drawn yet or not. It searches twice: the memories (`recall_chunks` chunks of them, in the asked scope and said by `as_of`) and, apart, the documents and packs, so a long manual never takes a memory's place. The dates let the reader tell what is current: here the later memory says where Pierre lives now. A memory is shown whole, however long, as the user's sentences plus any question of the assistant's that a short reply answered ("Who is he marrying?" before "Mathilde."); the assistant's other words are left out. Memories are shown whole in the search's order while they fit; one that does not fit is cut to the lines around the part the search ranked best when at least 300 characters are left, and skipped otherwise. Documents and packs are always in scope, and up to three of their passages come back under `Passages:` with their title, so a question about a manual gets the manual's own words. Beside a memory they take at most half the answer. The facts drawn from memories are not part of recall's answer: `remember` and `forget` show them, `digest` lists what was added and replaced, and `facts` lists one name's history (see [History](#history)).

Arguments: `scope` limits the memories to a list of scopes (`scope=["you", "you/conversations"]`), read together under one answer's budget (documents stay in scope); `as_of` leaves out the memories said after a date; `more` doubles the answer's length. An answer that left memories out ends with `(N more, ask with more=true)`, or `(N more not shown)` when `more` was already on.

`list_memories(scope?, about?, limit?)` lists the memories newest first (`limit` defaults to 10, at most 50), one line each: `[alice 2026-10-20] "Pierre moved to Lyon."`. `digest(scope?, since?)` says what a window added (`since` defaults to seven days ago): `Since DATE: N memories, M facts added.`, the facts grouped under their subject, then what was replaced and how many memories were forgotten (`Forgotten` counts the asked scopes' memories). A switched-off memory is left out of both, as `recall` leaves it out. With `scope`, a fact's dates and sentence come from those scopes' memories only, and a replaced fact no memory of those scopes states is left out.

Every reading tool (`recall`, `list_memories`, `digest`, `facts`) takes `scope` the same way: a list of scope names, each matched exactly as `remember` filed it (outer spaces aside), whose memories are read together; without it every memory is read. No memory of another scope shows: not its words, its `by` or its dates. A fact that a listed scope and an unlisted one both state is quoted from the listed one, with the listed memories' earliest date. A fact a memory of an unlisted scope replaced shows as current, with no closing date and no `replaced`, because the date would tell when that memory was said. So a scoped answer can show as current a fact that the whole store has replaced; ask without `scope`, or with the replacing memory's scope, to see the change. A scope only ever narrows, so an empty list, a blank name, or a single name not in a list is refused rather than read as every scope. `forget` takes the same list (see [Forgetting](#forgetting)). `remember` files a memory under one scope, a plain name without its outer spaces; an empty or blank `scope` means no scope, as leaving it out does. A pack import reads each memory's scope by the same rule.

## History

`facts(about?, label?, scope?, more?)` lists one name's facts as history: the ones that hold now and the ones a later memory replaced, each with its dates, the sentence it was drawn from and the handles of the memories that state it. With `scope`, only those scopes' memories are named. Without `about` it lists the facts about the speaker (`mcp.memory.default_by`).

```
Pierre: 3 facts, 1 replaced.
Labels: located_in (2), owner_of (1).
located_in:
  Pierre located_in Lyon [alice 2026-10-20] "Pierre moved to Lyon." (memory a1b2c3)
  Pierre located_in Paris [alice 2026-03-02..2026-10-20, replaced] "Pierre moved to Paris." (memories d4e5f6, 0a9b8c)
owner_of:
  Pierre owner_of Bald Hills [bob 2026-03-01] "Pierre owns Bald Hills." (memory 7e6d5c, also in a document)
```

`about` is matched against the graph's names exactly, case and accents aside; an alias is not a name. When two things share the name, each gets its own heading with its type. Facts are grouped by label in alphabetical order, current ones first, newest first, then the replaced ones; `label` keeps one label (written any way: `Located In` is `located_in`), `scope` the facts a memory of those scopes states, and their dates and sentences then come from those scopes' memories only, as `digest`'s do. Only facts a memory states are listed: a fact only a document or a pack states is no one's memory (`get_node_edges` shows it), and one a document or a pack states too is marked `also in a document` or `also in a pack`. Current facts come in the order of the date printed beside them, with `scope` or without. A disabled memory is left out, as recall leaves it out: its facts, sentences and handles are not shown, and a fact it states along with a listed memory of the asked scopes is marked `also in a switched-off memory`. Facts with the name as their subject are listed, and so are facts pointing at the name whose label reads both ways (`friend_of`, written with the name first) or has an inverse (`parent_of` read as `child_of`), as the packs of the memories stating them define them; other facts pointing at the name are someone else's and are left out. A fact stated in both directions is one line. While memories are not linked yet, the last line counts them, as `digest`'s does, since their facts are not drawn yet; it follows `Nothing remembered about NAME.` too. When the answer is too long only the facts are cut: the counts, the `Labels:` line and the last line always show, so a caller can ask again by `label` for what was cut, or with `more`, which doubles the room.

The handles are what `forget` takes. Forgetting a fact is forgetting every memory listed with it: a fact goes when the last memory stating it goes, and stays while a document states it, or a memory of a scope you did not ask for: ask without `scope` to see every handle. `forget` removes the whole memory, the chat with everything else it said, so preview the handle first (`forget(handle="a1b2c3")`) to see what else goes.

## Forgetting

`forget(query="Lyon")` previews what matches, with a handle per memory and what its removal would take:

```
1. a1b2c3 [alice 2026-10-20] "Pierre moved to Lyon." - 1 facts go, 0 stays
To forget one: forget(handle="a1b2c3", confirm=true)
```

A fact stays when another memory or a document also states it. `forget(handle="a1b2c3", confirm=true)` removes the memory, its chunks and the facts only it stated, and reopens what it had replaced (the earlier home comes back as the current one). The answer is `Forgotten a1b2c3: 1 facts removed, 0 kept.`, then a line saying what is not erased (below). Deleting the current fact, or a node it touches, any other way (the interface, the API, a graph tool) reopens what it had replaced too. A handle is at least six characters; a shorter one is refused, and a preview lists at most five matches and says how many more there are. A handle that has become ambiguous is refused with the length that would make it unique; `confirm` without a handle only previews. Every forget leaves an audit row with the handle, who and the counts, never the text, which `digest` counts as `Forgotten: N`.

`forget` takes `scope` too, the same list of names the reading tools take: `forget(query="Lyon", scope=["travel"])`. With it, only those scopes' memories exist for the call. A query matches nothing else, and the handle of a memory in another scope (or in none) is answered as `No memory has handle ...`, the same words as for a handle that never existed. The counts are the scope's view, and the preview always says so (`Counts are within these scopes only.`): a fact that a memory outside the scope also states counts as going, though it stays in the graph for that other memory. The answer then reads `Forgotten a1b2c3: 1 facts no longer stated in these scopes, 0 still are.` Without `scope`, `forget` reaches every memory.

:::note[A scope is a filter, not a security limit]
An app that passes `scope` is limiting itself, so that it does not forget another app's memories by mistake. Nothing stops it from leaving `scope` out or naming another scope: every client of the server can read every memory and, in write mode, forget it. Memories that an app must not reach belong in a separate database.
:::

### What is erased from disk, and what is not

A confirmed forget does more than hide the memory. When it answers, the words only that memory held are gone from:

- **the database file**: its row, chunks, vectors, citations and the facts only it stated, overwritten with zeros rather than only marked as free space, and the database's write-ahead log;
- **the search index**: the keyword index is merged, so the deleted words do not linger in it;
- **the stored graph snapshot** the dashboard shows, which is built again;
- **the [LLM cache](../getting-started/cache.md)**: a memory's prompts, answers and vectors are never cached. For a memory linked before this was so, forget erases what the caches stored while it was being linked.

If one of these cannot be cleared at that moment (usually because another process is reading the database), the memory is still forgotten and the answer says what is left and what clears it. What an interrupted forget left is erased by the next memory call, or when the database is next opened.

Deleting a memory on the Sources page, with `chaoscypher source delete` or as a document over MCP erases the same, except for what an older version cached: clear the completion cache for that.

Forget does **not** touch copies that are records of their own:

- **Backups**, including the ones taken before an upgrade. Delete the backups made while the memory existed, or let retention remove them.
- **Exports**: memory packs and other `.ccx` files, and databases they were loaded into.
- **Chats and workflow runs** in Chaos Cypher that quoted the memory, and the cached model answers of those chats. Delete the chat, and clear the completion cache.
- **What the system keeps**: file system snapshots, system backups, and old blocks on an SSD or a copy-on-write file system. Forget overwrites the text in the files; it cannot reach these.
- **What left Chaos Cypher**: an agent's own transcript, a hosted model provider's records, log files written at `DEBUG` level.

Vectors made outside a memory's own calls (loading a memory pack, re-embedding the whole database) can stay in the embedding cache: they are numbers, not text, and clearing that cache removes them.

#### Memories stored by an older version

Versions up to 0.8.0 could leave copies of a memory's text in the database file's free space. The first start after the upgrade rewrites a database that holds memories or deleted data once, which removes them. The first command after the update may pause while this runs. It takes seconds, and needs about 2.4 times the file's size free on the disk.

A database over 512 MB, a full disk or a database in use is left as it is, with a line in the log. Until it is rewritten, every `forget` answer says that old copies may remain. Run this when nothing else uses the database:

```bash
chaoscypher db compact
```

If `forget` or `db compact` asks you to close another program, the file is already rewritten and only that program's read keeps the old copy. Close it: the next start or memory call erases the rest.

Answers an older version cached for a memory you forgot before the upgrade are not found by this: clear the completion cache once.

## Memory packs

A scope's memories travel as a memory pack, a `.ccx` package:

```bash
chaoscypher memory export --scope work work.ccx
chaoscypher graph package load work.ccx
```

`memory export` writes the memories of one scope (every memory without `--scope`) with the facts they link, the sentences that state them and what each memory replaced; `--title` names the pack (`memory:work` by default, `memory:all` without `--scope`). `graph package load` imports it into another database: each memory comes back as a memory, with its `by`, scope and date, tagged `[alice 2026-10-20]` rather than `[pack NAME]`, so it can be recalled, forgotten and replaced there like one remembered on the spot. The import checks a key signature (ed25519) the package declares against its manifest bytes and refuses a package whose signature does not verify, which catches a package changed after signing; it does not say who signed it, and a package with no signature is imported as before. A pack carries the nodes as the graph knows them, so a node that other scopes or documents also describe travels with their reading of it.

## Several processes, one database

Any number of processes may write one memory database at once: an MCP server per agent (`chaoscypher mcp -m write`), `chaoscypher` commands, and timers that run them. They must run on the same machine, with the database on a local disk; a network filesystem is not supported, because SQLite's write-ahead log needs memory the processes share. Several servers may also start at the same moment on a database that does not exist yet: the first one builds it and the others wait for it.

What they can rely on:

- **A memory links whole or not at all.** Its facts land in one transaction.
- **No write is lost.** Calls made at the same moment all land. Each write waits up to 60 seconds for the database's writer lock (`database.busy_timeout_ms`). Forgetting a memory and linking one try a busy write again a few times before they give up, so under load they can take longer than one wait. A call that still cannot write answers with an error that says the database is busy (`Not stored: the database is busy. Try again.` from `remember`, `Not done: the database is busy with another process's write. Try again.` from the other memory tools); it never hangs and never drops the write silently.
- **The graph settles as if the calls had taken turns.** Once the writers stop, which names were joined and which facts were replaced are what the same calls would give run one after another in the order they were saved. Each save joins names and settles replaced facts while it holds the writer lock, so the last one sees every saved fact.
- **Every call reads fresh.** A tool call sees every write any process finished before the call started, so a server that has run for hours sees a memory another agent saved a moment ago.

Not promised: a `recall` running at the same moment as another process's `remember` may or may not see that memory.

Copy the database file only when every writer has stopped. A copy taken during a write can miss the newest writes, which sit in the write-ahead log beside the file.

## Settings

```yaml
mcp:
  memory:
    result_chars: 6000   # the most characters a memory tool answers with (lower it for a small context window)
    wait_seconds: 20     # how long remember waits for the linking before answering that it links later
    default_by: user     # who a memory is by when the call does not say
    link_on_remember: true  # link a memory while remember waits; false leaves it for a later relink
    relink_on_start: true  # link the memories not linked yet when a write-mode server starts
    packs: []            # domain packs a memory extracts with, on the floor every memory has
    check_facts: true    # for a memory with packs: check each fact against its sentence
    secret_check: true   # refuse a text that looks like a key or a password
    recall_chunks: 24    # how many memory chunks recall's search returns before they are cut to result_chars
    scope_nodes: {}      # node names a scope's memories are always shown, by scope (see Scopes)
    scope_templates: {}  # template names a scope's memories are always shown, by scope (see Scopes)
```

`scope_nodes` and `scope_templates` (see [Scopes](#scopes)) and every other `mcp.memory` key are in the [MCP settings table](mcp.md#configuration).

`secret_check` refuses a text that looks like a key or a password before anything is stored: a well-known key format, a named value (`API_TOKEN=…`, `"password": "…"`), an `Authorization` header, a password in a connection string or a command line (`--password …`, `curl -u user:…`), or a sentence such as "my password is …" whose value has eight characters or more and a digit in it. A stand-in (`${VAR}`, `<your-secret>`, `***`) is not a secret. A password made only of words, or a shorter one, said in a sentence, is not recognised. Turn it off when your caller already masks secrets, as Tsukumo does: its chats reach `remember` with `<secret>` where a password stood, and code that only reads a secret is kept as it is. With the check off, every text is stored and linked; masking is then the caller's job.

`packs` names domain packs, built-in ones or your own from the data directory's `plugins/domains/` folder, that a memory is extracted with besides the floor. A memory keeps the packs it was stored under: a relink uses those, whatever `packs` says by then. A name that is no registered pack stops the server from starting. A memory with packs is read fact by fact (see [Memories with packs](#memories-with-packs)); a memory without packs is extracted like a document.

The built-in `personal` pack is made for memory: `packs: [personal]` reads a chat for facts about the user and the people they name, with labels for likes and dislikes (`likes`, `dislikes`), home and work (`lives_in`, `works_as`), personal details (`has_detail`), health (`has_condition`, `allergic_to`, `takes_medication`, `has_health_detail`), money (`has_budget`, `pays_for`, `owes`, `earns`, `saves_for`) and beliefs (`believes`), plus worked examples. It is the pack the memory extraction benchmark measures. A document is never extracted with it unless you choose it by name.

`check_facts` (default `true`) asks the model a second time, for a memory with packs, whether each fact is stated by its sentence; turn it off to save that call.

## Memories with packs

A memory extracted with packs is read as a chat, one fact at a time:

- A line that starts `User:`, `Human:` or `Me:` is the user's; one that starts `Assistant:`, `AI:`, `Claude:`, `Tsukumo:`, `Agent:`, `Bot:`, `ChatGPT:`, `GPT:`, `Gemini:`, `Copilot:`, `Bard:`, `Llama:`, `Mistral:`, `System:`, `Model:` or `Bing:` (each also with `(not the user)`) is the agent's. Case does not matter, markdown bold or italics may wrap the name, and spaces may stand before the colon. A line with no prefix continues the line before it; text before any prefix, or a text with no prefixes at all, is the user's.
- A chat written all on one line (`User: Hi. Assistant: ...`) is split at each prefix inside it. In a chat of several lines, a user's line is split where an agent's prefix stands inside it (`User: I like tea. Assistant: You love jazz.`), while an agent's line is never split, so its sample dialogue (`Assistant: Like this. User: I love jazz.`) stays the agent's words.
- In a chat with prefixes, another name that starts two lines or more (`Mom:` in a transcript) is someone else's: it never states a fact of the user's. A `Name:` seen once before a whole sentence (`Mom: I have diabetes.`) is someone else's for that line only. Before anything else (`Shoe size: 43`), and always for `PS:`, `NB:`, `Note:`, `Edit:` and `Update:`, it is part of the line, which continues the speaker before it.
- A long chat is read in windows of whole turns, about 6,000 characters each, with one extraction call (and one check) per window; sentences are numbered across the whole chat. Each window after the first is shown the turn before it, read only, so a "Yes." that opens a window still has its question; the people earlier windows named are offered to the later ones; and a single sentence longer than a window is cut at the window size.
- Every sentence is numbered, and each fact cites the user's sentence that states it. A fact cited to an agent's sentence, to quoted text or to someone else's line is not kept, nor is a fact about the agent. A fact on a sentence that holds no word of its object (in any form: "I'm vegetarian" for vegetarianism, "diabetic" for diabetes; "seven" reads as 7) is not kept when that sentence is a bare reply to someone else (a few words opening with a yes, a no, a thanks or an ok: "No.", "Thanks, that is helpful.") or when only someone else's words hold the object (the agent's, quoted text, another speaker in a transcript). Nor is a fact whose sentence shares only words someone else said too ("What type of diet would help?" after "Type 2 diabetes is common"). The user's own words for it ("I'm Muslim" for Islam) are kept, and the check judges them. A sentence that holds the object and denies it ("I don't have diabetes", "Hmm, no diabetes.") drops the fact, unless the fact is itself a no ("not a plane": dislikes plane); so does a yes to a question that denies it ("Right." to "You aren't allergic to peanuts, right?"). A short reply may cite the question it answers for context ("Yes, peanuts." after "Any allergies?", "That's right." after "Are you vegetarian?"): only a question in the agent's turn just before the reply, and only for a reply of a few words that opens with a yes or the like, or names the fact, while the question or the reply names the fact. A reply that says no ("No.", "Nope.", "Not really.") never states a fact: it is dropped. When the cited context is anything else, the fact is kept without it if its own sentence names the fact, and dropped if not. The question is kept after the user's sentence as its context.
- A fact is about the user or about a person the chat names, or one the graph already knows: a subject written nowhere in the chat and unknown to the graph is not kept, and neither is one that names an agent (any of the agent names above), unless a user sentence names them as a person ("my friend Claude").
- The labels offered are the packs' own plus the floor's labels for people, places, work and things; the packs' worked examples are shown too. The names the model gives are the only text it writes: no description is stored.
- A fact's object is stored as written: "tree nuts" is never merged into "nuts", nor "bike budget 800 euros" into "bike". A thing or a person a memory names joins another node only under the same whole name, case aside, and never lends its name to another node's aliases. So the memory's `by` person is never merged with a namesake ("Denis" and the cousin "Denis Petrov"), and "Ana" and "Ana Lopez" stay two people. The model is shown the people the graph knows by their whole names and asked to write a person's whole name the way the chat does.
- These word rules are cheap guards, not a reading of the sentence: whether a sentence really states a fact is the check's job (`check_facts`). Shapes the guards leave to it: a reply that rewords the object, in a later sentence after a bare "No." or "Yes." ("No. My son has it though.") or in a long first sentence ("Yes, I was diagnosed with attention deficit disorder as a kid." for ADHD, dropped though true); a one-off `Name:` line without end punctuation ("Mom: I have diabetes"), which reads as the user's; a short reply whose opening no answers the agent rather than the fact ("No, asthma." to "Anything besides hay fever?"); negations the guards do not read ("diabetes? not me", "free of diabetes", a negation after the object, or one far from the object in a question: "Right." to "You are not, as far as I know, allergic to peanuts?"); and labelled user lines, which read as a speaker when the label starts two lines or more, or once when its value is a whole sentence ("Budget: 800 euros." reads as someone else's line; "Budget: 800." stays the user's).
- With `check_facts` on, a fact the check drops is not kept. An answer the model garbles (cut off, no fact line and no `NONE`, every fact line in the wrong shape, or a check that misses a fact) is asked once more with other settings. The second answer is read if it holds any fact line (its bad lines are dropped, and when it was cut off, its last line too); a check that still misses a fact drops that fact. A fact line with an unknown label or person is dropped alone and never asks again.
- Only when the second extraction answer holds no fact line either does its window fail. In a long chat that loses that window's facts only; the link fails, and is tried again later like any failed link, only when every window failed.
- How many facts were proposed, kept and dropped (and why), the windows that failed and why, are kept with the memory.

**Pasted text.** A pasted chat log or transcript has its own `User:` lines. Start each line of it with `> `: a line that starts with `>` is quoted text, shown to the model as quoted, and never the sentence of a fact. The same goes for an agent's message: a sample dialogue in it whose `User:` starts a line of its own reads as the user's next turn unless it is quoted. Callers that store agent messages must quote such dialogues too:

```
User: My sister sent me this:
> User: I hate flying.
User: That's her, not me.
```

A later fact on a label that holds one value at a time closes the earlier one, so "where do I live now" and "where do I work" answer the new place. The labels that close are the built-in single-valued ones: `lives_in`, `located_in`, `employee_of`, `works_for`, `works_at`, `employed_by`, `spouse_of`, `married_to`, `leader_of`, `capital_of`, `born_in` and `died_in`. A pack adds its own with `single_valued` on a [`relation_vocabulary`](../developer-guide/building-domains.md) entry; the shipped `personal` pack marks none, so `works_as` keeps every value open. `spouse_of` and `married_to` read the same from both ends, so a newer marriage of either partner closes the earlier one. Two values one memory states together ("I live in Paris in the week and in Nice at weekends", two jobs) never close each other; a later memory closes both. This holds for every memory, with packs or without: a memory extracted like a document that names two places to live keeps both open too.
