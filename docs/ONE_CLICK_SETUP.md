# Shipping Angizo: the hosted plan

**Decision (2026-12-11): Angizo's future is a hosted service.** Users install the extension from the VS Code Marketplace, sign in, and talk to it. They don't install Python or run anything themselves. Bringing their own API key (BYOK) is a setting, not a requirement. With the user's consent, we learn from how it's used.

This document explains why the backend runs on the user's computer today, what has to move where, how the microphone works (the hardest part), and the work as tasks.

- Current features and how to use them: `docs/HOW_ANGIZO_WORKS.md`
- Rules for working in this repository: `CONTEXT.md`

---

## 1. Why the backend runs on the user's computer today

The backend is Python (FastAPI + LangGraph). Besides the agent, it does things that only work on the user's own computer:

| Part | File | Why it can't simply move to a server |
|---|---|---|
| Recording the microphone | `backend/api/ws.py` (`record_backend_audio`), `backend/tools/vad.py` | A server can't hear the user's mic |
| Playing the voice and beeps | `backend/tools/voice_out.py` | A server can't play on the user's speaker |
| Stepping aside when another app uses the mic | `backend/tools/mic_users.py` (Windows) | Reads the user's audio devices |
| Git: status, diff, commit, push, pull | `backend/tools/git_tool.py` | Runs on the user's repository, with their git credentials |
| Reading code to answer questions | `backend/tools/code_search.py` | The code is on the user's disk |
| Memory | `backend/tools/memory.py` (`~/.angizo/memory.db`) | Kept on the user's machine today |

Only the AI calls are in the cloud today: Groq for thinking, and Speko / Sarvam / ElevenLabs for listening and speaking.

So hosting means **splitting** the backend: the "brain" goes to our server, and the "hands, ears and mouth" move into the extension.

---

## 2. The hosted design

```
User's computer                                              Our server (hosted)
┌──────────────────────────────────────────┐               ┌───────────────────────────────────────┐
│ VS Code extension (TypeScript)            │  WebSocket    │ Angizo service (today's Python backend │
│ - mic recording (see section 3)           │  over TLS     │   minus the local parts)               │
│ - voice playback (panel or audio helper)  │ ◀───────────▶ │ - LangGraph agent, code agent          │
│ - git, reading files, editor state        │  + sign-in    │ - calls Groq / speech APIs             │
│ - runs what the server asks for, and      │    token      │ - accounts, memory per user            │
│   answers (like editor_bridge does today) │               │ - usage events, feedback (opt-in)      │
└──────────────────────────────────────────┘               └───────────────────────────────────────┘
```

**The server asks the extension to act.** This pattern already exists:
- Today the backend sends `editor_request` (`op: "symbols"` or `"context"`) and the extension answers with `editor_response` (`backend/tools/editor_bridge.py`, `angizo-extension/src/editor-context.ts`).
- The hosted version extends it to `git_status`, `git_diff`, `git_commit`, `git_push`, `git_pull`, `search_code`, `read_file`, `play_audio` and so on.
- The agent's code hardly changes: its tools call the extension instead of local Python functions.

**What changes for users:**
- Install from the Marketplace, then sign in. It works.
- BYOK is a setting: their Groq or speech keys are stored in VS Code's SecretStorage and sent to our server per request, or used directly from the extension. Without BYOK, we pay for the AI and need usage limits per account.

**What we take on:**
- **Accounts and sign-in:** for example GitHub sign-in through VS Code's `authentication` API. Every user's memory and data are kept separate.
- **Privacy:** code snippets, diffs and voice transcripts pass through our server. Our users are blind developers, and their voice and code are sensitive. We need:
  - a privacy policy;
  - nothing stored by default except what the feature needs (memory) and what the user opted into (usage events);
  - respect for VS Code's telemetry setting (`vscode.env.isTelemetryEnabled`);
  - a way to delete everything (today's "Forget" command, server-side).
- **Running a server:** hosting costs, uptime, monitoring, a staging server, and no keys in logs (see `tests/test_no_keys_in_logs.py`).
- **Latency:** audio and answers take one extra hop. Measure the time from the end of speech to the first audio, today and hosted.

**Learning from usage (opt-in):**
- Events such as: question type, time to answer, tools used, whether the user said "that's wrong", and commands Angizo didn't understand.
- Never raw code or audio unless the user explicitly shares it.
- Use it deliberately:
  - turn wrong answers into new cases in `backend/evals/code_questions.json`;
  - turn misheard words into keyword hints for transcription;
  - turn unhandled requests into new features.

---

## 3. The microphone

### How it works today, and the problems we solved

1. **The panel can't use the microphone.** The first design recorded in the panel (a webview). VS Code's webviews run in a sandboxed iframe, and `navigator.mediaDevices.getUserMedia()` was blocked with a permissions-policy error (`TECH_DES.md`, section 3). **Solution:** record in the Python backend instead, straight from the OS microphone with `sounddevice` (16 kHz, 16-bit mono). This is why the backend must run on the user's computer today.
2. **Quiet microphones were never heard.** On a real laptop mic, speech was below the fixed level used to detect talking (0.01), so every recording ended with "I didn't hear anything." **Solution:** speech now only has to be twice as loud as the room's noise, with a floor of 0.004, and `ANGIZO_MIC_DEVICE` picks a specific mic (`backend/tools/vad.py`).
3. **Transcription was slow.** It waited for the whole recording before sending it. **Solution:** stream audio to Speko while the user talks, so the text arrives about 0.5–2 s after they stop (`LiveTranscriber`, `backend/tools/speko.py`).
4. **Hands-free reacted to other apps' conversations.** "Hey Angizo" said on a call or to another voice assistant was taken as a command. **Solution:** on Windows, Angizo checks which other apps are taking sound from the mic (the same list the volume mixer shows, via `pycaw`) and steps aside while they do (`backend/tools/mic_users.py`). The registry record of mic use was tried first; it didn't change on Windows build 26300, so it isn't used.
5. **The mic key did nothing while another app held the mic** (Brave, in a live test), and speech was dropped silently. **Solution:** a key press always records, whatever other apps do, and anything set aside is explained aloud: "I didn't act on that, because Brave is using the microphone…" (PR #11, `backend/api/handsfree.py`).
6. **Two VS Code windows both answered "Hey Angizo".** **Solution:** only one window listens at a time.

### Options for the hosted design

The extension has to record the mic itself and stream it, either to our server or straight to the speech API. Check option 0 first: it's cheap and decides a lot.

| # | Option | How | Good | Risks / work |
|---|---|---|---|---|
| 0 | **Re-test the webview** | A minimal extension whose panel calls `getUserMedia({audio: true})`, on the current VS Code, on Windows, macOS and Linux | If it works now, no helper is needed at all | It was blocked when we tried. Blind users need the panel to stay open (or hidden but alive) while listening. |
| 1 | **Small audio helper program** (recommended) | A tiny native binary (for example Rust with `cpal`, or Go) shipped inside the extension per OS. The extension starts it; it streams 16 kHz PCM on stdout and plays audio from stdin. | Same approach as today's working Python recorder, but a few MB instead of a Python install. Also solves playback. | One build per OS/CPU in CI. Code signing. macOS asks for mic permission for the helper. |
| 2 | **Local web page** | The extension serves a page on `http://localhost:<port>` and opens it in the user's browser. Browsers allow the mic on localhost (it counts as a secure context), and the page streams audio to the extension over a WebSocket. | No native code. Browsers handle permissions and devices well. | A browser tab must stay open: awkward, and hard for screen-reader users. Safari only treats the exact name `localhost` as secure. |
| 3 | **Node audio module** | An npm package with a native recorder, loaded by the extension | Everything inside the extension | Native modules must match VS Code's Electron version and break on updates. Many npm recorders need SoX installed. Fragile. |
| 4 | **Keep a slim local backend** | Today's Python backend cut down to mic, speaker and mic-users, packaged as one executable; the brain is hosted | Reuses working, tested code (all six fixes above) | It's still a local Python program: bigger download, antivirus warnings, two things to update |
| 5 | **VS Code's speech API** | The proposed `speech` API (`registerSpeechProvider`) that VS Code Speech uses for Copilot Chat | Built into VS Code | It's a *proposed* API: extensions using proposed APIs can't be published on the Marketplace. Watch it, don't build on it. |

**Recommendation:** run option 0 (half a day). If the webview works, use it. If not, build option 1, and keep option 4 as the fallback if the helper takes too long. Whichever is chosen must keep the six fixes above, and the tests in `test_vad.py`, `test_handsfree.py` and `test_mic_users.py` describe the behaviour to keep.

---

## 4. The work, as tasks

Each task is one pull request on its own branch (`feat/...`), with a `CHANGELOG.md` entry. Roughly in order; tasks 1–3 can run in parallel.

1. **Mic check (option 0).** Minimal extension + panel + `getUserMedia`, on Windows, macOS and Linux. Write the result into section 3 of this file. *Done when:* we know whether the webview can record.
2. **Audio in the extension (option 1, 0 or 4).** Record, detect the end of speech, play audio, all from the extension. Port the six behaviours above. *Done when:* `Ctrl+Alt+Space` records and plays back with no Python running.
3. **Local tools in the extension.** Git (status, diff, commit, push, pull; never force), code search and file reading (never `.env`), editor state. Exposed over the WebSocket as requests the server can make, like `editor_request` today. *Done when:* each tool has a test in the e2e suite (real VS Code, fake server).
4. **The service.**
   - Today's backend with local calls replaced by extension requests.
   - Sign-in with a token checked on connect.
   - Memory per user in a real database (Postgres) instead of `~/.angizo/memory.db`.
   - Deployed to a staging server.
   - *Done when:* the backend tests pass with a fake extension, and the staging server answers "what changed?" for a real VS Code.
5. **Sign-in and BYOK in the extension.** VS Code `authentication` API; keys in `context.secrets`; a setting to choose between "use my keys" and "use Angizo's". *Done when:* a fresh VS Code signs in, and keys never appear in settings.json, logs or the server's database.
6. **Privacy and usage events.** Privacy policy; opt-in that respects `vscode.env.isTelemetryEnabled`; a small event set (section 2); a "that was wrong" feedback command; "Forget" deletes server-side data too. *Done when:* with telemetry off, nothing is sent (tested).
7. **Marketplace release.** Publisher account, icon, README for users, licence, version 1.0.0. *Done when:* a stranger installs it from the Marketplace and hears the greeting within two minutes.

---

## 5. Short-term option (if a demo is needed before the hosted version)

Ship today's backend as one executable per OS (PyInstaller, built in CI). The extension downloads it on first use (asking first, checking its SHA-256), starts it as a hidden process with the keys from SecretStorage as environment variables (`backend/config.py` reads the environment before `.env`), and waits for `GET /health`.

There's no rewrite and no server, but it's a large download, it may trigger antivirus warnings, and it gives no accounts or usage data. Only do this if the hosted version is months away and users are needed now.
