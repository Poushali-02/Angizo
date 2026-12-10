# Making Angizo easy to install (one-click setup)

**Goal:** someone installs the Angizo extension in VS Code, pastes their API keys once, and Angizo talks to them. No Python, no terminal, no `pip install`, no `.env` file.

**Today:** they clone the repo, install Python, create a virtual environment, `pip install -r requirements.txt`, write `backend/.env` by hand, run `python main.py` in a terminal, and keep that terminal open. Almost nobody outside the team will do that.

---

## 1. Why does Angizo have a backend on the user's computer?

Most VS Code extensions are one of two kinds:

| Kind | Example | Where the work happens | Accounts? |
|---|---|---|---|
| Everything in the extension, user brings an API key | Cline, Continue | Inside VS Code (TypeScript). The extension calls the AI provider directly with the user's key. | No |
| Extension plus the company's cloud service | GitHub Copilot | Small extension in VS Code. The AI runs on the company's servers. | Yes (a GitHub account) |

Neither kind asks the user to run a server themselves. Angizo does, because its "brain" was written in Python (FastAPI + LangGraph) and that Python code also does things that **only work on the user's own computer**:

| Part | File | Why it can't run in the cloud |
|---|---|---|
| Recording the microphone | `backend/api/ws.py`, `backend/tools/vad.py` (sounddevice) | A server can't hear the user's mic. |
| Playing Angizo's voice and beeps | `backend/tools/voice_out.py` | A server can't play on the user's speaker. |
| Stepping aside when another app uses the mic | `backend/tools/mic_users.py` (Windows) | Reads the user's own audio devices. |
| Git: status, diff, commit, push, pull | `backend/tools/git_tool.py` | Runs on the user's repository, with their git credentials. |
| Reading code to answer questions | `backend/tools/code_search.py` | The code is on the user's disk. |
| Memory of past conversations | `backend/tools/memory.py` (`~/.angizo/memory.db`) | Private, per user, kept on their machine. |
| Wake word ("Hey Angizo", local engine) | `backend/tools/wake.py` | Listens to the mic all the time. |

The parts that are **already in the cloud** are only the AI calls: Groq (thinking), Speko / Sarvam / ElevenLabs (speech to text and text to speech). The backend just calls their APIs with the user's keys.

So "move the backend to a server" doesn't work by itself: the mic, the speaker and git would still have to run on the user's computer. A hosted service only makes sense if those parts are first moved into the extension (option B below).

---

## 2. The options

### Option A (recommended now): ship the backend as a ready-made program that the extension starts by itself

The same Python backend, built into **one executable file per OS** (for example with PyInstaller), so the user never installs Python.

1. The user installs the extension.
2. First run: the extension asks "Download Angizo's voice engine (about N MB)?" and downloads the right file for their OS from GitHub Releases. It checks the file's SHA-256 against the value published with the release.
3. The extension asks for the API keys once (Groq, Sarvam, optionally ElevenLabs and Speko) and keeps them in VS Code's **SecretStorage** (the OS keychain), not in a file.
4. The extension starts the backend as a hidden child process, passing the keys as **environment variables**. `backend/config.py` already reads the environment before `.env`, so no backend change is needed for keys.
5. The extension waits for `GET /health` (`backend/api/rest.py`) and then connects as it does today. It stops the backend when VS Code closes.

- **Good:** no rewrite. Everything that works today keeps working. Users bring their own keys, so there are no accounts and no AI bill for us.
- **Costs and risks:**
  - The file is large, because numpy, langgraph and sounddevice are bundled. Measure it; don't guess.
  - Each OS needs its own build: CI jobs on Windows, macOS and Linux.
  - Windows Defender and macOS Gatekeeper may warn about unsigned executables. Code signing costs money.
  - macOS needs microphone permission for the executable. Test this on a real Mac.
  - The floating cat (`angizo-extension/overlay/cat_overlay.py`) also needs Python with Tk. Either build it into the same executable (for example `angizo-engine cat ...`) or turn the cat off when no Python is found. It already turns off quietly in that case.

### Option B (later, if Angizo becomes a product): extension does the local work, a hosted service does the AI

- Move mic, speaker, git, code reading and memory into the extension (TypeScript).
- Move the agent (LangGraph planner, code agent) to a server that we host.
- This is the Copilot model. It needs user accounts and login, a bill for everyone's AI usage, privacy rules (code snippets and transcripts leave the user's machine), and uptime. That's a big rewrite and a business decision, not a setup fix.

### Option C: everything in the extension, no server at all (the Cline model)

Rewrite the whole backend in TypeScript inside the extension. This is the cleanest for users, but it's the largest rewrite (LangGraph agent, voice routing, hands-free, memory), and recording from the mic is harder from a VS Code extension.

**Recommendation:** do A now. It solves "nobody can install it" without touching how Angizo works. Revisit B only if there's a reason to host it (paying users, a team plan).

---

## 3. Option A as tasks

Each task is one pull request on its own `feat/...` branch (see "How we work" in `HANDOVER.md`).

1. **Keys in VS Code, not in `.env`.**
   - Command `Angizo: Set API Keys` asks for each key (password input) and stores it with `context.secrets`.
   - When the extension starts the backend, it passes the keys as environment variables.
   - Done when: a fresh machine with no `backend/.env` works after setting the keys in VS Code, and keys never appear in settings.json or logs.
2. **The extension starts and stops the backend itself.**
   - Today `angizo.startBackend` opens a terminal and types `python main.py` (`angizo-extension/src/extension.ts`, `startBackend`).
   - Replace it with a hidden child process (`child_process.spawn`), wait for `/health`, and restart it once if it crashes.
   - Write its output to an "Angizo backend" Output channel.
   - Done when: opening VS Code is enough. Angizo greets you with no terminal open, and closing VS Code leaves no Python process behind.
3. **Build the backend into one file per OS.**
   - Add a PyInstaller spec for `backend/main.py`. Include the data files: sounds, cached phrases and whatever `tools/` loads at runtime. Find them by running the built file, not by guessing.
   - Add a GitHub Actions workflow that builds it on `windows-latest`, `macos-latest` and `ubuntu-latest` when a tag like `engine-v0.1.0` is pushed. Upload the files and their SHA-256 to the GitHub Release.
   - Done when: the built file starts on a machine with no Python, and `GET /health` answers.
4. **Download on first run.**
   - The extension finds the release asset for its OS and CPU and asks before downloading (show the size).
   - It saves the file in `context.globalStorageUri`, checks the SHA-256, and only then runs it.
   - Done when: the downloaded file runs, a corrupted download is refused, and a second start doesn't download again.
5. **Development mode keeps working.**
   - If `angizo.backendPath` is set, the extension runs that folder's Python (as today) instead of the downloaded file, so the team can still change backend code and see it at once.
6. **Test on clean machines.**
   - A Windows VM, a Mac and a Linux box with no Python. Install the VSIX, set keys, ask "what changed?".
   - Write the time from install to the first spoken answer into `CHANGELOG.md`.

**Not in scope:** accounts, a hosted server, the VS Code Marketplace listing (publishing needs a publisher account and the icon, README and licence checked).

---

## 4. Before you start

- Read `CONTEXT.md` (project summary for your coding agent) and `HANDOVER.md` (setup, tests, how we work).
- `DEPLOY.md` is older than this plan: its diagram still says "Groq LLaMA 3.3" (the model is now `openai/gpt-oss-120b`). Trust the code and `CHANGELOG.md` where they disagree.
- Run the backend tests (`cd backend; .venv\Scripts\python -m pytest -q`) and the extension's end-to-end test (`cd angizo-extension; npm run test:e2e`) before and after each change. Both run in CI on every pull request.
