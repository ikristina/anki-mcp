"""The eval harness without `claude`: stream-json parsing, case checks, the FakeAnki-backed server."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EVALS = Path(__file__).resolve().parent.parent / "evals"
sys.path.insert(0, str(EVALS))

import cases  # noqa: E402
import run as runner  # noqa: E402


def _stream(*calls, text="Done.", init_servers=("anki",)):
    """Canned stream-json: an init event, then one tool_use + tool_result per (name, input, result) and a final text."""
    yield json.dumps({"type": "system", "subtype": "init", "plugins": [], "skills": ["flashcards", "language-cards", "new-deck", "check-cards", "diagrams", "pictures"],
                      "mcp_servers": [{"name": s, "status": "connected"} for s in init_servers]})
    for i, (name, inp, result) in enumerate(calls):
        yield json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}})
        yield json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}",
                                                                   "content": [{"type": "text", "text": json.dumps(result)}]}]}})
    yield "not json: stray stderr line"
    yield json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    yield json.dumps({"type": "result", "total_cost_usd": 0.01, "num_turns": 3, "result": text})


def _note(word, gender, wt="N"):
    return {"deck": "Languages::Spanish", "note_type": "Spanish", "tags": ["Spanish::Added"],
            "fields": {"Word": word, "Meaning": "x", "WordType": wt, "Gender": gender},
            "audio": {"field": "Audio", "voice": "es-MX"}}


def _add(notes, dry):
    status = "valid" if dry else "added"
    return ("mcp__anki__add_notes", {"notes": notes, "dry_run": dry},
            {"results": [{"index": i, "status": status} for i in range(len(notes))]})


def _checks(case_id, run):
    case = next(c for c in cases.CASES if c["id"] == case_id)
    return runner.score(case, run)


def test_parse_and_check_a_good_batch():
    notes = [_note("la ventana", "f"), _note("la madrugada", "f"), _note("el mapa", "m"), _note("bailar", "", "V"),
             _note("sin embargo", "", "Expr")]
    run = runner.parse(_stream(("mcp__anki__get_deck_profile", {}, {}), _add(notes, True), _add(notes, False)))
    assert [(c.server, c.name) for c in run.calls][0] == ("anki", "get_deck_profile")
    assert run.result["num_turns"] == 3 and run.text == "Done."
    assert runner.isolation_problems(run) == []
    assert all(_checks("es-batch", run).values()), _checks("es-batch", run)


def test_checks_catch_split_adds_and_wrong_gender():
    a, b = [_note("la ventana", "f"), _note("la madrugada", "f")], [_note("la mapa", "f"), _note("bailar", "", "V"),
                                                                  _note("sin embargo", "", "Expr")]
    run = runner.parse(_stream(_add(a + b, True), _add(a, False), _add(b, False)))
    result = _checks("es-batch", run)
    assert not result["exactly 1 real add_notes"] and not result["gender codes"] and not result["articles on nouns"]
    assert result["dry run before real add"]


def test_omitted_note_type_and_tags_count_as_the_profile_ones():
    notes = [{k: v for k, v in _note(w, g).items() if k not in ("note_type", "tags")} for w, g in
             [("la ventana", "f"), ("la madrugada", "f"), ("el mapa", "m"), ("la luz", "f"), ("el sol", "m")]]
    real = ("mcp__anki__add_notes", {"notes": notes},
            {"results": [{"index": i, "status": "added", "note_type": "Spanish (from deck profile)",
                          "tags": "['Spanish::Added'] (from deck profile)"} for i in range(5)]})
    run = runner.parse(_stream(_add(notes, True), real))
    assert [n["note_type"] for n in cases.added(run)] == ["Spanish"] * 5
    assert _checks("es-batch", run)["deck + note type"] and _checks("es-batch", run)["tag Spanish::Added"]


def test_isolation_guard_flags_extra_servers():
    run = runner.parse(_stream(init_servers=("anki", "anki-real")))
    assert "MCP servers" in runner.isolation_problems(run)[0]


def test_fake_server_serves_fake_collection():
    async def go():
        params = StdioServerParameters(command=sys.executable, args=[str(EVALS / "fake_server.py")])
        async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
            await s.initialize()
            decks = [json.loads(c.text)["deck"] for c in (await s.call_tool("list_decks", {})).content]
            profile = json.loads((await s.call_tool("get_deck_profile", {"deck": "Languages::Latin"})).content[0].text)
            gap = await s.call_tool("search_notes", {"query": "is:due"})
            return decks, profile, gap

    decks, profile, gap = asyncio.run(go())
    assert "Languages::_Pimsleur" in decks  # only the fake has this deck
    assert profile["profile"]["audio"]["voice"] == "espeak:la"
    assert gap.is_error and "eval fake:" in gap.content[0].text
