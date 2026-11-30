# google-ai-to-pi-web-exporter

Import your **Google AI Mode** conversations (the `udm=50` threads inside Google Search) into the
[pi coding agent](https://github.com/earendil-works/pi-coding-agent) as regular Pi sessions, so they show up in
**pi-web** and `pi --resume` next to your other sessions — with formatting, links, tables, code and **rendered LaTeX**.

```
Google Takeout ──► My Activity/AI Mode/MyActivity.html ──► ai-mode-to-pi.py ──► ~/.pi/agent/sessions/--<project>--/*.jsonl
                                                                                  (Pi session format v3)
```

## What you get

One Pi session per AI Mode thread:

| In the session | From the export |
|---|---|
| Session name (pi-web list, `/resume`) | your first question of the thread |
| Project / folder (`cwd`) | the folder you choose with `--cwd` (pi-web groups sessions by it) |
| User turn → assistant turn, alternating | "Your prompt" / "Search's response" pairs |
| Markdown: headings, bold/italic, nested lists, tables, code blocks, blockquotes, links | Google's HTML |
| `$…$` / `$$…$$` math, rendered by KaTeX in pi-web | reconstructed (see [Math](#math-reconstruction) below) |
| Provenance entry (`custom` type `google-ai-mode.import`, not sent to the model) | source file hash, snapshot times, flags |
| Timestamps | thread date from the export (JSON: exact to the ms; HTML: seconds, in your account's zone). Per‑turn times are approximated: +1 s per turn |

Assistant messages are labelled `provider: google`, `model: gemini-ai-mode`, usage 0 — they are history, not
model calls.

**Not preserved / known limits**

- Google exports at most **100 prompt/response pairs per thread**; the first pair is repeated many times (an
  export artifact that the converter removes). Threads that hit the cap are flagged `CAPPED@100` in the manifest
  and may be missing later turns. There is no other official export that avoids this.
- Per‑turn timestamps are not in the export (only the thread date).
- Images, uploaded files and "thinking" sections are not part of the export.
- Google strips its **citation chips** (`[1]`, `[2]`…) from exported answers. That is fine for citations, but a
  math token that *looks* like a chip — e.g. `[0,1]` inside `\([0,1]\)` — is dropped too and leaves `()` behind.
  The converter lists every such spot as **SUSPECTED HOLES**; repair the ones you care about in
  `manual/patches.json` (see [Patches](#patches-known-holes)). Remains of chips (a stray " ." or "``") are cleaned.
- Google's Markdown renderer has already stripped some LaTeX before the export exists (`\(`, `\[`, `\,`, `\;`,
  `\{`, `\}`). The converter rebuilds spans and repairs what is unambiguous, then checks every span with KaTeX.
  Anything KaTeX would show as a red error is kept as plain text. Details: [Math and KaTeX](#math-reconstruction).
- "Searched for …" items without a saved answer (quick searches) are skipped unless you pass `--include-empty`.
- Only the **AI Mode** product is supported. "Gemini Apps" chats (gemini.google.com) have a different export layout.

## Requirements

- Python 3.9+ (`zoneinfo`), Node.js 18+ (for the KaTeX check), `unzip`.
- The pi coding agent with `~/.pi/agent/sessions/` (only needed for `--install`; the dry run works without it).
- KaTeX 0.16.47 (the version pi-web bundles) — `bin/setup.sh` installs it into `~/.cache/ai-mode-to-pi`.

## Procedure

### 0. Setup

```bash
git clone https://github.com/romanakmath/google-ai-to-pi-web-exporter.git
cd google-ai-to-pi-web-exporter
bin/setup.sh
```

### 1. Export your AI Mode threads from Google (Takeout)

AI Mode threads are **activity**, so they are under *My Activity*, not under the product called "Gemini"
(that one only contains Gems / Skills / Scheduled Actions and yields an empty export).

1. Open <https://takeout.google.com/> logged into the account you use for AI Mode.
2. **Deselect all**.
3. Search for **My Activity**, tick it.
4. Click the button under it (**"All My Activity included"** / "N selected") and tick **only "AI Mode"**
   (formerly "Gemini Apps"). Untick everything else so the archive stays small.
5. *Multiple formats*: pick **JSON** (exact timestamps, nothing scraped). **HTML** works just as well — both
   contain the same pre‑rendered HTML of the threads; the scripts prefer `MyActivity.json` when both exist.
6. *Next step* → *Export once* → *Create export* → download the zip when the mail arrives.

Keep the zip: it is your archive and the converter's input. It contains your complete conversation history and
session tokens — treat it like a password file and never commit it anywhere.

### 2. Unpack

```bash
bin/unpack-takeout.sh ~/Downloads/takeout-….zip ~/google-takeout/unpacked
# -> ~/google-takeout/unpacked/Takeout/My Activity/AI Mode/MyActivity.html
```

`~/google-takeout` is the *takeout dir* used below (`--takeout-dir`). It also receives the dry‑run output.

### 3. Pilot: convert ONE thread and check it

Pick a thread you know well and match it by a word from its title or text:

```bash
bin/export-pilot.sh 'a word from the thread' --takeout-dir ~/google-takeout --cwd ~/projects/foo
```

The script does a dry run into `<takeout-dir>/out-pilot`, prints a math check, then asks before importing
(`--yes` skips the question). It writes one session into `~/.pi/agent/sessions/--<cwd>--/`.

Verify:

1. Open pi‑web → project `<cwd>` → the thread. Compare a few answers with the original in Google AI Mode
   (headings, lists, tables, links, equations).
2. Count your questions in the Google thread and compare with the number of user turns printed by the script;
   the last question should match. If the thread has *more* turns in Google, the export was truncated at the
   100‑pair cap (nothing the importer can do — see limits).
3. `pi --cwd <cwd> --resume` lists the thread by name.
4. If you re‑import a thread you had **open in pi‑web**, pi‑web keeps serving its in‑memory copy — restart it
   (`--restart` does this for the launchd service `com.agegr.pi-web`, or restart it however you run it).

### 4. Import everything

```bash
bin/export-all.sh --takeout-dir ~/google-takeout --cwd ~/projects/foo          # add --yes to skip the prompt
```

Dry run of all threads → summary from `manifest.csv` (threads, turns, math spans, capped threads) → math check
→ confirmation → `--install` → done. Open pi‑web (it rescans every ~30 s) or `pi --resume`.

Re‑running is safe: the same export always produces byte‑identical files with the same session ids (uuid5 of the
thread's first question), so nothing is duplicated. A newer Takeout export simply overwrites the files of the
threads that changed.

### 5. Options

All scripts accept (see `bin/_common.sh`):

| Option | Meaning | Default |
|---|---|---|
| `--takeout-dir DIR` | folder holding `unpacked/`; dry‑run output goes to `DIR/out`, `DIR/out-pilot` | `./google-takeout` or `$TAKEOUT_DIR` |
| `--cwd DIR` | project folder the sessions belong to (pi‑web grouping) | current directory |
| `--tz ZONE` | IANA zone of the export's timestamps | this machine's zone |
| `--yes` | no interactive confirmation | – |
| `--restart` | restart pi‑web after installing | – |
| `--include-empty` | also import question‑only items | off |

Converter flags (`bin/ai-mode-to-pi.py --help`): `--src`, `--out`, `--match REGEX`, `--install`, `--dump`
(print the Markdown of the selected threads), `--limit N`.

## Files

```
bin/setup.sh            check Python/Node, install KaTeX for the math validation
bin/unpack-takeout.sh   unzip a Takeout archive into unpacked/
bin/export-pilot.sh     convert + import ONE thread (dry run first, asks before installing)
bin/export-all.sh       convert + import ALL threads (dry run first, asks before installing)
bin/ai-mode-to-pi.py    the converter (stdlib Python; deterministic output; reads .json or .html Takeout files)
patches.example.json    template for manual/patches.json (repairs for tokens Google dropped)
bin/check-math.py       report about reconstructed math in a folder of sessions
bin/katex-check.js      validates math spans with KaTeX (called by the converter)
```

Dry‑run output (`out/`, `out-pilot/`) contains `manifest.csv` with one row per thread: title, turns, characters,
math spans, snapshots merged, `capped_possibly_truncated`, `branch`, `suspected_holes`, `patches`, `problems`.

### Patches (known holes)

If `<takeout-dir>/manual/patches.json` exists, both export scripts apply it. Each entry replaces `old` with `new`
in exactly one turn of the matching thread; the repair is recorded in the session's provenance entry:

```json
[{"thread": "a regex matching the thread's first question",
  "old": "text as it appears in the converted thread, with the hole",
  "new": "repaired text ($...$ for math)",
  "note": "what Google dropped and how you verified it"}]
```

Compare the `SUSPECTED HOLES` contexts printed by the converter with the thread in Google AI Mode in the browser.

## How the import looks to Pi

Each thread becomes `<UTC timestamp>_<uuid5>.jsonl` in `~/.pi/agent/sessions/--<cwd>--/`:

```json
{"type":"session","version":3,"id":"…","timestamp":"2026-11-24T09:57:26.000Z","cwd":"<cwd>"}
{"type":"session_info","id":"…","parentId":null,"timestamp":"…","name":"<first question of the thread>"}
{"type":"custom","id":"…","parentId":"…","timestamp":"…","customType":"google-ai-mode.import","data":{…provenance…}}
{"type":"message","id":"…","parentId":"…","timestamp":"…","message":{"role":"user","content":"…","timestamp":…}}
{"type":"message","id":"…","parentId":"…","timestamp":"…","message":{"role":"assistant","content":[{"type":"text","text":"… **For $t \\ge \\tau$:** …"}],"api":"google-ai-mode-takeout","provider":"google","model":"gemini-ai-mode","usage":{…zeros…},"stopReason":"stop","timestamp":…}}
```

A linear `id`/`parentId` chain, 8‑hex ids derived from the session id (so re‑runs are byte‑identical). No system
message is needed — if you continue an imported thread, Pi adds its current prompt as usual.

## Math reconstruction

pi‑web does not render `\(…\)` or `\[…\]`. It only renders `$…$` and `$$…$$`, and only through
[remark‑math](https://github.com/remarkjs/remark-math) + [KaTeX](https://katex.org/) 0.16.47 (the version
`bin/setup.sh` installs, the same one pi‑web bundles). Two different failures get mixed together when math looks
wrong. Only the second one is a KaTeX limitation.

### 1. Google destroyed the source before KaTeX ever sees it

The model writes LaTeX. Google then renders the answer as Markdown and exports that HTML. Markdown unescaping
removes the backslash from `\(`, `\[`, `\,`, `\;`, `\{` and `\}`. The Takeout file therefore has **no math
delimiters**. KaTeX cannot recover a character that is no longer in the file; the converter has to infer it.

We do **not** always know where a math span starts and ends. In a typical export only a handful of spans still
contain `\(` / `\)` (they survived only because they were inside a `<code>` element, which Markdown does not
unescape). Everywhere else the boundary is guessed:

- a balanced `(...)` is math when it contains LaTeX commands, sub‑ or superscripts, relations or function
  application, and no prose words (acronyms, dates and versions are not math);
- a bare letter or a short number counts as math only inside a paragraph that already has math;
- a balanced `[...]` after `: ` / `; ` / ` — ` / `** `, or a whole line of `[...]`, that contains LaTeX was display
  math → `$$…$$`. Brackets may nest (`J[u] = …`), so this is a scan, not a regex;
- `$` amounts in the prose are escaped so remark‑math cannot pair them with a real delimiter.

Inside a span we already decided is math, a few stripped commands are put back. The same characters in prose are
left alone — a semicolon in a sentence is not spacing.

| What the model wrote | What the export contains | What we write | Why KaTeX cares |
|---|---|---|---|
| `\(t \ge \tau\)` | `(t \ge \tau)` | `$t \ge \tau$` | without `$`, remark‑math never calls KaTeX |
| `\[J(u) = \ldots\]` | `[J(u) = …]` | `$$J(u) = \ldots$$` | same, for display math |
| `\inf\{t : A_t = 1\}` | `\inf{t : A_t = 1}` | `\inf\{t : A_t = 1\}` | `{…}` after `\inf` is an *invisible argument*, so the set braces vanish on screen |
| `x \in \{1, 2\}` | `x \in {1, 2}` | `x \in \{1, 2\}` | same |
| `a \; b` | `a ; b` | `a \; b` | a bare `;` is not a space |
| `u_t^2 \, dt` | `u_t^2 , dt` | `u_t^2 \, dt` | `\,` is the spacing command whose backslash Markdown strips |
| `\left(F(\ldots)\right)` | `\leftF(\ldots)\right` | `\left(F(\ldots)\right)` | KaTeX requires a delimiter immediately after `\left` / `\right` |

Brace rule, in short: a `{...}` after `_`, `^`, `\frac`, `\text`, `\mathbb`, … is an argument and stays. A
`{...}` after `\in`, `=`, `\sup`, `\inf`, at the start of the span, or nested inside `_{...}`, becomes `\{...\}`
when it looks like a set (a relation, a `:`, `\dots`, or a comma list). A `;` stays literal only inside an
argument list that already has a comma (`p(t, x; \tau, Z)`); every other `;` in math was `\;`.

Also restored: `_{…}` subscripts that Google turned into emphasis, and prose that a removed citation chip had
wrapped in a `<code>` span. Chip remains (a stray " ." or "``") are removed.

### 2. What KaTeX itself rejects

KaTeX is not LaTeX. It implements a [documented subset](https://katex.org/docs/supported.html). A span it cannot
parse is not shown as source — pi‑web draws a **red error box** for that span and the rest of the message still
renders. The converter therefore renders every candidate with the same KaTeX 0.16.47 (`bin/katex-check.js`) and,
if KaTeX throws, **demotes that span to plain text**. You see the source instead of a red box. The dry‑run log
prints each one as `demoted (KaTeX error):`. If KaTeX is not installed, math is imported unvalidated — run
`bin/setup.sh`.

Things that throw, and what we do:

- `\left` without `\right`, or `\right` not followed by a delimiter. Dropped parentheses are reinserted (see the
  table). A span that is still unbalanced after that is demoted.
- `&` used as the word "and", including inside `\text{A & B}`. In KaTeX `&` is an alignment column separator
  unless it is written `\&`. We escape it when the span is not a `\begin{...}` alignment.
- a command from a package KaTeX does not implement, or a span whose boundary we guessed wrong (prose pulled in,
  or a bracket that was never display math). Those stay demoted; the log names them so they can be patched.

On the Takeout this repository was tested against, the repairs above bring the demotion count to **0**.

### Still not recoverable

These are gone from the export. KaTeX cannot invent them, and neither does the converter:

- a citation chip that was also math, such as `[0,1]` inside `\([0,1]\)`. Google deletes the chip and leaves
  `()`. The dry run lists every such spot as **SUSPECTED HOLES**; put the token back by hand in `patches.json`.
- a comma the model typed, versus a lost `\,`. We restore `\,` where a thin space usually sits (`u^2 , dt`,
  `,x`). We never invent `\cdot`: that is a word command, so Markdown would not have stripped it — if the export
  says `,`, it was not `\cdot`.
- which delimiter a dropped `\right` used. We assume `(` / `)`.
- turns past Google's 100‑pair cap.

## For maintainers: what the Takeout HTML looks like

`My Activity/AI Mode/MyActivity.html` is a Material‑Design‑Lite list; each `<div class="outer-cell">` is one
thread **snapshot**:

```
Searched for <a href="https://www.google.com/?udm=50&mstk=…&q=…">the question typed at that moment</a><br>
Nov 24, 2026, 10:57:26 AM CET<br>
<p><strong>Your prompt:</strong><br>…</p><p><strong>Search's response:</strong><br>…HTML…</p>  (repeated)
```

- the first prompt/response pair is repeated as a byte‑identical *prefix* (removed), followed by the follow‑ups;
  at most 100 pairs per snapshot;
- a thread continued on a later day produces another snapshot with the same first prompt; snapshots whose
  prompt lists are compatible are merged (the longest wins), divergent ones become separate sessions;
- entries without any pair ("Searched for …", plain text, no link) have no saved answer;
- the response HTML uses `p, h1–h4, ul/ol/li, strong, em, code, pre, a, table, blockquote, hr` — no images;
  links carry session‑bound tokens in their `href`s, which is one more reason the export must stay private;
- citation chips are stripped from responses, but each chip leaves a backtick‑like toggle: text between two chips
  can end up inside one `<code>` span and an unpaired chip leaves a literal "``";
- the JSON export (`MyActivity.json`) is a list of records with `title`, `titleUrl`, `time` (ISO 8601, UTC, ms) and
  `safeHtmlItem[].html` holding exactly the same rendered HTML (verified over 163 threads: identical).

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Export contains only `Gemini/gemini_scheduled_actions_data.html` | You ticked the product "Gemini". Use **My Activity → AI Mode**. |
| `Takeout file not found` | Unpack the zip with `bin/unpack-takeout.sh` or pass `--takeout-dir`. |
| `nothing matched '<regex>'` | Regex is matched against titles and text; try a shorter word. |
| Math shows raw `(t \ge \tau)` in pi‑web | The thread was open in pi‑web before the import → restart pi‑web. |
| `SUSPECTED HOLES` lists a `()` | A math token was dropped as a citation chip; check it in AI Mode and add a patch. |
| A thread is shorter than in Google | Export truncated at the 100‑pair cap (`CAPPED@100` in the manifest). |
| `WARNING: KaTeX not installed` | Run `bin/setup.sh` (math is then imported unvalidated). |

## Not supported

- Bidirectional sync or writing back to Google (no API), Gemini Apps chats, images, per‑turn timestamps.
