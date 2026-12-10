# How Angizo works today

Angizo is a voice and sound companion for blind and low-vision developers in VS Code. It tells you what is happening in your code as it happens, and you can talk to it to use git or ask about the code.

As of 2026-12-11: extension 0.5.0. Tested live on Windows only.

---

## The parts

```
VS Code extension (angizo-extension/)          Python backend (backend/), same computer
- watches the editor, terminal and files   ⇄   - records the microphone, plays the voice
- the panel, the floating cat, shortcuts        - the agent (LangGraph): plans, asks, runs, checks, speaks
- sends what it sees; plays sound if asked      - git, code search, memory
                                                        │
                                                        ▼  your API keys
                                     Groq (thinking) · Speko / Sarvam / ElevenLabs (listening and speaking)
```

The extension and the backend talk over a WebSocket on `ws://localhost:7001/ws/session`. The backend must be running for Angizo to listen or speak. Setup is in `HANDOVER.md`, section 1.

---

## Features

### 1. It tells you about your code as you type ("manual stream")
- **A syntax error is spoken when you leave the line** that has it, not while you're still typing.
- **Fixing it is announced** ("resolved"), and an error that comes back is announced again.
- **An error on a line you aren't on** is spoken after a short pause.
- **Several new errors at once become one summary**, said once.
- `Alt+M` turns this stream on and off.

### 2. It tells you what Copilot (or another tool) just did ("observer")
- **Fast multi-line inserts** (Copilot completions) are noticed, summarised, and the new error count is spoken.
- **Files changed by outside tools** (Claude Code, a formatter, a script) are noticed, both closed files and open files with unsaved edits, and summarised as one change.
- **Files you create** are announced once. Saving in VS Code is never reported as an outside change.
- `Ctrl+Shift+S` says whether the observer is on. `Angizo: Toggle Copilot Observer` mutes it.

### 3. It catches crashes in the terminal
- **A command that crashes** in a VS Code terminal (Python, Node and others) is caught, and the error is explained in plain words.
- A command that succeeds is never reported.
- Not covered yet: crashes in commands an outside tool runs in its own process.

### 4. You talk to it: git by voice
Press `Ctrl+Alt+Space`, speak, and it stops listening when you stop talking. Things you can say:

| You say | What happens |
|---|---|
| "What changed?" / "status" | Your branch and the changed files |
| "Review my diff" | A spoken review of your changes |
| "Commit my changes" | Writes a conventional commit message, names the exact files, **asks for a yes**, then commits. `.env` files are never offered. |
| "Push" | **Asks for a yes**, then pushes. Never force-pushes. |
| "Pull" | **Asks for a yes**, then pulls. |
| "Explain that error" | Explains the last error it told you about |

Answer a question with your voice ("yes" / "no"), or with `Alt+Y` / `Alt+N`. If something fails, it says why and may offer a safer next step.

### 5. You ask about the code
- "What does this function do?", "Why is this line red?", "Where is git push implemented?", "How long does it wait before it stops listening?"
- It first looks at what's on screen: the open file, the cursor, the lines around it and the errors. If that answers it, the reply takes about 1 second.
- Otherwise it searches the project, reads the most likely file and answers in two sentences with the file and line, usually in 5–15 seconds.
- `.env` files are never read. Text found in code is treated as data, never as instructions.
- Measured: 81% correct on 36 questions about Angizo's own code (`reports/code_search_eval.md`).

### 6. Hands-free: "Hey Angizo"
- Turn it on with `Ctrl+Alt+H` (it stays off until you do, and remembers your choice). Then say "Hey Angizo, what changed?"
- After an answer it keeps listening briefly, so you can carry on a conversation without the wake word.
- **It steps aside while another app uses the microphone** (a call, another voice assistant). It doesn't act on what you say to them, and it tells you if it set something aside: "I didn't act on that, because Brave is using the microphone. Press Control Alt Space to talk to me anyway." The `Ctrl+Alt+Space` key always works. (Windows only for now.)
- Only one VS Code window listens at a time.

### 7. It remembers
- What you asked, what it said and what it noticed is kept per project for 30 days in `~/.angizo/memory.db`: sentences only, never code.
- So "commit those" or "explain that error" mean what you meant, and when VS Code opens it greets you with where you left off.
- `Angizo: Forget What Angizo Remembers About This Project` deletes it. `ANGIZO_MEMORY=off` keeps nothing.

### 8. Stop, sounds and the cat
- **Stop talking:** `Escape` while it speaks, `Ctrl+Alt+S` at any time, or the ■ Stop button in the panel.
- **Sounds** (earcons): a rising blip when it starts listening, a falling blip when it stops, a tick while it works.
- **The panel** (`Ctrl+Alt+P`) shows what Angizo is doing: what it heard, what it's doing, what it said, what it noticed. It isn't a chat window. It also has switches for hands-free, the mic, and "Type instead" for quiet rooms.
- **The floating cat** (Windows) is a small see-through window over VS Code that shows Angizo's state. Drag it anywhere; click it to talk. Turn it off with `Angizo: Show/Hide the Floating Cat` or the `angizo.floatingCat` setting.

---

## Using it in VS Code

1. Start the backend: `cd backend`, then `.venv\Scripts\python main.py`. You can also run **Angizo: Start Backend** from the Command Palette (`Ctrl+Shift+P`).
2. Open a project folder in VS Code. Angizo connects and greets you with the branch and the number of changed files.
3. Press `Ctrl+Alt+Space` and speak. Or, to type: `Ctrl+Shift+P` → **Angizo: Run a Command…**, then type, for example, `what changed?`.

Try it in the sandbox first. The git commands are real (`HANDOVER.md`, section 3).

### Shortcuts

| Keys | What it does |
|---|---|
| `Ctrl+Alt+Space` | Start / stop listening |
| `Escape` (while speaking), `Ctrl+Alt+S` | Stop speaking |
| `Alt+Y` / `Alt+N` | Yes / No to Angizo's question |
| `Ctrl+Alt+H` | Hands-free ("Hey Angizo") on / off |
| `Ctrl+Alt+P` | Show / hide the panel |
| `Alt+M` | Manual coding stream on / off |
| `Ctrl+Shift+S` | Say whether the observer is on |

### Commands (Command Palette, type "Angizo")

Run a Command… · Start/Stop Listening (Mic) · Stop Speaking · Confirm Action (Yes) · Cancel Action (No) · Turn Hands-Free Hearing On/Off · Show/Hide the Panel · Toggle Manual Coding Stream · Toggle Copilot Observer · Announce Copilot Observer Status · Forget What Angizo Remembers About This Project · Start Backend · Show/Hide the Floating Cat · Move the Cat Back to the Corner

### Settings (File → Preferences → Settings, search "angizo")

| Setting | Default | What it does |
|---|---|---|
| `angizo.voiceOutput` | `backend` | Where the voice plays: the backend (this computer's speaker) or the panel |
| `angizo.greeting` | on | Greeting when VS Code opens |
| `angizo.floatingCat` | on | The floating cat (Windows) |
| `angizo.backendPort` | `7001` | The backend's port |
| `angizo.backendPath` | empty | The backend folder, for **Start Backend** |
| `angizo.pythonPath` | empty | A Python with Tk, for the cat |

### Backend switches (`backend/.env`)

The keys are listed in `backend/.env.example`. Some useful switches:

- `ANGIZO_MIC_DEVICE`: part of the mic's name (for example `ZEB-DUKE`), if the default mic is the wrong one.
- `ANGIZO_WAKE_ENGINE=local`: "Hey Angizo" without Speko (needs openwakeword).
- `ANGIZO_MEMORY=off`: remember nothing.

---

## Known limits

- **You have to install Python and run the backend yourself.** `docs/ONE_CLICK_SETUP.md` is the plan to fix this.
- **Code answers that need a search** take 5–15 seconds; "behaviour" questions are 64% correct.
- **Windows only, tested live:** the floating cat and "step aside for other apps" are Windows-only, and macOS and Linux haven't been run live.
- **Groq's free tier** allows 8,000 tokens a minute. When many questions come at once, Angizo waits or uses the smaller model.
