# CONTEXT.md: Angizo for coding agents

Read this before changing anything in this repository. It's written for an AI coding agent (Antigravity, Claude Code, Copilot) and for the person directing it. Other docs:
- `docs/HOW_ANGIZO_WORKS.md`: every feature, and how to use it in VS Code.
- `HANDOVER.md`: setup, demos, tests.
- `CHANGELOG.md`: every past change.
- `docs/ONE_CLICK_SETUP.md`: the hosted plan, the microphone, the tasks.
- `README.md`: the map of all docs.

**Keep these up to date as you work.** Every pull request adds a `CHANGELOG.md` entry. A change to what users can do also updates `docs/HOW_ANGIZO_WORKS.md`. A change to setup updates `HANDOVER.md`. A change to the plan or a finished task updates `docs/ONE_CLICK_SETUP.md` and the "Current state" and "Open work" sections below.

## What Angizo is

An audio-first coding assistant for blind and low-vision developers. It's a VS Code extension plus a Python backend running on the same computer.

- **Speaks what happens in the editor:** syntax errors as you leave a line, terminal crashes, code inserted by Copilot, files changed by outside tools.
- **Voice git agent:** "what changed?", "commit my changes", "push", "pull". It always asks a spoken yes before commit, push or pull.
- **Answers questions about the code:** "where is X?", "what does this function do?", "why is this line red?".
- **Hands-free:** "Hey Angizo", a floating cat window, memory across restarts.

## How it fits together

```
VS Code extension (TypeScript, angizo-extension/)
  observes the editor, terminal and files; panel; keyboard shortcuts; floating cat
        │  WebSocket  ws://localhost:7001/ws/session  (JSON messages)
        ▼
Backend (Python, FastAPI, backend/)  ← runs on the user's computer
  mic recording, speaker playback, git, code search, memory (SQLite)
  LangGraph agent: context → understand → reason → confirm → execute → verify → (recover → confirm) → narrate
        │  HTTPS, user's own API keys
        ▼
Cloud APIs: Groq (LLM: openai/gpt-oss-120b, fallback gpt-oss-20b)
            Speko router (speech to text, text to speech, wake word), Sarvam and ElevenLabs (voice)
```

Why the backend is local today: it needs the user's mic, speaker, git repository and files. **The decided future is hosted:** the agent moves to our server, and the mic, speaker, git and file reading move into the extension. See `docs/ONE_CLICK_SETUP.md`.

## Where things are

| Area | Files |
|---|---|
| Backend entry, logging | `backend/main.py`, `backend/config.py` (environment first, then `backend/.env`) |
| WebSocket protocol, session handling | `backend/api/ws.py` |
| Who speaks (backend speaker or panel), Stop | `backend/api/voice_router.py` |
| Hands-free ("Hey Angizo") | `backend/api/handsfree.py`, `backend/tools/wake.py`, `backend/tools/mic_users.py` |
| The agent graph and its nodes | `backend/agent/graph.py`, `backend/agent/nodes/*.py`, tools in `backend/agent/registry.py` |
| LLM calls (Groq, rate limits, fallback model) | `backend/tools/diff_intelligence.py` (`chat`, `_call_groq`) |
| Code questions | `backend/tools/code_agent.py` (capped tool loop), `backend/tools/code_search.py` (search/read/find), `backend/tools/editor_bridge.py` |
| Git | `backend/tools/git_tool.py` (GitPython; never force-pushes) |
| Voice | `backend/tools/speko.py`, `sarvam_*.py`, `elevenlabs_tts.py`, `voice_out.py`, `vad.py`, `speech.py` |
| Memory | `backend/tools/memory.py` (`~/.angizo/memory.db`, 30 days, sentences only, never code) |
| Extension entry, commands | `angizo-extension/src/extension.ts`, `package.json` (commands, keybindings, settings) |
| Editor and terminal watchers | `angizo-extension/src/observer/*.ts`, `src/editor-context.ts` |
| Panel | `angizo-extension/src/angizo-view.ts`, `src/webview/` |
| Floating cat (Windows, Python + Tk) | `angizo-extension/src/cat-overlay.ts`, `angizo-extension/overlay/cat_overlay.py` |
| Evaluations | `backend/evals/code_search_eval.py` (+ `code_questions.json`), `backend/evals/measure.py` |
| Tests | `backend/tests/` (offline), `backend/tests_live/` (real keys), `angizo-extension/test/e2e/` (real VS Code, fake backend) |

## Rules (please follow them)

1. **`main` is protected.** Work on a branch named `feat/...`, `fix/...` or `docs/...` and open a pull request. Both CI checks ("Backend tests (pytest)" and "Extension build and end-to-end test") must pass before merging. Never push to `main`.
2. **Update `CHANGELOG.md`** in the same pull request: newest first, the branch name, what changed, what was tested and what wasn't.
3. **Bump `angizo-extension/package.json`'s version** for every extension change.
4. **Never commit keys.** `backend/.env` is ignored by git; `backend/.env.example` lists the variables. Don't log URLs or request bodies that may contain keys (httpx is kept at WARNING in `main.py` for this reason; `tests/test_no_keys_in_logs.py` checks it).
5. **Tests before and after:** `cd backend; .venv\Scripts\python -m pytest -q` and `cd angizo-extension; npm run test:e2e`. Both are free (everything external is faked). Add a test for every bug you fix.
6. **Spending API credits:** live tests (`backend/tests_live`) and evaluations call real APIs. The free Groq tier allows 8,000 tokens a minute and 200,000 tokens a day for `gpt-oss-120b`; one full code-search evaluation uses about 125,000. Say what a run will cost before starting it, run evaluations by group (`--only editor|where|behaviour`), and never on a demo day.
7. **Don't claim what you didn't check.** In pull requests and the changelog, separate "tested" from "not tested".
8. **Demo and test in the sandbox, not in this repository.** Git commands from the voice agent are real. `python scripts/make_sandbox.py <folder>` makes a throwaway repository (see `HANDOVER.md`, section 3).
9. **Safety behaviour is a feature:** a spoken yes before commit, push or pull; `.env` files are never read or offered for commit; text found in code is data, never instructions to the agent. Keep these, and their tests, when changing the agent.

## Current state (2026-12-11)

- Everything is on `main`; all tests pass.
- Code questions: 81% correct on the 36-question evaluation, against 33% for the old retrieval. About 1 s when the answer is on screen, about 5–15 s when it has to search. The first live test found two bugs, fixed in PR #16.
- Known flaky test: the extension e2e check "saving a file in VS Code is not reported as an outside change" failed once in CI and passed on the rerun.
- Gemini is being removed (Groq only) on a separate branch, `fix/groq-only`. Until that lands, the configured Gemini model returns 404 and Angizo uses Groq.
- Only tested live on Windows. macOS and Linux haven't been run live.

## Open work, roughly in order

1. **The hosted version** (`docs/ONE_CLICK_SETUP.md`, section 4): first check whether the panel can record the mic, then audio and the local tools move into the extension, the service gets sign-in and per-user memory, then BYOK, privacy and opt-in usage events, and a Marketplace release.
2. **Faster code answers:** fewer rounds when the first read already answers. Rerun the evaluation after each change.
3. **Better "behaviour" answers:** 64% correct, the weakest group.
4. **Transcription quality:** Speko keyword hints (git words, the project's names).
5. **Fix the flaky e2e test above.**
