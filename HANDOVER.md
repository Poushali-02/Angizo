# Handover: running, demoing and working on Angizo

For teammates picking the project up. The README has every detail; this is the short path.

Using a coding agent (Antigravity, Claude Code)? Give it `CONTEXT.md` first. What Angizo does and how to use it: `docs/HOW_ANGIZO_WORKS.md`. Where it's going (the hosted version, the microphone, the tasks): `docs/ONE_CLICK_SETUP.md`. The map of all docs is at the top of `README.md`.

## 1. Set up (about 10 minutes)

You need Python 3.9+, Node 18+, VS Code 1.93+ and (recommended) [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Poushali-02/Angizo.git
cd Angizo/backend
uv venv .venv
.venv\Scripts\activate          # Windows;  source .venv/bin/activate on macOS/Linux
uv pip install -r requirements.txt
copy .env.example .env          # Windows;  cp .env.example .env elsewhere
```

Fill in `backend/.env` with **your own** keys: `GROQ_API_KEY` and `SARVAM_API_KEY` are required, the rest is explained in `.env.example`. Never commit `.env` (it is in `.gitignore`).

Then, in a second terminal:

```bash
cd Angizo/angizo-extension
npm install
npm run compile
```

## 2. Run it

1. Start the backend: `cd backend`, activate the venv, `python main.py` (it listens on port 7001).
2. Open `angizo-extension` in VS Code and press **F5**. A second VS Code window (the Extension Development Host) opens with Angizo in it.
3. In that window, open a project folder. For demos, use a sandbox (step 3), not a real repo.

## 3. Demo safely: the sandbox

```bash
python scripts/make_sandbox.py ~/Projects/angizo-sandbox
```

It makes `playground/` (a small git project with crashing scripts and a fake `.env`) whose `origin` is a local bare repo, so commit, push and pull never touch GitHub. Open `playground` in the Extension Development Host, edit a file, and try:

| Do | Shows |
|---|---|
| `Ctrl+Alt+Space`, say "what's my git status" | speech to text, the agent plans and runs a tool, spoken answer |
| "review my diff" | diff review in plain words |
| "commit it" | reads out files and message, waits for a spoken yes or `Alt+Y`; never commits or pushes without it |
| run a crashing script in the terminal | the error explained aloud |
| let Copilot or Claude Code edit a file | it says what the other tool changed |
| `Escape` or `Ctrl+Alt+S` while it talks | stops the whole answer |
| `Ctrl+Alt+P` | the panel: what Angizo is doing and what it noticed |
| `Ctrl+Alt+H`, then "Hey Angizo, …" | hands-free and conversation mode (needs a Speko key, see below) |

## 4. What works where

- **Hands-free ("Hey Angizo")** needs `SPEKO_API_KEY`, or `ANGIZO_WAKE_ENGINE=local` with `openwakeword` installed. Without either, use push to talk (`Ctrl+Alt+Space`); everything else works.
- **Windows only:** the floating cat, and hands-free stepping aside while another app uses the microphone. On macOS and Linux the rest works; it has been run live only on Windows.
- **Groq free tier:** 8,000 tokens a minute and 200,000 tokens a day for `gpt-oss-120b`. When the main model is rate-limited, Angizo answers with `gpt-oss-20b`. Plenty for demos; the evaluations use a lot, so don't run them on a demo day.

## 5. Tests

| What | Command | Cost |
|---|---|---|
| Backend, offline (LLM, voices and git faked) | `cd backend && python -m pytest` | free |
| Extension, end-to-end (real VS Code, fake backend) | `cd angizo-extension && npm run test:e2e` | free |
| Live tests (real keys, in the sandbox) | `ANGIZO_LIVE=1 ANGIZO_SANDBOX=<sandbox> python -m pytest tests_live -s` | uses API credits |
| Measurements (planner accuracy, latency) | `ANGIZO_SANDBOX=<sandbox> python evals/measure.py` | uses API credits |

CI runs the first two on every pull request.

## 6. How we work

- `main` is protected: every change goes through a pull request from a `feat/…` or `fix/…` branch, and both CI checks must pass before merging.
- Record each change in `CHANGELOG.md` (newest first), with what was tested and what wasn't.
- Bump `angizo-extension/package.json`'s version for every extension change.

## 7. Open work

- **Code questions**: answered by the code agent (README, "Questions about the code"): 81% correct on the 36-question evaluation, against 33% for the old retrieval. Weakest on "behaviour" questions (64%), and answers that need a search take about 15 s. Next: make it faster (fewer rounds when the first read answers it) and better on behaviour questions; rerun `backend/evals/code_search_eval.py` by group after each change.
- **Transcription quality**: give Speko keyword hints (git words, the project's names) or pick a better speech model.
- **Gemini**: not used. All LLM work is on Groq (`openai/gpt-oss-120b`); a `GEMINI_API_KEY` in `.env` is ignored.
- **macOS/Linux**: not run live yet.
