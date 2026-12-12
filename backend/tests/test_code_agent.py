"""
Questions about the code: the search tools (tools/code_search.py), the tool-calling loop
(tools/code_agent.py) and what the editor shows (tools/editor_bridge.py). Offline: the LLM
is a script of tool calls (conftest.FakeLLM.chat), the project is a temporary git repo.
"""

import asyncio
import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from main import app
from tools import code_agent, code_search
from tools.editor_bridge import EditorBridge

WAKE = '''import re


def match_wake(transcript: str):
    """The command after "Hey Angizo", or None if the sentence is not for Angizo."""
    words = transcript.lower().split()
    if words[:2] == ["hey", "angizo"]:
        return " ".join(words[2:])
    return None
'''
VIEW = '''export const MAX_QUEUED = 100;

export class VoiceAgreement {
  refresh(): void {}
}

export function needsPanelAudio(message: unknown): boolean {
  return false;
}
'''


@pytest.fixture
def project(tmp_path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "wake.py").write_text(WAKE, encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "view.ts").write_text(VIEW, encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET_KEY=match_wake-should-never-be-read\n", encoding="utf-8")
    (tmp_path / "logo.bin").write_bytes(b"\x00\x01match_wake\x00")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


# ── The search tools ─────────────────────────────────────────────────────────

def test_search_finds_lines_and_never_reads_secrets(project):
    hits = code_search.search_code(str(project), "match_wake")
    assert [(h["file"], h["line"]) for h in hits] == [("backend/wake.py", 4)]
    assert hits[0]["text"] == "def match_wake(transcript: str):"


def test_search_works_in_a_folder_that_is_not_a_git_repo(project):
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    import shutil
    shutil.rmtree(project / ".git")
    hits = code_search.search_code(str(project), "MAX_QUEUED")
    assert [(h["file"], h["line"]) for h in hits] == [("src/view.ts", 1)]
    assert code_search.search_code(str(project), "SECRET_KEY") == []


def test_read_file_numbers_lines_and_stays_inside_the_project(project):
    got = code_search.read_file(str(project), "backend/wake.py", 4, 5)
    assert got["text"] == '4: def match_wake(transcript: str):\n5:     """The command after "Hey Angizo", or None if the sentence is not for Angizo."""'
    assert got["total_lines"] == 9
    assert "outside the project" in code_search.read_file(str(project), "../elsewhere.py")["error"]
    assert "secrets" in code_search.read_file(str(project), ".env")["error"]
    assert "binary" in code_search.read_file(str(project), "logo.bin")["error"]
    assert "does not exist" in code_search.read_file(str(project), "nope.py")["error"]


def test_read_file_reads_at_most_120_lines(project):
    (project / "long.py").write_text("\n".join(f"x{i} = {i}" for i in range(500)), encoding="utf-8")
    got = code_search.read_file(str(project), "long.py", 10)
    assert (got["start"], got["end"]) == (10, 129)


@pytest.mark.parametrize("name, where", [
    ("match_wake", ("backend/wake.py", 4)),
    ("VoiceAgreement", ("src/view.ts", 3)),
    ("needsPanelAudio", ("src/view.ts", 7)),
    ("MAX_QUEUED", ("src/view.ts", 1)),
    ("refresh", ("src/view.ts", 4)),
])
def test_find_symbol_by_its_definition(project, name, where):
    found = code_search.find_symbol_by_pattern(str(project), name)
    assert (found[0]["file"], found[0]["line"]) == where


def test_find_symbol_ignores_uses_and_odd_names(project):
    (project / "use.py").write_text("from backend.wake import match_wake\nprint(match_wake('x'))\n", encoding="utf-8")
    assert [f["file"] for f in code_search.find_symbol_by_pattern(str(project), "match_wake")] == ["backend/wake.py"]
    assert code_search.find_symbol_by_pattern(str(project), "not a name!") == []


# ── The loop ─────────────────────────────────────────────────────────────────

def test_it_searches_reads_and_then_answers(project, fake_llm):
    fake_llm.tool_script = [[("search_code", {"text": "match_wake"})],
                            [("read_file", {"path": "backend/wake.py", "start": 4, "end": 9})]]
    fake_llm.code_answer = "In wake.py, line 4, match_wake returns the words after Hey Angizo."
    result = asyncio.run(code_agent.answer("where is the wake phrase matched?", str(project), fake_llm.chat))
    assert [s.action for s in result.steps] == ["search_code", "read_file"]
    assert result.files_seen == ["backend/wake.py"]
    assert result.text == "In wake.py, line 4, match wake returns the words after Hey Angizo."  # spoken: no underscore
    last = fake_llm.chats[-1]["messages"]
    tool_results = [m for m in last if m["role"] == "tool"]
    assert "backend/wake.py:4: def match_wake" in tool_results[0]["content"]
    assert tool_results[1]["content"].startswith("backend/wake.py lines 4-9 of 9:")


def test_the_editor_alone_can_answer(project, fake_llm):
    editor = {"file": "backend/wake.py", "language": "python", "line": 6, "symbol": "match_wake",
              "around": "4: def match_wake(transcript: str):", "diagnostics": [
                  {"line": 6, "severity": "error", "message": "\"word\" is not defined"}]}
    result = asyncio.run(code_agent.answer("why is this red?", str(project), fake_llm.chat, editor=editor))
    assert result.steps == [] and result.files_seen == ["backend/wake.py"]
    first = fake_llm.chats[0]["messages"][1]["content"]
    assert "Cursor on line 6, inside match_wake." in first
    assert 'Error on line 6: "word" is not defined' in first and "<editor>" in first


def test_a_secrets_file_in_the_editor_is_named_not_shown(project, fake_llm):
    editor = {"file": ".env", "sensitive": True}
    asyncio.run(code_agent.answer("what is in this file?", str(project), fake_llm.chat, editor=editor))
    first = fake_llm.chats[0]["messages"][1]["content"]
    assert "a secrets file: its content is not shown" in first and "SECRET_KEY" not in first


def test_it_must_answer_after_the_last_round(project, fake_llm):
    fake_llm.tool_script = [[("search_code", {"text": f"word{i}"})] for i in range(10)]
    result = asyncio.run(code_agent.answer("q", str(project), fake_llm.chat, max_steps=3))
    assert len(result.steps) == 3
    final = fake_llm.chats[-1]
    assert final["tools"] is False and "Stop looking now" in final["messages"][-1]["content"]


def test_a_malformed_tool_call_is_asked_again(project, fake_llm):
    replies = [{"error": "output_parse_failed"}, {"content": "Found it in wake.py."}]

    async def chat(messages, tools=None, tool_choice="auto"):
        return replies.pop(0)

    assert asyncio.run(code_agent.answer("q", str(project), chat)).text == "Found it in wake.py."


def test_unknown_tools_and_too_many_calls_get_an_answer_each(project, fake_llm):
    fake_llm.tool_script = [[("format_disk", {}), ("search_code", {"text": "a"}), ("search_code", {"text": "b"}),
                             ("search_code", {"text": "c"})]]
    asyncio.run(code_agent.answer("q", str(project), fake_llm.chat))
    tools = [m for m in fake_llm.chats[-1]["messages"] if m["role"] == "tool"]
    assert len(tools) == 4  # every call is answered, or the model's next turn is rejected
    assert tools[0]["content"] == "There is no tool called format_disk."
    assert tools[3]["content"].startswith("Skipped")


def test_spoken_answers_lose_markdown_and_underscores():
    assert code_agent._spoken("In `wake.py`, **match_wake** checks it.") == "In wake.py, match wake checks it."


def test_find_symbol_prefers_the_language_server(project, fake_llm):
    async def lsp(name):
        return [{"file": "src/view.ts", "line": 3, "kind": "class", "text": "class VoiceAgreement",
                 "how": "language server"}]

    fake_llm.tool_script = [[("find_symbol", {"name": "VoiceAgreement"})]]
    result = asyncio.run(code_agent.answer("where is VoiceAgreement?", str(project), fake_llm.chat, find_symbol=lsp))
    assert "src/view.ts:3: class VoiceAgreement (language server)" in result.steps[0].result


# ── What the editor shows, and asking the window ─────────────────────────────

def test_the_bridge_keeps_the_editor_state_and_asks_the_window_for_symbols():
    sent = []

    async def run():
        bridge = EditorBridge(lambda m: _record(sent, m))
        bridge.update({"type": "editor_context", "file": "src/view.ts", "line": 3, "symbol": "", "can": ["symbols"]})
        assert bridge.context == {"file": "src/view.ts", "line": 3}
        task = asyncio.create_task(bridge.symbols("VoiceAgreement"))
        await asyncio.sleep(0.01)
        bridge.answered({"type": "editor_response", "id": sent[0]["id"], "result": [
            {"name": "VoiceAgreement", "kind": "class", "file": "src/view.ts", "line": 3},
            {"name": "VoiceAgreementTest", "kind": "class", "file": "test.ts", "line": 1}]})
        return await task

    found = asyncio.run(run())
    assert sent[0] == {"type": "editor_request", "id": 1, "op": "symbols", "query": "VoiceAgreement"}
    assert found == [{"file": "src/view.ts", "line": 3, "kind": "class", "text": "class VoiceAgreement",
                      "how": "language server"}]


def test_a_window_that_cannot_or_does_not_answer_means_dont_know():
    async def run():
        quiet = EditorBridge(lambda m: _record([], m))
        assert await quiet.symbols("x") is None  # it never said it can
        quiet.update({"can": ["symbols"]})
        return await quiet.symbols("x", timeout=0.05)

    assert asyncio.run(run()) is None


async def _record(box, message):
    box.append(message)


def test_a_question_over_the_socket_uses_what_the_editor_shows(git_repo, fake_llm, fake_voice):
    with TestClient(app) as client:
        with client.websocket_connect("/ws/session") as socket:
            socket.send_json({"type": "set_workspace", "workspace_path": str(git_repo)})
            socket.receive_json()
            socket.send_json({"type": "editor_context", "file": "app.py", "language": "python", "line": 2,
                              "symbol": "charge", "around": "1: def charge(amount):\n2:     return amount",
                              "can": []})
            socket.send_json({"type": "text_command", "text": "what does this function do"})
            while (msg := socket.receive_json()).get("type") != "action_result":
                pass
    assert msg["detail"] == fake_llm.code_answer
    first = fake_llm.chats[0]["messages"][1]["content"]
    assert "Open file: app.py (python)" in first and "inside charge" in first


# ── Searching well ───────────────────────────────────────────────────────────

def test_code_comes_before_docs_and_one_file_cannot_fill_the_list(project):
    (project / "CHANGELOG.md").write_text("\n".join(f"- match_wake changed again ({i})" for i in range(30)),
                                          encoding="utf-8")
    hits = code_search.search_code(str(project), "match_wake")
    assert hits[0]["file"] == "backend/wake.py"
    assert sum(1 for h in hits if h["file"] == "CHANGELOG.md") == code_search.PER_FILE


def test_several_guesses_at_once(project, fake_llm):
    fake_llm.tool_script = [[("search_code", {"any_of": ["MAX_QUEUED", "match_wake", "nothing_like_this"]})]]
    result = asyncio.run(code_agent.answer("q", str(project), fake_llm.chat))
    assert set(result.files_seen) == {"backend/wake.py", "src/view.ts"}


def test_look_alike_letters_and_a_bare_file_name_still_find_the_file(project):
    cyrillic_o = "о"
    got = code_search.read_file(str(project), f"backend/wake.py".replace("o", cyrillic_o), 4, 4)
    assert got["text"] == "4: def match_wake(transcript: str):"
    got = code_search.read_file(str(project), "view.ts", 1, 1)
    assert got["file"] == "src/view.ts" and "the only view.ts" in got["note"]


def test_other_argument_names_for_read_file_are_understood(project, fake_llm):
    fake_llm.tool_script = [[("read_file", {"file": "backend/wake.py", "line_start": 4, "line_end": 4})]]
    result = asyncio.run(code_agent.answer("q", str(project), fake_llm.chat))
    assert result.steps[0].result.endswith("4: def match_wake(transcript: str):")


def test_giving_up_after_one_search_gets_one_more_try(project):
    replies = [
        {"tool_calls": [{"id": "a", "function": {"name": "search_code", "arguments": '{"any_of": ["Angizo"]}'}}]},
        {"content": "I couldn't find that in the code."},
        {"tool_calls": [{"id": "b", "function": {"name": "search_code", "arguments": '{"any_of": ["MAX_QUEUED"]}'}}]},
        {"content": "In view.ts, line 1, MAX_QUEUED is 100."},
    ]
    sent = []

    async def chat(messages, tools=None, tool_choice="auto"):
        sent.append([dict(m) for m in messages])
        return replies.pop(0)

    result = asyncio.run(code_agent.answer("how many messages are queued?", str(project), chat))
    assert result.text == "In view.ts, line 1, MAX QUEUED is 100."
    assert "Don't give up yet" in sent[2][-1]["content"]


# ── Relevance, reading before answering, and rate-limit waits ────────────────

def test_the_file_named_after_the_search_comes_first(tmp_path):
    """Many files mention "push"; the one called git_tool.py that defines push comes first,
    not whichever is first in the alphabet."""
    (tmp_path / "a_notes.py").write_text("# push the user to answer\nPUSH_HINT = 'push'\n", encoding="utf-8")
    (tmp_path / "b_view.py").write_text("def render():\n    return 'push button'\n", encoding="utf-8")
    (tmp_path / "git_tool.py").write_text("class GitTool:\n    def push(self):\n        return 'git push'\n",
                                          encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    hits = code_search.search_any(str(tmp_path), ["git_push", "push", "git"])
    assert hits[0]["file"] == "git_tool.py"
    assert hits[0]["text"].startswith(("class GitTool", "def push"))  # definitions first within a file


def test_answering_from_search_lines_alone_is_asked_to_read_first(project):
    replies = [
        {"tool_calls": [{"id": "a", "function": {"name": "search_code", "arguments": '{"any_of": ["match_wake"]}'}}]},
        {"content": "It is in wake.py."},
        {"tool_calls": [{"id": "b", "function": {"name": "read_file",
                                                  "arguments": '{"path": "backend/wake.py", "start": 4}'}}]},
        {"content": "In wake.py, line 4, match_wake returns the words after Hey Angizo."},
    ]
    sent = []

    async def chat(messages, tools=None, tool_choice="auto"):
        sent.append([dict(m) for m in messages])
        return replies.pop(0)

    result = asyncio.run(code_agent.answer("where is the wake phrase matched?", str(project), chat))
    assert [s.action for s in result.steps] == ["search_code", "read_file"]
    assert "read the lines" in sent[2][-1]["content"]
    assert result.text.startswith("In wake.py, line 4")


def test_the_editor_showing_the_code_needs_no_extra_read(project):
    replies = [{"content": "It returns the words after the name."}]
    sent = []

    async def chat(messages, tools=None, tool_choice="auto"):
        sent.append(messages)
        return replies.pop(0)

    editor = {"file": "backend/wake.py", "line": 6, "around": "4: def match_wake(transcript: str):"}
    result = asyncio.run(code_agent.answer("what does this do?", str(project), chat, editor=editor))
    assert result.text == "It returns the words after the name." and len(sent) == 1


def test_after_a_search_it_reads_even_when_the_editor_shows_other_code(project):
    # Found live: the cursor was in charge(), the question was about get_payment_status(),
    # and it answered from the search lines and the code on screen. Wrong.
    replies = [
        {"tool_calls": [{"id": "a", "function": {"name": "search_code", "arguments": '{"any_of": ["match_wake"]}'}}]},
        {"content": "It is set on line 10."},
        {"tool_calls": [{"id": "b", "function": {"name": "read_file", "arguments": '{"path": "backend/wake.py"}'}}]},
        {"content": "In wake.py, line 4, match_wake checks it."},
    ]
    sent = []

    async def chat(messages, tools=None, tool_choice="auto"):
        sent.append([dict(m) for m in messages])
        return replies.pop(0)

    editor = {"file": "backend/other.py", "line": 10, "around": "10: status = 'succeeded'"}
    result = asyncio.run(code_agent.answer("where is the wake phrase checked?", str(project), chat, editor=editor))
    assert "read the lines" in sent[2][-1]["content"]
    assert [s.action for s in result.steps] == ["search_code", "read_file"]
    assert result.text.startswith("In wake.py, line 4")


def test_two_malformed_tool_calls_lose_a_round_not_the_question(project):
    # Found live: gpt-oss sent two broken tool calls in a row (Groq 400), and it stopped looking
    replies = [
        {"tool_calls": [{"id": "a", "function": {"name": "search_code", "arguments": '{"any_of": ["match_wake"]}'}}]},
        {"error": "output_parse_failed"},
        {"error": "output_parse_failed"},
        {"tool_calls": [{"id": "b", "function": {"name": "read_file", "arguments": '{"path": "backend/wake.py"}'}}]},
        {"content": "In wake.py, line 4."},
    ]

    async def chat(messages, tools=None, tool_choice="auto"):
        return replies.pop(0)

    result = asyncio.run(code_agent.answer("where is the wake phrase matched?", str(project), chat))
    assert [s.action for s in result.steps] == ["search_code", "read_file"]
    assert result.text == "In wake.py, line 4."


def test_waiting_out_a_rate_limit_does_not_use_up_the_time_budget(project, monkeypatch):
    waited = {"s": 0.0}
    monkeypatch.setattr(code_agent, "_waited", lambda: waited["s"])
    replies = [
        {"tool_calls": [{"id": "a", "function": {"name": "search_code", "arguments": '{"any_of": ["match_wake"]}'}}]},
        {"tool_calls": [{"id": "b", "function": {"name": "read_file", "arguments": '{"path": "backend/wake.py"}'}}]},
        {"content": "In wake.py, line 4."},
    ]
    clock = {"t": 1000.0}
    monkeypatch.setattr(code_agent.time, "monotonic", lambda: clock["t"])

    async def chat(messages, tools=None, tool_choice="auto"):
        clock["t"] += 40.0     # each call "takes" 40 s...
        waited["s"] += 39.5    # ...of which 39.5 s was waiting for Groq's per-minute limit
        return replies.pop(0)

    result = asyncio.run(code_agent.answer("q", str(project), chat, time_budget_s=15))
    assert [s.action for s in result.steps] == ["search_code", "read_file"]  # it kept looking
    assert result.text == "In wake.py, line 4."


def test_the_function_around_the_cursor_is_asked_for_only_when_a_question_comes():
    sent = []

    async def run():
        bridge = EditorBridge(lambda m: _record(sent, m))
        bridge.update({"type": "editor_context", "file": "src/view.ts", "line": 4, "around": "4: refresh(): void {}",
                       "can": ["symbols", "context"]})
        assert sent == []  # nothing asked while the user just types
        task = asyncio.create_task(bridge.current())
        await asyncio.sleep(0.01)
        bridge.answered({"type": "editor_response", "id": sent[0]["id"], "result": {
            "file": "src/view.ts", "line": 4, "symbol": "VoiceAgreement.refresh", "around": "4: refresh(): void {}"}})
        return await task

    context = asyncio.run(run())
    assert sent == [{"type": "editor_request", "id": 1, "op": "context"}]
    assert context["symbol"] == "VoiceAgreement.refresh"


def test_without_an_answer_the_last_editor_state_is_used():
    async def run():
        bridge = EditorBridge(lambda m: _record([], m))
        bridge.update({"file": "a.py", "line": 2, "can": ["symbols", "context"]})
        old = await bridge.current(timeout=0.05)
        bridge.update({"file": "b.py", "line": 9, "can": ["symbols"]})  # an older window: can't be asked
        return old, await bridge.current()

    old, older_window = asyncio.run(run())
    assert old == {"file": "a.py", "line": 2} and older_window == {"file": "b.py", "line": 9}


def test_list_files_works_without_git_and_skips_secrets(tmp_path):
    (tmp_path / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
    (tmp_path / "style.css").write_text("body { color: pink; }", encoding="utf-8")
    (tmp_path / "test.js").write_text("console.log(1);", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=123", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.js").write_text("x", encoding="utf-8")

    files = code_search.list_files(str(tmp_path))

    assert files == ["index.html", "style.css", "test.js"]
    assert code_search.list_files(str(tmp_path), "../outside") == []


def test_non_git_workspace_over_socket_sees_all_root_files(tmp_path, fake_llm, fake_voice):
    (tmp_path / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
    (tmp_path / "style.css").write_text("body { color: pink; }", encoding="utf-8")
    (tmp_path / "test.js").write_text("console.log('ready');", encoding="utf-8")
    fake_llm.tool_script = [[("list_files", {}), ("read_file", {"path": "style.css"}), ("read_file", {"path": "test.js"})]]
    fake_llm.code_answer = "The folder has index.html, style.css, and test.js."

    with TestClient(app) as client:
        with client.websocket_connect("/ws/session") as socket:
            socket.send_json({"type": "set_workspace", "workspace_path": str(tmp_path)})
            socket.receive_json()
            socket.send_json({"type": "editor_context", "file": "index.html", "language": "html", "line": 1, "can": []})
            socket.send_json({"type": "text_command", "text": "analyze all files in the root folder"})
            while (msg := socket.receive_json()).get("type") != "action_result":
                pass

    assert msg["detail"] == fake_llm.code_answer
    first = fake_llm.chats[0]["messages"][1]["content"]
    assert "index.html, style.css, test.js" in first
    tool_msgs = [m["content"] for m in fake_llm.chats[-1]["messages"] if m["role"] == "tool"]
    assert any("body { color: pink; }" in m for m in tool_msgs)
    assert any("console.log('ready');" in m for m in tool_msgs)

