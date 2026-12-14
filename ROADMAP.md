# Roadmap

What is shipped, what is next, and what is deliberately not on the list. Items marked **(design
done)** have a written design in [docs/etude-reutilisation.html](docs/etude-reutilisation.html);
items marked **(proposal)** are ideas, not commitments.

## Shipped — v0.13

- **Cleanup session** on a closed session's group (v0.13): it deletes at once the files of the session's documents and its conversation under `~/.claude`, so `claude --resume` stops listing it. An open session is refused before anything is touched.
- **Rename** on a resumable session's group (v0.13): it appends to the transcript the title line `/rename` writes, in Claude Code's compact form, and refuses an open session or a title it cannot write.
- **Last used date** on each session's group (v0.13): the date of the session's latest transcript, in whichever project folder it was written.
- **Drag and drop** a document onto another session's group (v0.13): it goes under that session, or out of its session onto the group of documents without one. A session that cannot be resumed refuses the drop.

## Shipped — v0.11

- **The Windows tray icon offers only Restart daemon** (v0.11): its menu no longer lists the tracked
  documents, a list that grew too long too fast. The icon's colour and tooltip still say what the
  daemon holds, a left click opens the home page, which keeps every other control.

## Shipped — v0.10

- **A page can hand a text to its session** (v0.10): a page that is a tool (a checklist, a task
  board) calls `window.docpin.send(text)` from its own script, on a click of the user; the text takes
  the notes' three ways, word for word, and the session is told it came from the page, not from the
  user's keyboard. The promise resolves with where it went, or is rejected with the reason. It adds
  no note and leaves **Resend** alone.

## Shipped — v0.5 to v0.9

- **Resume a closed session from the home page** (v0.9): its id chip opens a terminal tab with
  `claude --resume`, in the folder of its latest document, with no prompt; you type the first message.
  An open session's chip stays a label: it never gets a second tab.
- **A document whose file is gone leaves the list** at the daemon's next pass (v0.9.2), unless unsent
  notes, a waiting session or a delivery still need it. Temporary copies of a repository had left
  hundreds of “file missing” rows.
- **The home page shows the docpin version** after its title (v0.9.3).
- **Updates reach the daemon at the next session start** (v0.8): the plugin installs its new code and
  restarts a daemon still running the old one, including one docpin started itself without systemd
  (macOS, Linux without `annotate service`), never one started by hand.
- **What changed since the last send glows** (v0.7): every send keeps a copy of the document (outside
  the repository); the page compares it block by block with the file, makes what is new or changed
  glow softly, keeps removed passages closed in its panel, folds the sections already read, and offers
  a navigator and **Mark as read**. The panel starts folded into a pill that keeps the navigator.
- **Cleanup files** in the header of each group (v0.5): the group's unprotected documents are
  unmanaged at once, and their files are deleted 30 days later if untouched. **Excluded folders**:
  nothing under them is a document, even inside a tracked folder. **Rescan** also drops what is older
  than its window.
- **An older launcher can no longer take the daemon back** to its version (v0.5.2): a session opened
  before an update keeps the old `annotate` on its PATH, and it used to repoint the running code.

## Shipped — v0.4

- **Carry a conversation to your other machine** (`sync.py`): **Send** seals the transcript on this
  machine (compressed, AES-256 through `openssl`, HMAC-checked) and puts it in your Google Drive's hidden
  application folder, or in a folder another program syncs; the other machine's daemon looks every
  minute, puts the conversation where `claude --resume` finds it, in its own clone of the same
  repository (found by its remote), and offers **Resume here**. Off by default; only the folders you
  allow may send. The route was measured first, on 2026-10-12: a transcript copied into the other
  machine's project folder resumes there intact, works in the new folder, and the trip back works.

## Shipped — v0.3

- **A Claude Code plugin, and its own marketplace**: `/plugin install docpin --marketplace
  elphono/docpin`. The plugin runs a stable copy of the code (never the version folder Claude Code
  deletes 14 days after an update), starts the daemon on demand, and puts `annotate` on the sessions'
  PATH. Installing, updating and the on-demand start were measured in an empty home directory.
- **The annotatable-documents skill**: what a session writes, where, how it hands it over and answers
  the notes. Its eval runs a session with and without the plugin (`claude plugin eval .`).
- **visual-first**, an optional second plugin: an output style that draws before it writes, and a
  check that sends a session back to a Markdown document, a page without a visual, or a page that
  loads from the network. What is a document is docpin's answer (`annotate is-document`). On
  2026-10-23 it moved out of docpin, into [eli](https://github.com/elphono/eli), which still asks
  `annotate is-document`.
- **Native Linux and macOS** (macOS untested): the browser through `xdg-open` / `open`, the terminal
  tab through the first desktop terminal found or a `terminal` template in `config.toml`.
- **The inbox route is guarded**: notes are posted only to a session whose peer protocol is one the
  line format was captured under (2.1.289 and 2.1.296, protocol 1); **Resend** puts the last batch
  back if it never arrived.

## Shipped — v0.1 and v0.2

- Hook on `Write|Edit` that registers a session's HTML documents with the session's id, and a daemon
  scan (every 30 s) for what Bash writes.
- Tracked folders chosen from the home page (any folder under `~`, every `.html` under it), and a
  rescan that catches up the files of the last N days without reviving unmanaged documents.
- Annotation layer injected by the daemon: Alt+click pins a numbered note, anchored by CSS selector +
  quote + offset, so it survives corrections. An “orphans” bar keeps unsent notes whose anchor disappeared; sent notes stay hidden until asked for, and leave with their passage.
- Three delivery routes: the session that waits (`annotate wait`), the open session's inbox, a
  Windows Terminal tab that resumes the session. Never a background session.
- Home page and Windows tray icon, with per-document and per-daemon controls.
- Attach a document to any resumable conversation of the machine from the home page (open sessions
  first, filter as you type), or detach it; `annotate sessions` / `attach` / `detach` do the same.
- Local-only HTTP API, hardened against pages that merely target `localhost`.
- Test suite with guards that keep it from touching the real system, mutation harness, `ruff` and
  `mypy` clean, no runtime dependency.

## Next

1. **Carry a session in the same state** **(proposal, priority)**. v0.4 carries the conversation;
   what still stays behind is what runs (an `annotate wait`, a dev server), the uncommitted files, and
   docpin's own state for the session's documents (notes, references). Next: send the documents' state
   with the conversation, and offer to commit and push before sending. A public server, if there is an
   audience, keeps the same sealed format: the server only holds bytes it cannot read.
2. **More than pins: highlight, circle, strike-through** **(design done)**. Each annotation gets a
   `kind`; text kinds anchor on an exact quote with a 32-character prefix and suffix (the Web
   Annotation `TextQuoteSelector` idea), which survives block reordering where a selector does not.
   The tool is chosen in the bar, as in a screenshot tool — no gesture recognition. The prompt changes
   by one word per note.
3. **Watch the inbox route.** Posting into an open session's inbox relies on a line format that Claude
   Code does not document (captured on real messages, frozen by `tests/test_inbox.py`). Re-capture
   it when `peerProtocol` changes, and switch to a documented interface if one appears.

## Later

- **A menu-bar icon** on Linux and macOS **(proposal)**, as the tray icon does on Windows. Today
  `annotate open` opens the home page there.
- **A browser extension** **(design done, deferred)**, only for pages the daemon does not serve (an
  external site, a pull request). It would reuse the overlay script and the daemon API as they are.
  Not worth it until that need is real.
- **Other document kinds** **(proposal)**: Markdown rendered by the daemon, so that a session that
  writes `.md` can be annotated the same way.

## Not planned, on purpose

- **A background session answering the notes.** The first real send did exactly that: 2 min 45 s,
  $1.71, a correct fix — and nothing visible to the person waiting at the open session. Notes go to the
  conversation you can see, or to a visible tab.
- **Gesture recognition** (a drawn symbol that means “done”). A button cannot be misread.
- **Notes stored next to the document.** The document lives in a repository; the notes do not.
