# Changelog

All notable changes to Angizo, newest first. Each entry names the branch it came from; all are merged into `main` through pull requests.

## 2026-12-11: Groq only (branch `fix/groq-only`)

### Changed
- **Gemini is no longer called.** Planning and spoken reasoning use Groq (`openai/gpt-oss-120b`) only. `gemini-2.0-flash` is retired (404), and the newer models offered to the key were too slow for a voice assistant on 2026-12-11 (one "Say OK" each): `gemini-3.5-flash-lite` 7.5-21 s, `gemini-3.5-flash` 9 s then 503 "high demand", `gemini-3.8-flash` and `gemini-flash-latest` no answer within 40-60 s. Groq plans in 0.5-2 s. `GEMINI_API_KEY` and `GEMINI_MODEL` are gone from the config and the docs; one in `.env` is ignored. The module keeps its name, `tools/gemini_llm.py`, so imports stay put.
## 2026-12-11: The hosted plan, the microphone, and a guide to Angizo today (branch `docs/hosted-plan-and-guide`)

### Added
- **`docs/HOW_ANGIZO_WORKS.md`**: every current feature (manual stream, observer, terminal crashes, git by voice, code questions, hands-free, memory, Stop, the panel and the cat), how to use it in VS Code, all shortcuts, commands and settings, and the known limits.
- **`README.md` "Documentation: start here"**: a map of all docs, with a note that the older design notes are out of date in places.

### Changed
- **`docs/ONE_CLICK_SETUP.md` is now the hosted plan.** Decision: Angizo's future is a hosted service (sign-in, BYOK as a setting, opt-in usage events to improve it). It covers:
  - what moves to the server (the agent) and what moves into the extension (mic, speaker, git, reading files), using the `editor_request` pattern that already exists;
  - accounts, privacy and latency;
  - **the microphone:** the six problems already solved (panel can't record, quiet mics, slow transcription, other apps' calls, the key over Brave, two windows);
  - six options for recording in the hosted design, with a recommendation (re-test the panel first, else a small audio helper program);
  - seven tasks with "done when" checks;
  - the bundled-executable plan, kept as a short-term option.
- `CONTEXT.md` and `HANDOVER.md` point to the new docs. `CONTEXT.md` asks every pull request to keep the changelog, the guide, the setup and the plan up to date.

## 2026-12-11: One-click setup plan and CONTEXT.md (branch `docs/setup-plan-and-context`)

### Added
- **`docs/ONE_CLICK_SETUP.md`**: why Angizo's backend runs on the user's computer (mic, speaker, git, code and memory are local; only the AI calls are cloud), three ways to make it installable, and the recommended one as six tasks with "done when" checks: keys in VS Code's SecretStorage, the extension starts the backend itself, one executable per OS built in CI, download on first run with a checksum, development mode kept, clean-machine tests.
- **`CONTEXT.md`**: a project summary for the team's coding agents (Antigravity and others): what Angizo is, how the parts fit, where things are, the rules (protected `main`, changelog, tests, no keys, credit use, sandbox), current state and open work.
- `HANDOVER.md` points to both.

## 2026-12-11: Code search fixes from the first live test (branch `fix/code-search-live`)

Found by asking two questions by voice in VS Code (sandbox `playground`, cursor in `charge()` in `payment.py`). "What does this function do?" was answered right from the editor in 0.5 s. "Where is the payment status checked?" was answered wrong: "only on line 10, nothing else checks it", although the search had found `get_payment_status` (line 15) first.

### Fixed
- **Two malformed tool calls in a row no longer end the search.** `gpt-oss-120b` sometimes sends a tool call Groq can't parse (400 `output_parse_failed`). After the second one in a row the agent stopped looking and answered from what it had. Now that round is lost, and it goes on with the rounds left.
- **After a search, it reads the file before answering, even when the editor shows code.** The push to read first used to be skipped whenever the editor showed code. But if it searched, what's on screen wasn't the answer: here, `charge()` on screen led it to line 10. Answers taken from the editor alone (no search) still need no extra read.

### Tests
- `test_code_agent.py`: 34 passed (new: reads after a search with other code on screen; two malformed calls lose a round, not the question).
## 2026-12-11: API keys out of the log (branch `fix/keys-out-of-logs`)

### Fixed
- **The backend log printed the Gemini API key.** The key was sent in the request URL, and httpx logs every request URL at INFO. The key now goes in the `x-goog-api-key` header, and httpx/httpcore log only warnings. Test: `backend/tests/test_no_keys_in_logs.py`. Anyone who shared a backend log from before this fix should rotate their Gemini key.

## 2026-12-10: Agentic code search, with the editor's context (branch `feat/agentic-code-search`, extension 0.5.0)

### Changed
- **Code questions are answered by an agent that looks, not by word-overlap retrieval.** `backend/tools/code_agent.py` runs a capped tool-calling loop on Groq: `search_code`, `read_file` and `find_symbol` (`backend/tools/code_search.py`), at most 4 rounds and 15 s of working time, then two spoken sentences. `query_codebase_rag` is now `ask_about_code`; `rag_engine.py` stays only as the evaluation's baseline.
- **It sees the editor** (`angizo-extension/src/editor-context.ts`, `backend/tools/editor_bridge.py`): the open file, cursor, lines around it, selection and errors, sent as they change; definitions and the function around the cursor come from VS Code's language servers when a question is asked.

### Evaluation
`backend/evals/code_search_eval.py`: 36 questions about Angizo's own code at commit `de049c7`, each with the file that holds the answer and words the answer must contain; the old retrieval and the agent on the same model (`gpt-oss-120b`, waiting out rate limits instead of falling back).

| | Right file found: old → agent | Correct: old → agent |
|---|---|---|
| all 36 | 22% → **89%** | 33% → **81%** |
| editor (10) | 0% → 100% | 0% → 100% |
| where (12) | 8% → 92% | 58% → 83% |
| behaviour (14) | 50% → 79% | 36% → 64% |

The agent averages 3 LLM calls and about 2,750 tokens per answer (old: 1 and 750); median 16 s in the evaluation, including waits for Groq's per-minute limit.

How it got there, honestly:
- Runs on 2026-12-03 and 12-04 were invalid: the network dropped (DNS failures) and then Groq's free tier refused everything after its **200,000 tokens a day** for the model ran out. The evaluation now waits for the network, stops when Groq returns nothing twice in a row, and reports tokens per answer.
- The first clean "where" run (2026-12-10) scored 50% correct, below the old system's 58%: the 15 s time limit counted rate-limit waits, so the agent answered after one search; results were ordered partly alphabetically, so the right file fell off the list; and it answered from search lines without opening a file. After fixing those three (waits don't count; files ranked by relevance; one push to read first), the same 12 questions scored 83%.
- The editor group ran before those three fixes (they don't affect answers taken from the editor); the where and behaviour groups ran after.

### Fixed
- **Typing no longer delays TypeScript's error reports.** The first version asked the language server for the function around the cursor after every change; in the end-to-end test that held back the syntax-error report for over 60 s. It is now asked only when a question comes.

### Tests
- Backend: all pass, including 32 in `test_code_agent.py` (search, reading, secrets never read, the loop and its limits, the push to look again or read first, rate-limit waits not counted, relevance ranking, the editor bridge and asking for the context only on a question).
- End-to-end (VS Code): 26 passed (new: the editor's state goes to the backend without the symbol; symbol lookups; the context with the symbol when asked). In the test the TypeScript server hadn't loaded yet, so the symbol answers were empty: those checks cover the wiring, not the language server's answers.

### Not checked yet
- A code question asked by voice in a real VS Code window.

## 2026-12-10: Handover guide (branch `docs/handover`)

### Added
- `HANDOVER.md`: setup, a safe demo in the sandbox, what works where (hands-free needs Speko; the floating cat and the other-app pause are Windows only; Groq's daily limit), tests and their cost, how we work, and open work.
- `backend/.env.example`: every key, marked required, recommended or optional. The README points to both.

## 2026-12-05: Stop button, and the mic key always works (branch `fix/mic-key-and-stop`, extension 0.4.1)

### Added
- **Stop speaking.** `Angizo: Stop Speaking` (`angizo.stopSpeaking`): **Escape** while Angizo is talking, **Ctrl+Alt+S** at any time, the **■ Stop** button next to "Saying" in the panel, or a click on the status bar item while it says "speaking". It stops the whole reply, not just the sentence playing: a reply is spoken in two parts (its first sentence, then the rest), and a rest that arrives after Stop is shown in the panel but not played. The next thing Angizo says (an ack, an answer, a notice) is heard as usual. Escape only belongs to Angizo while it is speaking (`angizo.speaking`), and not while a suggestion list, find box, quick open, rename box or snippet is open.

### Fixed
- **The mic key was ignored while another app held the microphone.** With hands-free on, Ctrl+Alt+Space records through hands-free, which threw away anything said while another app (Brave, here) had the mic open, with no sound or message. A key press is always meant for Angizo, so it is no longer checked against other apps; only the wake phrase is.
- **Speech set aside for another app is no longer dropped silently.** Angizo says "I didn't act on that, because Brave is using the microphone. Press Control Alt Space to talk to me anyway."
- **"Hey Angizo" on its own, after the mic key or mid-conversation, now listens for the command.** It used to ask for a new recording while the current one was still marked as running, which was refused, so nothing listened.

### Tests
- Backend: new in `test_handsfree.py` (the key works while Brave has the mic; key then "Hey Angizo" alone then the command; the spoken notice; app names) and `test_voice.py` (Stop silences the rest of the reply, clip or stream; without Stop the rest plays; the mic key after Stop lets Angizo speak again).
- End-to-end (VS Code): 23 passed (new: the Stop command and its keys send `stop_speech`). One earlier run had 2 unrelated checks fail; they passed on the rerun.

### Not checked yet
- Stop and the key-over-Brave case with your own voice and speakers.

## 2026-11-29: Memory, conversation mode, and stepping aside for other apps (branch `feat/memory-conversation`, extension 0.4.0)

### Added
- **Memory that lasts across restarts** (`backend/tools/memory.py`). Per project folder, Angizo writes down one short line for every command you give, every answer it speaks, and everything it notices on its own (an error, a change made outside the editor, a commit). SQLite at `~/.angizo/memory.db`.
  - The planner sees the recent conversation (the last 12 lines, from the past 6 hours), so "explain that error", "commit those" and "push it" mean what was just said. Commands that point back ("that", "it", "those", "again") skip the fast path and go to the planner, which writes the specifics into the tool call. In the live check, "how would I test it" after "what does payment.py do" searched for `payment.py`.
  - The greeting says where you left off: "Last time, you asked: commit my changes."
  - Only what was already said or typed is kept, never code or file contents. Lines older than 30 days go, and each project keeps at most 500. The conversation is given to the LLM as a record, marked as never to be followed as instructions.
  - **Angizo: Forget What Angizo Remembers About This Project** (`angizo.forgetMemory`) deletes it, after a confirmation. `ANGIZO_MEMORY=off` keeps nothing; `ANGIZO_MEMORY_DB` moves the file.
- **Conversation mode** for hands-free. After "Hey Angizo", Angizo stays in the conversation: every time it finishes answering, it listens again without the phrase, for as long as you keep talking. It ends after 8 s of silence following an answer, or when you say "thanks", "that's all", "never mind" and the like (on their own: "thanks, now push it" is a command). "Hey Angizo" said again mid-conversation just keeps it listening. The panel shows "Hands-free: in a conversation, just talk".
- **Hands-free steps aside while another app uses the microphone** (`backend/tools/mic_users.py`, Windows). When you talk to Claude, Copilot or anyone on a call, "Hey Angizo" in what you say is not taken, a conversation ends, and the panel shows "Hands-free: paused, claude.exe is using the microphone". It comes back by itself when the app lets go.
  - How it knows: Windows keeps an audio session for every app with the microphone open (the volume mixer reads the same list). A session counts when it belongs to another process and is actually taking in sound (active, or its level meter above zero). An app that only keeps an idle session, as Steam does, does not count. The state flag alone wasn't reliable on this machine: a capturing session could read "inactive".
  - First tried: the registry record Windows keeps of which apps used the microphone. On this build (26300) it did not change while an app held the mic, so it isn't used.
  - Needs `pycaw`, `comtypes` and `psutil` (Windows only in `requirements.txt`). On other systems, or without them, hands-free behaves as before.
- **One window listens at a time.** Turning hearing on in a window stops it in the others ("Hands-free: listening in another window"), so two windows can never both answer "Hey Angizo". With hearing on, the window you switch to takes over the microphone.

### Tests
- Backend: 313 passed. New in `test_memory.py` (20), `test_mic_users.py` (6) and `test_handsfree.py`:
  - memory: order, projects kept apart, survives a restart, retention, cutting, forgetting, off; the planner gets the conversation for a back-reference and the fast path otherwise; a real session records the command and answer and plans the next with them; forget over the socket.
  - conversation: several turns without the phrase, ending on silence; "thanks" ends it and isn't run; "Hey Angizo" again keeps listening.
  - other apps: "Hey Angizo" said while another app has the mic is not taken; pausing and coming back; a conversation ends when another app takes the mic; the watcher's logic; and, on Windows, a real process holding the mic is seen.
  - one window: turning hearing on in a second session stops it in the first.
- End-to-end (VS Code): 22 passed (new: the forget command is registered).
- Live: the watcher named `python.exe` while it held the mic and nothing before or after; Steam's idle session was ignored. Memory: two questions in separate sessions, the second resolved "it" to `payment.py`.

### Not checked yet
- Conversation mode and the pause with your own voice, while talking to Claude or Copilot.

## 2026-11-29: One voice, agreed per window (branch `fix/one-voice`, extension 0.3.0)

### Fixed
- **Angizo was heard twice.** The backend started speaking in 0.2, but a VS Code window still running older Angizo code (open since before, never reloaded) didn't know: its panel read every line again with Windows' built-in voice. Each side guessed from the messages who should speak, so a version mismatch meant two voices.

### Changed
- **Who speaks is now agreed, every time a window connects** (protocol 2):
  - The window says `hello`: `{"protocol": 2, "client": "angizo-vscode", "version": "0.3.0", "voice": "backend" | "panel"}` (new setting `angizo.voiceOutput`, `backend` by default).
  - The backend answers `hello_ack` with `voice` and the reason, and logs it ("angizo-vscode 0.3.0: the backend speaks (the backend plays it on this computer's speaker)").
  - The backend speaks only if the window asked, `ANGIZO_VOICE` allows it, the window is on the same computer (a hosted backend can't reach the user's speakers), and a speaker opens. Its speaker is only opened then.
  - A window that never says hello, meaning any Angizo before 0.3.0, gets the panel voice: the backend stays silent and leaves the audio in. One voice whichever versions meet.
  - A window can ask again at any time (the setting changed); the backend stops its own voice before handing over.
- **The panel follows the decision instead of guessing.** The only place it can use the system voice speaks only when the panel is the voice. Before the answer, nothing is said; spoken lines asked for meanwhile wait and then go to whichever side speaks. When the backend goes away, the panel becomes the voice, so it can say the backend is down.
- States the panel must always know (who speaks, the cat's state, hands-free, the floating cat) are sent again whenever the panel loads, so they can't be lost or arrive late.
- A backend from before the agreement (0.2) still works with this extension: it rejects `hello` (that error is hidden) and marks its messages as spoken by itself, which counts as "backend".

### Tests
- Backend: 271 passed. New: a window that never says hello keeps the panel voice and no speaker is even opened; a local window asking for the backend gets it; the panel speaks when the window asks for it, `ANGIZO_VOICE=panel`, the window is on another computer, or no speaker opens; switching mid-session stops the backend first; over a real socket, the hello exchange, an old window getting the audio, and a remote window.
- End-to-end (VS Code): 21 passed. New: hello is the first message with the version and setting; while the backend speaks, spoken lines go to it; changing `angizo.voiceOutput` asks again and the panel takes over, with nothing sent to the backend to say.

## 2026-11-29: Fixes from the first live end-to-end run (branch `fix/atomic-saves`, extension 0.2.1)

A live run (the real backend, the sandbox playground open in VS Code, files edited by Claude Code, and the voice git agent asked for the status and to commit) turned up these:

### Fixed
- **Temporary files from safe saves were announced.** Claude Code and many tools save by writing `payment.py.tmp.20436…` and renaming it over `payment.py`; Angizo said "New file payment.py.tmp.20436… created." A new file that is gone again by the time it would be announced is now skipped; the change to the real file is reported as usual.
- **On Linux and macOS a safe save looked like a new file.** There, renaming a temp file over an existing one is reported as a file *created*, not changed (Windows reports a change), so the edit was dropped as a duplicate (CI on Linux caught it). A "new" file that Angizo has already seen, or that git has committed, is now treated as a change.
- **Answering a question now stops Angizo reading it.** Alt+Y, Alt+N, the panel's buttons or a spoken yes used to leave the rest of the question playing (in the live run, for 27 s).
- **Two windows no longer talk at once.** Each VS Code window has its own session and speaker; they now take turns, since one computer has one pair of ears.
- **The extension version is now 0.2.1** (0.2.0 was a local install during the run). Installing a build with the same version (0.1.0) left VS Code on the old files, so the windows ran the 5 PM build. A window from before 0.2.0 also reads every line with Windows' built-in voice while the backend speaks, which is why two voices were heard: reload those windows.

### Measured live (2026-11-29)
| Check | Result |
|---|---|
| Claude Code added `withTax` to `app.ts` (file closed) | "Changed outside the editor: app.ts. withTax calculates total price including tax by summing prices and applying rate, rounding to two decimals. 4 lines added." |
| "What is my git status" | "Checking your status." played at once (1.8 s); the answer after 4.2 s: "On main, 3 changed files: app.ts, auth.py and payment.py. Added a new withTax function…" |
| "Commit my changes", then yes | asked aloud with a suggested message, then "Committed 3 files" (commit `1e59098` in the sandbox) |
| Greeting | "Good evening, Angizo. You're on main, with no changed files…" (the sandbox's git user name starts with "Angizo") |

### Tests
- Backend: 258 passed (new: answering stops the speech; two speakers take turns).
- End-to-end (VS Code): 18 passed (new: a safe save reports the real file, not the temp file).

## 2026-11-29: Angizo notices files changed by tools outside the editor (branch `fix/outside-edits`)

### Fixed
- **Changes saved by a tool outside VS Code are now told** (`angizo-extension/src/observer/outside-edits.ts`). Claude Code and other agents write straight to disk, so Angizo used to notice them only in files open in the editor. Tested in a real VS Code window, writing files the way such a tool does:

  | What the outside tool did | Before | Now |
  |---|---|---|
  | Edited a file open in the editor (saved) | told | told (unchanged) |
  | Edited a file that isn't open | **nothing** | told |
  | Edited an open file that has unsaved edits | **nothing** | told |
  | Created a file | told | told (unchanged) |
  | Wrote broken code into an open file | told, with the syntax error | same |
  | Ran a command that crashed in its own process | nothing | nothing (only VS Code's terminals are watched) |

  - Several files written in a row become **one** summary once the tool has been quiet for 2.5 s: which files, lines added and removed, and what the added code does (one sentence from the LLM, from the added lines only).
  - Lines are counted against what the file last held (when it was opened, saved or changed), or its last commit.
  - VS Code's own saves are not reported.
- **Edits are no longer credited to Copilot.** Angizo can't tell Copilot, Claude, another AI extension or a paste apart, so the narration, the status bar, the editor banner and the panel now say what changed ("6 lines added to ws.py", "New file payment.py created", "Changed outside the editor: ..."), not who changed it. The LLM prompt no longer says the code came from Copilot either.
- `.gitignore` and `.github/` files were skipped because the ignore rule matched `.git` anywhere in a path; it now matches whole folder names only.

### Tests
- Backend: 256 passed (new: the outside-edit summary with and without code, and new-file wording that names no tool).
- End-to-end (VS Code): 17 passed, with 3 new checks: changes to two closed files become one summary with the added code, said once; an outside change to an open file with unsaved edits is reported; saving in VS Code is not.

## 2026-11-29: The panel shows what Angizo is doing, not a chat (branch `feat/panel-status-board`)

### Changed
- **The panel is redrawn as a board, in the cat's style** (thick rounded outlines, VS Code's own theme colours, so light, dark and high-contrast themes work; no web fonts). People using Angizo already have Claude Code or Copilot for chatting, so the panel no longer looks like one. From top to bottom:
  - **Now:** what Angizo is doing in large type ("Waiting for your yes"), with the key that matters ("Alt+Y for yes, Alt+N for no"). Screen readers announce it. The cat shows here only when it isn't floating over the editor.
  - **Saying / Last said:** the words Angizo is speaking, so people nearby can follow without sound.
  - **The yes/no question**, in the only coloured box, with its keys.
  - **What it noticed:** one line per event (your commands, Angizo's answers, errors, Copilot's edits), each with an icon and the time. **▷ says it again.** The list keeps the last 60 and scrolls by itself.
  - **Switches:** hands-free, the mic (with its key), and **Type instead** for quiet rooms.
- Mic housekeeping ("Microphone listening…", "Transcribing…") and raw backend messages no longer fill the feed; the "Now" line shows the state instead.

### Tests
- The panel's real template and script were rendered in Edge, in dark and light, with and without the floating cat, fed sample messages.
- End-to-end (VS Code): 14 passed. One earlier run failed two checks because VS Code's TypeScript checker reported the syntax error late; the next run passed.

## 2026-11-29: The backend speaks, and the panel opens only when asked (branch `feat/backend-voice-panel-toggle`)

### Changed
- **Angizo's voice plays from the backend, not from the panel** (`backend/tools/voice_out.py`, `backend/api/voice_router.py`). The panel is a web page, and VS Code only builds a sidebar's web page when it is shown, so Angizo used to open the panel at startup just to have somewhere to play sound. The backend runs on the same computer and already uses the microphone, so it now uses the speakers too:
  - Replies, streamed Speko replies, acknowledgements and narrations play on the default speaker, in order. The text still goes to VS Code.
  - The beeps play there too: mic on and off, and the tick while a command is being worked on. So do the short lines VS Code asks for ("Hearing on.", the observer status): the extension sends them to the backend as `say`, and the observer's beeps as `earcon`.
  - The mic key, a new command and "Hey Angizo" cut it off at once, as before.
  - Hands-free knows exactly when Angizo is talking, so its own voice is never taken for someone speaking, with no round trip through the panel.
  - Every message from the backend says `"voice": "backend"`, so the panel plays nothing itself. Audio the backend can't play (an MP3 from ElevenLabs, the last fallback) is left in the message, and the panel plays it.
  - `ANGIZO_VOICE=panel` puts everything back in the panel. With no speaker found (or no PortAudio, as in CI), it does that by itself.
- **The panel stays closed until you ask for it.** **`Ctrl+Alt+P`** (`angizo.togglePanel`), a **right-click on the floating cat**, or the new **Angizo item in the status bar** shows or hides it. It still opens by itself if it has to play something (the backend is not running, or left an MP3).
- **What Angizo is doing is worked out in the extension** (`src/cat-mood.ts`), not in the panel, so the floating cat moves even when the panel was never opened. The status bar item shows the same state (ready, listening, thinking, speaking, waiting for your yes or no, something went wrong).

### Tests
- 16 tests (`backend/tests/test_voice.py`, a fake speaker, so nothing is played): clips in order, streams played as they arrive, a failed stream's fallback, cutting off, MP3s left for the panel, the mic beeps, the tick until the answer, and the speaker's callbacks running on the event loop. The other backend tests set `ANGIZO_VOICE=panel`.
- The end-to-end test now checks that the panel stays closed at startup and that `Ctrl+Alt+P` opens and hides it.
- Played half a second of silence through the real speaker: it opened and finished in 0.76 s.

### Not checked yet
- Hearing a real reply from the backend on the speakers (it uses Speko or Sarvam credit), and hands-free follow-ups with the backend's voice.

## 2026-11-29: The floating cat (branch `feat/floating-cat`)

### Added
- **The cat floats over VS Code and can be dragged anywhere** (`angizo-extension/overlay/cat_overlay.py`, `src/cat-overlay.ts`). VS Code extensions cannot draw over the editor, so the cat is its own small see-through window, always on top of VS Code. It starts in the bottom-right corner; drag it anywhere and it stays there (saved in `~/.angizo/cat.json`, and moved back if that screen is gone). It shows the same six states as before, animated, follows the light or dark theme, and hides while another app is in front. Clicking it works like the mic key. Dragging or clicking it does not take focus from the editor.
- While the cat floats, the panel does not show a second one. The panel stays, because it plays Angizo's voice.
- **Ctrl+Alt+H shows a "Hands-free on/off" badge above the cat for about a second**, instead of the panel switch (removed). With no floating cat, the status bar shows it instead.
- Commands **Angizo: Show/Hide the Floating Cat** and **Angizo: Move the Cat Back to the Corner**; settings `angizo.floatingCat` (on by default) and `angizo.pythonPath` (the Python that runs the window; empty means the backend's `.venv`, else `python`).
- The frames are made from the panel's own cat by `scripts/render_cat_frames.py` (headless Edge, every animation paused at 8 moments, in dark and light), so the floating cat always matches the SVG. Run it again after changing the cat.
- 4 tests (`backend/tests/test_cat_overlay.py`, Windows only): every frame exists, every command is accepted and it exits cleanly, a corner move is saved, and a saved spot is used next time. The VS Code end-to-end test turns the floating cat off, so no window appears on screen during tests.

### Limits
- Windows only for now (it uses Tk's see-through colour and Win32 window styles); elsewhere the cat stays in the panel.
- Edges are cut out against a colour close to the theme's background, so on an unusual editor background a thin dark or light rim can show.

## 2026-11-29: Hands-free mode, "Hey Angizo" and a greeting (branch `feat/jarvis-voice-mode`)

### Added
- **A greeting when VS Code opens** ("Good evening, Poushali. You're on main, with 2 changed files. Say Hey Angizo when you need me."). The name is the first word of the repo's git `user.name`. Said once per window, not on reconnects; the `angizo.greeting` setting turns it off.
- **Hands-free hearing: say "Hey Angizo" and talk** (`backend/api/handsfree.py`, `backend/tools/wake.py`).
  - One microphone stream stays open. A level gate on this computer notices when someone starts talking; nothing is sent while nobody talks.
  - That sentence (with the half second before it, so "Hey" is not cut off) is recorded silently and transcribed by a Speko live stream that is kept connected, which costs nothing while idle. If it opens with the name, the rest runs as a command: "Hey Angizo, review my diff" in one breath. "Hey Angizo" alone gets a blip and the next sentence is the command. Anything else is dropped without a sound, and the panel never reacts to it.
  - The name only counts at the start of a sentence (after at most two words like "hey"), so "I built Angizo" does not wake it. Spellings heard live (Angiezo, Anghizo, anguizo) and close matches count.
  - While Angizo is talking, its own voice is not taken for someone speaking (the panel reports `speech_start` and `speech_done`).
  - **Follow-ups need no phrase.** When Angizo finishes answering, it listens once more for 5 s, so "now push it", or "yes" to a question, just works. Silence ends the conversation quietly.
  - With hearing on, `Ctrl+Alt+Space` also records from the open stream.
- **A hands-free switch in the panel**, next to the mic ("Hands-free: off" / "Hands-free: on, say "Hey Angizo""), and **`Ctrl+Alt+H`** (`angizo.toggleHearing`). Off closes the microphone completely: the name can be said any number of times (in a pitch, say) and nothing is heard or spent. The choice is kept across restarts. **Off by default.**
- **A local engine as well** (`ANGIZO_WAKE_ENGINE=local`): openWakeWord hears the phrase on this computer, so nothing at all is sent until it fires. It needs a model for the phrase (`ANGIZO_WAKE_MODEL`, a built-in name or a path to a custom `.onnx`); there is no ready-made "Hey Angizo" model yet. openWakeWord 0.6.0 and onnxruntime are installed in the backend's venv, with the feature models.
- 20 offline tests (`backend/tests/test_handsfree.py`).

### Measured live (2026-11-29)
| Check | Result |
|---|---|
| Speko live stream open for 40 s, no audio sent | nothing billed (`usage: {}`), not closed by Speko |
| 20 s of digital silence sent | 20 s billed (`duration_ms: 20000`): silence is never sent |
| "Hey Angizo, what is my git status?" (Speko voice, transcribed back) | heard "Hey, Angiezo, what is my Git status?", ran "what is my git status" |
| "Angizo, review my diff." | heard "Anghizo, review my diff.", ran "review my diff" |
| "Hey Angizo." with the 1.2 s of quiet a real recording ends with | heard "Hey, anguizo.", woke |
| "I built Angizo for blind developers." | heard correctly, did **not** wake |

### Not checked yet
- With a real voice and microphone in a real room: how often room talk is transcribed (each sentence costs about $0.003 a minute), and missed or false wakes.

## 2026-11-29: Live transcription through Speko

### Added
- **The mic is transcribed while you talk** (`LiveTranscriber` in `backend/tools/speko.py`, Speko's `wss://router.speko.dev/v1/stt/stream`). The socket opens the moment the recording starts, so connecting happens while you speak. Audio is held back until the silence detector hears speech, then sent with everything recorded before it, so silence is never streamed or billed. When the recording stops, Angizo sends `input.commit` and waits for the `transcript.final` that answers it. Finals Speko sends on its own during pauses are joined in front of it.
- **Fallback:** if the stream cannot connect, errors, or gives no final within 6 s, the recording is uploaded as before (Speko's batch call, then Sarvam). `SPEKO_STT_STREAM=false` turns live transcription off.
- **One HTTPS connection is reused** for Speko's batch transcription and one-shot speech calls, instead of a new connection (and TLS handshake) for every call.
- 9 offline tests: audio held until speech, then sent with its backlog; finals joined; servers without commit ids; nothing streamed when nobody spoke; no connection and no final both fall back; the real recording path with a fake mic, both live and with the upload fallback; the reused client.

### Measured live (2026-11-29, the same 1.8 s clip of "What is my git status?")
| | Time from the end of speech to the transcript |
|---|---|
| Upload after the recording (before) | 6.0 s (Soniox `stt-rt-v5`) |
| Streamed while talking (now) | **1.5 s** (Meta `muse-voice-transcribe-1.0`) |

## 2026-11-29: Replies stream from Speko (branch `speko`)

### Added
- **Agent replies start playing before they are fully made.** Each reply is sent to Speko's streaming TTS (`wss://router.speko.dev/v1/tts/stream`, `SpekoClient.stream_speech` in `backend/tools/speko.py`): `session.configure` (same routing, 24 kHz mono PCM), wait for `session.ready`, then `input.append`, `input.commit`. Audio comes back in binary chunks until `utterance.done`.
- `api/ws.py` (`stream_spoken`) forwards the chunks to the panel as `audio_chunk` messages (about 0.1 s for the first, then about 0.25 s each), after a header with an `audio_stream` id. When the reply is done the whole clip is cached, so the same reply again is instant.
- **The panel plays the chunks back to back** (`SpeechStreams` in `webview/main.js`): each chunk becomes a Web Audio buffer scheduled right after the last. `Ctrl+Alt+Space` or a new command still cuts it off, and chunks that arrive after that are dropped.
- **Fallbacks:** if the stream fails before any audio, the panel gets a one-shot clip instead (Speko's REST call, then Sarvam). If it fails midway, what already arrived is played. `SPEKO_TTS_STREAM=false` turns streaming off.
- The first-sentence prefetch is skipped while streaming, so a sentence is never paid for twice.
- 9 offline tests: the stream protocol against a fake Speko socket, errors before and after audio, a wrong audio format, chunks and caching on the way to the panel, both fallbacks, streaming off, and the skipped prefetch.

### Checked live once (2026-11-29)
- A two-sentence reply (8.2 s of audio) through the stream: ElevenLabs `eleven_v4_turbo`, **first audio after 2.9 s**, the whole clip after 5.2 s. With the one-shot call nothing plays until the whole clip is ready.

## 2026-11-28: Speech through Speko (branch `speko`)

### Added
- **Speko Router for speech-to-text and text-to-speech** (`backend/tools/speko.py`). When `SPEKO_API_KEY` is set, Angizo sends each recording and each spoken line to Speko first. Every request uses the routing the key was created for: auto mode, `balanced` objective, English. Speko picks the provider and model and fails over between them. TTS asks for 16 kHz mono PCM, which is wrapped as WAV so the panel plays it like before. Every POST has its own `Idempotency-Key`. The provider, model, `Speko-Request-ID` and `Speko-Attempt-ID` of each call are logged, so a call can be traced to its line on the Speko invoice.
- **Sarvam is now the fallback.** If a Speko call fails, the same audio or text goes to Sarvam (and then ElevenLabs, for speech). An empty transcript from Speko means silence and is not sent again. `ANGIZO_SPEECH_PROVIDER=sarvam` switches Speko off; `SPEKO_TTS_VOICE` pins a voice.
- **8 offline tests** (`backend/tests/test_speko.py`): request format, routing, headers, WAV output, one idempotency key per call, and both fallbacks.

### Fixed
- **Pressing the mic with the backend stopped did nothing you could see.** The backend records the mic, so without it nothing can happen. Now the cat wakes up startled, the caption says "The backend is not running", an error sound plays and it is spoken, and VS Code offers **Start Backend**. The panel's mic button now takes the same path as `Ctrl+Alt+Space` (before, it sent to a closed socket and nothing happened).
- **Angizo: Start Backend** command: runs `main.py` in a terminal named "Angizo backend", using the backend's `.venv` if there is one. It asks for the backend folder the first time and saves it in the `angizo.backendPath` setting. The extension reconnects by itself once the backend is up.

### Checked live once (2026-11-28)
- TTS "What is my git status?": routed to ElevenLabs `eleven_v4_turbo`, 22 characters, 1.84 s of audio, 5.6 s round trip.
- STT of that same audio: routed to Soniox `stt-rt-v5`, heard "What is my Git status?", 5.7 s round trip.

## 2026-11-28: Sidebar panel, the cat, and push-to-talk (branch `v1-UI`)

### Added
- **Mic shortcut: `Ctrl+Alt+Space`** (`Cmd+Alt+Space` on Mac), command `angizo.toggleMic`. Press it and speak. A rising blip means it is listening, a falling blip means it stopped. Pressing it while Angizo is talking cuts the speech off. Sending a new command also cuts it off.
- **Recording stops by itself** (`backend/tools/vad.py`). It stops about 1.2 s after you stop talking (`ANGIZO_MIC_SILENCE_MS` changes this). The first 0.3 s measure the room's noise, so a fan doesn't count as speech. If nothing is said within 6 s it stops and says "I didn't hear anything." That case is never sent for transcription, so no Sarvam credits are spent on silence. A recording is 15 s at most.
- **The cat**: a grey tabby in headphones with a mic, sitting on a terminal, at the top of the panel. It keeps the same pose in every state; only the face, ears, paw, tail and small extras change:
  - idle: asleep, ears down, slow breathing, "z z"
  - listening: eyes open, ears twitch, sound waves pulse toward the headphones
  - thinking: eyes look up, tail swishes, a "…" bubble blinks
  - talking: happy eyes, mouth moving, music notes
  - waiting for your yes: looks at you, waves a paw, "?" bubble
  - failed: wide eyes, worried brows, a startled hop, "!"

  The terminal under it shows a hint of the state (for example `yes? Alt+Y / Alt+N`). The cat is hidden from screen readers, because every state is already spoken or played as a sound. The notes, waves and bubbles use the theme's text colour, so they show on light and dark themes. It stays still when the system asks for reduced motion.
- **Logo and icons**: the cat's head in a circle is the extension icon (`media/logo.png`, `logo.svg`) and is at the top of the README. A one-colour outline of it is the sidebar icon.
- **Angizo: Show Panel** command.
- `angizo-extension/.vscodeignore`: the packaged extension (`npx @vscode/vsce package`) leaves out the tests and TypeScript sources (37 files, 107 KB).
- 9 offline tests for the auto-stop (two run the real mic loop with a fake microphone and prove silence is never sent to Sarvam), and 2 end-to-end checks: the panel never opens as an editor tab, and the shortcut starts and stops the mic. The suites now have 186 backend tests and 14 end-to-end checks.

### Changed
- **The panel is in the right (secondary) sidebar instead of an editor tab.** It no longer opens beside your code every time something happens, and never takes focus. It is created once at startup, and focus goes straight back to the editor. Messages sent before it is ready wait in a queue and are not lost. It keeps playing audio while the sidebar is closed.
- **The "Voice Interface" box is gone.** Its Pause, Resume and Stop buttons did nothing (no code behind them), and its "Idle" label repeated the cat's caption. A small mic button under the cat replaces it; clicking it works like `Ctrl+Alt+Space`, including cutting off speech. Its icon stays the same and screen readers hear it as pressed or not pressed (it used to swap to emoji). The feed gets the space.
- **Angizo: Start Voice Input** now starts listening. It used to only open the panel.
- The confirmation box hides as soon as you answer with Alt+Y or Alt+N. It used to stay open after a keyboard answer.

### Fixed
- **Quiet microphones were never heard.** Measured on a real laptop mic (room noise 0.0035, speech bursts 0.006–0.018), most speech was below the auto-stop's fixed 0.01 floor, so every recording ended with "I didn't hear anything." Speech now only has to be twice as loud as the room's noise, with a floor of 0.004.
- **The mic can be chosen.** Set `ANGIZO_MIC_DEVICE` in `backend/.env` to part of a device name (for example `ZEB-DUKE` for a headset); the default is the Windows default mic. The backend logs which mic it records from and the speech threshold it used.
- **Angizo: Stop Voice Input** could start the mic instead of stopping it, because it sent a toggle. It now sends a stop.

## 2026-11-28: Renamed NeuroCode to Angizo everywhere

### Changed
- Every mention of NeuroCode in code and docs now says Angizo (65 files).
- The extension folder is now `angizo-extension/` (was `neurocode-extension/`). CI, scripts and docs use the new path.
- Command IDs and settings are now `angizo.*`, for example `angizo.confirm`, `angizo.runCommand`, `angizo.backendPort` and `angizo.simulateBlindMode`. Keybindings follow them. A setting saved under the old `neurocode.*` name must be set again under `angizo.*`.
- Environment variables are now `ANGIZO_HOST`, `ANGIZO_PORT` and `ANGIZO_REPO_PATH`. The old `NEUROCODE_*` names still work, so existing `.env` files need no change.
- Also renamed: log names (`angizo.*`), `AngizoWsClient`, the package names (`angizo`, `angizo-backend`), and absolute `nuro_code` links in the pitch doc (now repo-relative).

## 2026-11-28: Structured outputs, interrupt(), the recovery loop, measurements and the demo

### Added
- **Structured output for the planner** (`agent/plan_schema.py`). The LLM's JSON plan must match a Pydantic schema:
  - only the six real tools (`Literal`), each with only its own typed arguments, and 1–4 steps
  - safe branch names: no `+main` (a force push in a git refspec), no `main:production`, no `--force`
  - an invalid plan gets one retry that says what was wrong, including the bad value; then safe keyword rules
  - every plan records its source: `fast_path`, `llm`, `llm_retry` or `rules`
- **LangGraph `interrupt()` with a checkpointer.** `confirm` pauses the graph and the in-memory checkpointer keeps the state. Alt+Y, Alt+N or a spoken yes/no resumes it with `Command(resume=...)`. Each command runs in its own thread. This replaces the hand-written resume in `api/ws.py`, which skipped the graph's edges.
- **The agentic loop: verify → recover → confirm.**
  - `verify` classifies a failure: remote ahead, merge conflict, local changes in the way, sign-in, nothing to commit, or unknown.
  - A push rejected because the remote is ahead becomes "Should I pull them and push again?" (at most one retry).
  - Pull merges (never rebases or force-pushes). A merge conflict is aborted, so nothing is left half-merged, and the conflicting files are named.
  - Every failure is spoken in plain words instead of raw git output.
- `.env` access now uses the same pause: after the yes, the graph goes back to `reason` to answer the real question.
- **Measurements** (`backend/evals/measure.py` → `reports/measurements.md` and `.json`):
  - a 32-command planner eval over 3 runs
  - per-node timing of 5 real scenarios (including the recovery loop)
  - code-search hit rate, LLM tokens and rate limits, speech latency
- **"Angizo: Run a Command…"** in the Command Palette: type a request in an accessible input box. Scripts can call it too.
- **Demo:** `docs/DEMO.md` (the pipeline, a step-by-step live demo, how to test everything). `scripts/record_demo.py` records the demo video against the real backend. `ANGIZO_SPEECH_LOG` saves spoken clips for its soundtrack.
- Groq call stats (`diff_intelligence.calls`): model, status, latency, tokens, fallback.

### Fixed
- **A rejected push was classified as a merge conflict** whenever the repository path contained the word "conflict". Failure patterns are now specific phrases.
- **A retired Gemini model (404) was retried on every planner call.** It's now dropped for the session, like a rejected key. Planner LLM median latency fell from 2.46 s to 0.85 s.
- **"Get my teammates' latest work" was never planned as a pull,** and the guard would have removed a correct plan anyway. Fixed in both the prompt and the guard.
- "Yes" with nothing waiting no longer re-runs the last command; it says "Nothing is waiting for a yes or no."

### Measured (`reports/measurements.md`)
| Measure | Result |
|---|---|
| Planner accuracy, 32 commands × 3 runs | 97% (97%, 97%, 97%) |
| Unsafe actions planned | 0 of 68 plans |
| Agent scenarios correct | 10 of 10, including the rejected-push recovery |
| Plans valid on the first try | 54 of 54 LLM plans |
| Code search, right file in top 3 | 8 of 8 |

## 2026-11-28: Groq free-tier rate limits

### Fixed
- **A rate-limited Groq call returned nothing.** That produced a made-up answer ("this project uses FastAPI…") and the commit message "Update workspace changes". The free tier allows about 8,000 tokens a minute per model. Now a 429 switches at once to `GROQ_FALLBACK_MODEL` (`openai/gpt-oss-20b`), which has its own limit. Without a fallback model it waits as long as Groq says (8 s at most) and retries once.
- When no LLM answer is available, Angizo says so ("I couldn't get an answer just now. Please try again in a moment.") instead of a generic canned answer.
- The commit message without an LLM is still a conventional commit naming the files: `chore: update auth.py and notes.md`.
- The live planner report marks fast-path plans as "fast path (no LLM)" instead of "via LLM".

### Verified live
- New `SARVAM_API_KEY` works: speech, cache, three transcription round trips and the latency test pass. Keys 2 and 3 are still out of credits and are skipped.
- 26/26 live LLM tests pass: 10 of 16 planner commands take the fast path, 6 use the LLM, all correct.

## 2026-11-28: Speaking sooner

### Added
- **Instant acknowledgement.** Every typed command, voice command and Alt+Y now gets a short reply the moment it arrives ("Reading your changes.", "Preparing a commit.", "Working on it."), before any LLM call. The phrases are synthesised once at startup and served from the cache after that. Before this, the backend had no filler, despite the docs; only typed commands got the browser's "Processing your request...".
- **First sentence first.** Replies are spoken in two parts: the first sentence plays while the rest is still being synthesised (`audio_narration` with channel `agent_continuation`).
- **Speech prefetch.** The opening sentence of a review or commit prompt ("On main, 1 changed file: auth.py.") is synthesised while the LLM is still writing the rest.
- **Planner fast path.** Clear commands ("commit my changes", "review my diff", "push", "pull", "status") and questions about the code ("what does charge do") are planned without the LLM. Anything else, including questions about git actions, still goes to the LLM.
- Live latency test (`tests_live/test_live_latency.py`).

### Changed
- Speech moved out of the graph's narrate node into `api/ws.py` (`send_spoken`), so it can be streamed.
- The panel no longer says "Processing your request..." in the system voice; it plays the backend's acknowledgement instead.

### Fixed
- **The event loop was blocked by git and code search.** They now run in worker threads, so the server can send messages (such as the acknowledgement) while they work.
- **Sarvam "no credits" (402) stopped all speech.** The key now rotates and rests for an hour. When every key is out, the request is skipped at once and the panel's system voice reads the text.
- **A rejected ElevenLabs key was retried on every sentence.** It now pauses for 10 minutes. Its HTTP client is also tied to the event loop, like Groq's.
- The same sentence requested twice at once (prefetch and reply) is synthesised only once.

### Measured (live, sandbox repo)
| Command | Before | After |
|---|---|---|
| Acknowledgement | none (silence) | 0.0 s |
| "review my diff", first sentence | about 11 s (whole reply) | 5.7 s |
| "commit my changes", first sentence | about 9 s | 5.5 s |

## 2026-11-27: Late errors

### Added
- **Errors away from the cursor are announced.** An error on another line (reported late by the language server, or caused by an edit elsewhere) is announced after 1.5 s without edits. Several new errors become one summary: "3 syntax errors in app.ts, first on line 12." Each error is spoken once, and again only if it comes back after a fix. The line being typed on still waits until the cursor leaves it.

## 2026-11-27: Testing sandbox and live tests

### Added
- `scripts/make_sandbox.py` builds a testing sandbox: a playground repo whose `origin` is a local bare repo (push and pull are safe), plus scratch space. `ANGIZO_SANDBOX` points every test suite at it.
- `backend/tests_live`: real-API tests (opt-in, `ANGIZO_LIVE=1`). They cover a 16-command planner eval, the full agent in the sandbox, narration with prompt injection, speech, transcription round trips and an opt-in microphone test. They write a report with every answer and its latency.

### Fixed
- **Plan guard.** Commit, push and pull stay in a plan only if the user's words asked for them, and never for questions or negations. The LLM had added a commit to "pull the latest changes", and the keyword fallback committed for "don't commit".
- **Groq calls could fail with "Event loop is closed"** and silently fall back to keyword rules.
- Spoken reviews and answers are capped at two short sentences, with markdown stripped.
- gpt-oss runs with low reasoning effort (about half the tokens).

## 2026-11-27: Tested and fixed for v1

### Added
- 67 offline backend tests (LLM and voices faked, git in throwaway repos) and a VS Code end-to-end test against a fake backend. Plus CI for both on GitHub Actions.

### Fixed
- **Commits contain exactly the files and message read out at confirmation.** They used `git add -A`, and redrafted the message after the user said yes.
- **Terminal crashes were never caught in normal VS Code** (they relied on a proposed API). They now use stable terminal shell integration, and Node errors are no longer reported as Python.
- **Copilot summaries describe the inserted code** instead of counting lines, and they send real error counts.
- A new file is announced once, and credited to Copilot only when AI code lands in it.
- **Debug pop-ups that screen readers read aloud are removed.**
- Spoken yes/no match whole words: "look" no longer means "ok".
- `.env` files are never indexed for code search, so secrets never reach the LLM.
- Groq's retired `llama-3.3-70b-versatile` was replaced by `openai/gpt-oss-120b`; a rejected Gemini key is dropped for the session.
- "Diff then commit" is labelled a commit, not a status check.
- The Sarvam API key is no longer printed to the console.

## Known issues
- `SARVAM_API_KEY2` and `SARVAM_API_KEY3` are out of credits (the new `SARVAM_API_KEY` works).
- ElevenLabs key lacks the `text_to_speech` permission. Gemini's `gemini-2.0-flash` has been retired (404); planning uses Groq.
- Sarvam heard the synthetic "review my diff" as "Review my description" once: unusual words can be misheard.
- A pasted block looks the same as a Copilot insertion.
