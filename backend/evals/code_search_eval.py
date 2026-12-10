"""
backend/evals/code_search_eval.py

Do Angizo's answers about code get better with the code agent (tools/code_agent.py) than with
the old word-overlap retrieval (tools/rag_engine.py)? Both answer the same questions
(evals/code_questions.json) about a clean copy of the repository, with the same LLM.

    python evals/code_search_eval.py [--repo PATH] [--only where,behaviour,editor] [--limit N]

For each question and approach it records:
  found    the file the answer is in reached the model (retrieved, or searched / read)
  correct  the spoken answer contains what the answer key asks for
  seconds  time to the answer, and how many LLM calls it took
The report goes to reports/code_search_eval.md (and .json with every answer and step).

It calls the real LLM (Groq), so it needs GROQ_API_KEY and costs a few cents. The repo it
searches should not contain this file or the questions (by default: a clean clone of the
commit in code_questions.json, made in a temporary folder).
"""

import argparse
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
sys.path.insert(0, str(BACKEND))

from tools import code_agent  # noqa: E402
from tools.diff_intelligence import diff_intelligence  # noqa: E402
from tools.gemini_llm import gemini_llm  # noqa: E402
from tools.rag_engine import RAGEngine  # noqa: E402

QUESTIONS = HERE / "code_questions.json"
REPORT = BACKEND.parent / "reports" / "code_search_eval"
COMMIT = "de049c7"
PAUSE_S = float(os.getenv("EVAL_PAUSE_S", "20"))


def clean_repo(commit: str) -> str:
    """A clone of the repository at `commit`, in a temporary folder: nothing from this branch in it."""
    target = Path(tempfile.mkdtemp(prefix="angizo-eval-repo-"))
    subprocess.run(["git", "clone", "-q", "--no-checkout", str(BACKEND.parent), str(target)], check=True)
    subprocess.run(["git", "checkout", "-q", commit], cwd=target, check=True)
    return str(target)


def editor_state(repo: str, spec: dict) -> dict:
    """The editor message the extension would send: the code around the cursor, numbered."""
    path = Path(repo) / spec["file"]
    lines = path.read_text(encoding="utf-8").splitlines()
    line = spec["line"]
    lo, hi = max(1, line - 12), min(len(lines), line + 12)  # as the extension sends it
    state = {
        "file": spec["file"],
        "language": {".py": "python", ".ts": "typescript", ".js": "javascript"}.get(path.suffix, ""),
        "line": line,
        "symbol": spec.get("symbol", ""),
        "around": "\n".join(f"{n}: {lines[n - 1]}" for n in range(lo, hi + 1)),
        "diagnostics": spec.get("diagnostics", []),
    }
    if spec.get("select"):
        a, b = spec["select"]
        state["selection"] = "\n".join(lines[a - 1:b])
    return state


def _norm(text: str) -> str:
    return text.lower().replace("_", " ")


def is_correct(answer: str, mention: list[list[str]]) -> bool:
    """Every group is matched by one of its strings (an underscore and a space count as the same)."""
    text = _norm(answer)
    return all(any(_norm(m) in text for m in group) for group in mention)


class CountingChat:
    """The Groq chat the agent uses, counting calls (the eval reports how many each answer needed)."""

    def __init__(self):
        self.calls = 0

    async def __call__(self, messages, tools=None, tool_choice="auto"):
        self.calls += 1
        return await diff_intelligence.chat(messages, tools=tools, tool_choice=tool_choice)


async def baseline(question: str, repo: str, rag: RAGEngine) -> dict:
    """The old way: retrieve the top 3 chunks by shared words, then answer from them."""
    t0 = time.monotonic()
    context = await rag.retrieve_context(question, workspace_path=repo)
    files = re.findall(r"^--- File: (.+?) ---$", context, re.M)
    text = await gemini_llm.generate_reasoning(question, rag_context=context, git_info="")
    return {"answer": text, "files": [f.replace("\\", "/") for f in files], "seconds": time.monotonic() - t0,
            "llm_calls": 1, "steps": []}


async def agent(question: str, repo: str, editor: dict | None) -> dict:
    llm = CountingChat()
    result = await code_agent.answer(question, repo, llm, editor=editor)
    return {"answer": result.text, "files": result.files_seen, "seconds": result.seconds, "llm_calls": llm.calls,
            "steps": [{"action": s.action, "args": s.args, "result": s.result[:300]} for s in result.steps]}


async def wait_for_network(host: str = "api.groq.com", limit_s: float = 180.0) -> None:
    """Before each question: wait until Groq can be reached, so a dropped connection isn't scored as
    wrong answers. Stops the run if it doesn't come back."""
    waited = 0.0
    while True:
        try:
            socket.getaddrinfo(host, 443)
            socket.create_connection((host, 443), timeout=5).close()
            return
        except OSError:
            if waited >= limit_s:
                raise SystemExit(f"{host} unreachable for {limit_s:.0f}s: stopping (results so far are not valid)")
            if waited == 0:
                print(f"(network down; waiting for {host})", flush=True)
            await asyncio.sleep(10)
            waited += 10


async def run(repo: str, only: set[str] | None, limit: int | None) -> dict:
    data = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    questions = [q for q in data["questions"] if not only or q["kind"] in only][: limit or None]
    rag = RAGEngine()
    rows, silent = [], 0
    for q in questions:
        await wait_for_network()
        editor = editor_state(repo, q["editor"]) if q.get("editor") else None
        row = {"id": q["id"], "kind": q["kind"], "question": q["q"]}
        for name, coro in (("baseline", baseline(q["q"], repo, rag)), ("agent", agent(q["q"], repo, editor))):
            before = len(diff_intelligence.calls)
            got = await coro
            # Did the free tier push any call to the smaller model? (reported, so results can be judged)
            made = list(diff_intelligence.calls)[before:]
            got["fallback_calls"] = sum(1 for c in made if c.get("fallback"))
            # Groq's free tier allows 200,000 tokens a day per model: report what each answer used
            got["tokens"] = sum(c.get("prompt_tokens", 0) + c.get("completion_tokens", 0) for c in made)
            got["found"] = any(f in got["files"] for f in q["files"])
            got["correct"] = is_correct(got["answer"], q["mention"])
            row[name] = got
        rows.append(row)
        # No tokens back means Groq answered nothing (its daily token limit, or the network): stop
        # rather than score silence as wrong answers
        silent = silent + 1 if not (row["baseline"]["tokens"] and row["agent"]["tokens"]) else 0
        if silent >= 2:
            raise SystemExit(f"Groq returned nothing for 2 questions in a row (stopped at {q['id']}); "
                             "results are not valid. Check the daily token limit and the network.")
        await asyncio.sleep(PAUSE_S)  # stay under Groq's free-tier tokens per minute, so every answer gets the main model
        print(f"{q['id']:<10} baseline found={row['baseline']['found']!s:<5} correct={row['baseline']['correct']!s:<5} "
              f"| agent found={row['agent']['found']!s:<5} correct={row['agent']['correct']!s:<5} "
              f"({row['agent']['llm_calls']} calls, {row['agent']['seconds']:.1f}s)", flush=True)
    return {"repo_commit": COMMIT, "rows": rows}


def summary(rows: list[dict]) -> list[dict]:
    out = []
    kinds = ["all"] + sorted({r["kind"] for r in rows})
    for kind in kinds:
        subset = [r for r in rows if kind == "all" or r["kind"] == kind]
        line = {"kind": kind, "n": len(subset)}
        for name in ("baseline", "agent"):
            n = len(subset) or 1
            secs = sorted(r[name]["seconds"] for r in subset)
            line[name] = {
                "found": sum(r[name]["found"] for r in subset) / n,
                "correct": sum(r[name]["correct"] for r in subset) / n,
                "median_s": secs[len(secs) // 2] if secs else 0.0,
                "mean_calls": sum(r[name]["llm_calls"] for r in subset) / n,
                "fallback_answers": sum(1 for r in subset if r[name].get("fallback_calls")),
                "mean_tokens": sum(r[name].get("tokens", 0) for r in subset) / n,
            }
        out.append(line)
    return out


def write_report(result: dict) -> None:
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.with_suffix(".json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    rows, table = result["rows"], summary(result["rows"])
    md = [
        "# Code questions: word-overlap retrieval vs the code agent",
        "",
        f"Angizo's own code at `{result['repo_commit']}`, {len(rows)} questions from `backend/evals/code_questions.json`.",
        "Same LLM for both. *Found*: the file with the answer reached the model. *Correct*: the spoken",
        "answer contains what the answer key asks for. Made by `backend/evals/code_search_eval.py`.",
        "",
        "| Questions | n | Found: baseline → agent | Correct: baseline → agent | Median time | LLM calls (mean) | Tokens per answer (mean) | Answers that hit the smaller model |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for t in table:
        b, a = t["baseline"], t["agent"]
        md.append(f"| {t['kind']} | {t['n']} | {b['found']:.0%} → **{a['found']:.0%}** | "
                  f"{b['correct']:.0%} → **{a['correct']:.0%}** | {b['median_s']:.1f} s → {a['median_s']:.1f} s | "
                  f"{b['mean_calls']:.1f} → {a['mean_calls']:.1f} | {b['mean_tokens']:,.0f} → {a['mean_tokens']:,.0f} | "
                  f"{b['fallback_answers']} / {a['fallback_answers']} |")
    md += ["", "## Every answer", "", "| Question | Baseline | Agent |", "|---|---|---|"]
    for r in rows:
        def cell(x):
            mark = "✔" if x["correct"] else "✘"
            return f"{mark} {x['answer'][:160].replace('|', '/')}".replace("\n", " ")
        md.append(f"| {r['id']}: {r['question']} | {cell(r['baseline'])} | {cell(r['agent'])} |")
    REPORT.with_suffix(".md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md[6:6 + 2 + len(table)]))
    print(f"\nReport: {REPORT.with_suffix('.md')}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", help="the repository to ask about (default: a clean clone of the eval commit)")
    parser.add_argument("--only", help="comma-separated kinds: where, behaviour, editor")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    repo = args.repo or clean_repo(COMMIT)
    # Every answer from the same model: wait out Groq's per-minute limit instead of falling back
    diff_intelligence.patient = True
    only = set(args.only.split(",")) if args.only else None
    write_report(asyncio.run(run(repo, only, args.limit)))


if __name__ == "__main__":
    main()
