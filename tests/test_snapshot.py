# SPDX-License-Identifier: Apache-2.0
"""Pins, @ and the snapshot: what pinned files and files sent with a message hold for it - with their coordinates -
attached to that turn only."""

import io

import pandas as pd
import pytest

from harness.agents import snapshot
from harness.rag.embed import HashEmbedder
from harness.rag.index import SearchIndex
from harness.rag.ingest import sync
from harness.tools import files
from harness.tools.workspace import Workspace

from .test_main import Setup, call

REPORT = (b"# Introduction\n\nThis report covers the orchard's year: the weather, the trees, the people who worked "
          b"there and the money it took, season by season, from the first frost to the last delivery.\n\n"
          b"# Harvest\n\nThe kiwi harvest was 41 tonnes, up from 35 the year before, thanks to a warm spring, fewer "
          b"late frosts and the new netting on the north rows that kept the birds away.\n\n"
          b"# Costs\n\nLabour cost 12,000 euros, fuel 3,100 and the netting 2,400; the cold store's repairs were "
          b"put off to next year, when the roof will need work as well.\n")


@pytest.fixture
def ws(tmp_path):
    return Workspace(tmp_path / "ws")


def test_a_documents_view_has_its_outline_and_the_passage_that_matches(ws, tmp_path):
    index = SearchIndex(tmp_path / "i.db", HashEmbedder())
    ws.put("report.md", REPORT)
    sync(ws, index)
    view = snapshot.build(ws, index, ["report.md"], [], "how big was the kiwi harvest?")
    assert "report.md" in view and "(pinned)" in view
    assert "Outline: Introduction · Harvest · Costs" in view
    assert '"Harvest": The kiwi harvest was 41 tonnes' in view


def test_a_tables_view_has_its_columns_and_matching_rows_marked_as_a_sample(ws):
    ws.put("sales.csv", b"region,product,amount\nNorth,umbrella,10\nSouth,kiwi,20\nNorth,kiwi,30\n")
    view = snapshot.build(ws, None, [], ["sales.csv"], "kiwi sales by region")
    assert "3 rows; columns: region, product, amount" in view and "(with this message)" in view
    assert "Rows matching this message (2 shown of 2)" in view and "not its numbers" in view


def test_a_programs_view_lists_its_functions_with_their_lines(ws, tmp_path):
    index = SearchIndex(tmp_path / "i.db", HashEmbedder())
    ws.put("game.py", b"import random\n\n\ndef roll():\n    return random.randint(1, 6)\n\n\nclass Board:\n    pass\n")
    sync(ws, index)
    view = snapshot.build(ws, index, ["game.py"], [], "explain roll")
    assert "defines roll (line 4), Board (line 8)" in view


def test_the_snapshot_rides_on_the_turns_message_only(tmp_path):
    s = Setup(tmp_path, ["The harvest was 41 tonnes.", "Labour cost 12,000 euros."])
    s.ws.put("report.md", REPORT)
    sync(s.ws, s.index)
    s.main.set_pin(s.chat["id"], "report.md", True)
    s.say("how big was the kiwi harvest?")
    sent = [m for m in s.model.requests[0]["messages"] if m["role"] == "user"][-1]["content"]
    assert "[Pinned files and files with this message" in sent and "41 tonnes" in sent
    stored = [m for m in s.store.messages(s.chat["id"]) if m["kind"] == "user"][0]
    assert "Pinned files" not in stored["content"]  # never stored
    s.say("and labour?")
    first, latest = [m["content"] for m in s.model.requests[1]["messages"] if m["role"] == "user"]
    assert "Pinned files" not in first and "Pinned files" in latest  # gone after its turn; the new turn has its own


def test_the_agent_pins_with_its_tool_and_the_page_hears_of_it(tmp_path):
    s = Setup(tmp_path, [call("pin", path="Report.md"), "Pinned."])
    s.ws.put("report.md", REPORT)
    s.say("use the report for my next questions")
    assert s.store.chat(s.chat["id"])["pins"] == ["report.md"]
    assert s.main.bus.of(s.chat["id"], "pins")[-1]["pins"] == ["report.md"]


def test_unpinning_with_a_string_false_is_refused_not_taken_as_true(tmp_path):
    s = Setup(tmp_path, [call("pin", path="report.md", on="false"), "OK."])
    s.ws.put("report.md", REPORT)
    s.say("unpin it")
    tool = [m for m in s.store.messages(s.chat["id"]) if m["role"] == "tool"][0]
    assert "true or false" in tool["content"] and s.store.chat(s.chat["id"])["pins"] == []


def test_files_read_page_opens_a_document_at_that_page(ws, monkeypatch):
    from harness.rag import extract
    monkeypatch.setattr(extract, "extract", lambda name, data: extract.Extracted(
        "pdf", "t", [extract.Block("first page text", page=1), extract.Block("second page text", page=2)], pages=2))
    ws.put("doc.pdf", b"%PDF-fake")
    out = files.read(ws, "doc.pdf", page=2)
    assert out.result["text"].startswith("[page 2]") and "first page" not in out.result["text"]


def test_a_document_not_read_in_yet_says_so_and_what_works_meanwhile(ws, tmp_path):
    index = SearchIndex(tmp_path / "i.db", HashEmbedder())
    ws.put("spec.md", REPORT)  # no pass has run: nothing of it is in the index
    view = snapshot.build(ws, index, [], ["spec.md"], "what does the harvest section say?")
    assert "Still being read in" in view and "read(path, page=N) works now" in view
    sync(ws, index)
    assert "Still being read in" not in snapshot.build(ws, index, [], ["spec.md"], "harvest")


def test_many_files_at_once_stay_within_the_budget(ws, tmp_path):
    index = SearchIndex(tmp_path / "i.db", HashEmbedder())
    for i in range(40):
        ws.put(f"r{i}.md", REPORT * 3)
    sync(ws, index)
    view = snapshot.build(ws, index, [], [f"r{i}.md" for i in range(40)], "kiwi harvest costs")
    assert len(view) < snapshot.BUDGET + 40 * 80 and all(f"r{i}.md" in view for i in range(40))


def test_a_chat_pins_at_most_five_files(tmp_path):
    from harness.agents.main import MAX_PINS
    from harness.tools.core import ToolError
    s = Setup(tmp_path, [])
    for i in range(MAX_PINS + 1):
        s.ws.put(f"f{i}.md", b"text")
    for i in range(MAX_PINS):
        s.main.set_pin(s.chat["id"], f"f{i}.md", True)
    with pytest.raises(ToolError, match="Unpin one first"):
        s.main.set_pin(s.chat["id"], f"f{MAX_PINS}.md", True)
    s.main.set_pin(s.chat["id"], "f0.md", False)
    assert len(s.main.set_pin(s.chat["id"], f"f{MAX_PINS}.md", True)) == MAX_PINS


def test_a_big_table_says_all_its_rows_and_an_excel_file_its_other_sheets(ws, monkeypatch):
    monkeypatch.setattr(snapshot, "TABLE_READ", 100)
    ws.put("big.csv", ("id,name\n" + "\n".join(f"{i},name{i % 5}" for i in range(250))).encode())
    view = snapshot.build(ws, None, ["big.csv"], [], "show name3")
    assert "250 rows" in view and "in its first 100 rows" in view
    book(ws)
    view = snapshot.build(ws, None, ["book.xlsx"], [], "what is in it?")
    assert "first sheet, 'Summary'" in view and "'Sales 2025'" in view


def book(ws):
    out = io.BytesIO()
    with pd.ExcelWriter(out) as w:
        pd.DataFrame({"note": ["see the next sheet"]}).to_excel(w, sheet_name="Summary", index=False)
        pd.DataFrame({"region": ["North"], "revenue": [120]}).to_excel(w, sheet_name="Sales 2025", index=False)
    ws.put("book.xlsx", out.getvalue(), by="user")


def test_an_excel_files_other_sheets_are_told_and_found(ws, tmp_path):
    book(ws)
    assert "'Sales 2025'" in files.read(ws, "book.xlsx").result["note"]
    index = SearchIndex(tmp_path / "i.db", HashEmbedder())
    sync(ws, index)
    assert index.search("revenue region", ("table",), 1)[0][0].ref == "book.xlsx"


def test_a_pinned_file_stays_pinned_when_it_moves(tmp_path):
    s = Setup(tmp_path, [call("move", path="report.md", to="2026/report.md"), "Moved.", "Still in view."])
    s.ws.put("report.md", REPORT)
    s.main.set_pin(s.chat["id"], "report.md", True)
    s.say("put it in 2026")
    assert s.store.chat(s.chat["id"])["pins"] == ["2026/report.md"]
    assert s.main.bus.of(s.chat["id"], "pins")[-1]["pins"] == ["2026/report.md"]  # the page's chip follows at once
    s.say("how big was the kiwi harvest?")
    assert "kiwi harvest was 41 tonnes" in str(s.model.requests[-1]["messages"][-1]["content"])


def test_a_long_message_is_searched_by_its_start_and_end():
    from harness.rag.index import QUERY_CHARS, short_query
    assert short_query("what is the harvest?") == "what is the harvest?"
    long = short_query("Summarise the harvest: " + "filler words here " * 3000 + " - and what did netting cost?")
    assert len(long) <= QUERY_CHARS + 1 and long.startswith("Summarise the harvest") and long.endswith("netting cost?")
