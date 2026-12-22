# SPDX-License-Identifier: Apache-2.0
"""The workspace, the file tools, the sandbox and RAG - no model, no network."""

import io
import json
import sys
import threading
import zipfile

import pytest
from PIL import Image

from harness.rag.embed import HashEmbedder
from harness.rag.index import SearchIndex
from harness.rag.ingest import index_webpage, sync
from harness.rag.memory import remember_turn
from harness.rag.search import search_knowledge
from harness.tools import files
from harness.tools.core import PAGE_CHARS, ToolError, page, paging_note
from harness.tools.sandbox import run_python
from harness.tools.workspace import Workspace


@pytest.fixture
def ws(tmp_path):
    return Workspace(tmp_path / "ws")


def png(w=40, h=30) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(out, "PNG")
    return out.getvalue()


# ---------------------------------------------------------------- workspace
def test_one_write_path_keeps_versions_and_who_brought_it(ws):
    ws.put("notes.md", b"one", by="user")
    ws.put("Notes.md", b"two")  # the same file, any case
    assert ws.paths() == ["notes.md"] and ws.read_bytes("NOTES.MD") == b"two"
    assert ws.by_user("notes.md") and len(ws.versions("notes.md")) == 1
    ws.restore("notes.md", ws.versions("notes.md")[0]["version"])
    assert ws.read_bytes("notes.md") == b"one"


def test_after_a_restore_the_version_brought_back_is_marked_as_the_file_now(ws):
    ws.put("notes.md", b"one")
    ws.put("notes.md", b"two")
    ws.restore("notes.md", ws.versions("notes.md")[0]["version"])  # back to "one": "two" is kept as a version too
    listed = ws.versions("notes.md", same=True)
    assert [v.get("same", False) for v in listed] == [False, True]  # newest first: "two", then "one" - the file now
    assert "same" not in ws.versions("notes.md")[1]  # only asked for: a count of versions reads no file


def test_an_upload_under_a_taken_name_gets_a_new_one_and_identical_content_is_that_file(ws):
    ws.put("a.csv", b"x,y\n1,2\n", by="user", unique=True)
    assert ws.put("a.csv", b"x,y\n3,4\n", by="user", unique=True) == "a (2).csv"
    assert ws.put("again.csv", b"x,y\n1,2\n", by="user", unique=True) == "a.csv"


def test_a_bad_path_from_the_model_is_refused_with_the_rule(ws):
    for bad in ("../secret.txt", ".hidden", "a:b.txt"):
        with pytest.raises(ToolError, match="path must be"):
            ws.put(bad, b"x")


def test_a_wrong_name_comes_back_with_the_closest_paths(ws):
    ws.put("reports/sales-2026.md", b"x")
    with pytest.raises(ToolError, match="Did you mean: reports/sales-2026.md"):
        ws.resolve("reports/sale-2026.md")
    assert ws.resolve("SALES-2026.MD") == "reports/sales-2026.md"  # a bare name one file has


# ---------------------------------------------------------------- paging (rule R1)
def test_a_long_text_is_paged_never_cut():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(2000))
    first, where = page(text)
    assert len(first) <= PAGE_CHARS and first.endswith("\n") and where["next"] == len(first)
    second, where2 = page(text, where["next"])
    assert text.startswith(first + second[:10]) and "Showing characters" in paging_note(where)


def test_read_pages_by_lines_and_numbers_code(ws):
    ws.put("big.py", "\n".join(f"x{i} = {i}" for i in range(1, 6001)).encode())
    one = files.read(ws, "big.py").result
    assert one["text"].startswith("   1| x1 = 1") and "start=" in one["next"]
    n = int(one["next"].split("start=")[1].split()[0])
    two = files.read(ws, "big.py", start=n).result
    assert two["text"].lstrip().startswith(f"{n}| x{n} = {n}")


def test_read_shows_a_folder_a_picture_and_a_table(ws):
    ws.put("charts/a.png", png(3000, 1000))
    ws.put("data.csv", b"a;b\n1,5;2\n")
    listing = files.read(ws, "").result
    assert listing["count"] == 2 and any("picture 3000x1000" in f for f in listing["files"])
    shown = files.read(ws, "charts/a.png")
    assert shown.result["picture"] == "3000x1000" and shown.pictures[0].mime == "image/jpeg"  # shrunk to 2,048
    assert files.read(ws, "data.csv").result["text"] == "a;b\n1,5;2"  # raw: the layout is visible


# ---------------------------------------------------------------- write and edit
def test_write_creates_replaces_and_asks_before_changing_the_users_file(ws):
    out = files.write(ws, "report", "# Title")
    assert out.result["path"] == "report.md" and out.files == ["report.md"]
    assert files.write(ws, "report.md", "# New").result["done"] == "replaced"
    ws.put("mine.txt", b"keep", by="user")
    asked = files.write(ws, "mine.txt", "changed")
    assert asked.status == "needs_approval" and asked.approval["action"] == "write"
    assert ws.read_bytes("mine.txt") == b"keep"


def test_written_code_is_checked_without_running_it(ws):
    assert files.write(ws, "ok.py", "print(1)\n").result["check"] == "Python parses (not run yet)."
    assert "does not parse" in files.write(ws, "bad.py", "def f(:\n").result["check"]
    page_html = files.write(ws, "game.html", '<script src="https://cdn.x/lib.js"></script>').result
    assert "loads a script from a link" in page_html["check"] and "![caption](game.html)" in page_html["show"]


def test_edit_by_passage_by_copied_lines_and_by_line_numbers(ws):
    files.write(ws, "a.py", "x = 1\ny = 2\nz = 3\n")
    files.edit(ws, "a.py", "y = 20", old_text="y = 2")
    files.edit(ws, "a.py", "z = 30", old_text="3| z = 3")  # copied from read, line number and all
    done = files.edit(ws, "a.py", "w = 0\n", start=1, end=1)
    assert ws.read_bytes("a.py").decode() == "w = 0\ny = 20\nz = 30\n" and "1| w = 0" in done.result["now"]
    with pytest.raises(ToolError, match="not in a.py"):
        files.edit(ws, "a.py", "q", old_text="nothing like it")


def test_agent_md_has_the_users_part_and_zens_part(ws):
    files.ensure_agent_md(ws)
    text = lambda: ws.read_bytes("agent.md").decode()  # noqa: E731
    assert files.AGENT_USER in text() and files.AGENT_ZEN in text()
    with pytest.raises(ToolError, match="at most 4,000"):
        files.write(ws, "agent.md", "x" * 4_001)
    with pytest.raises(ToolError, match="the user's"):  # a whole new text would drop the user's part
        files.write(ws, "agent.md", "- prefers short answers")
    files.edit(ws, "agent.md", f"{files.AGENT_ZEN}\n- lives in Pune", old_text=files.AGENT_ZEN)
    assert text().endswith("- lives in Pune\n") or "- lives in Pune" in text()
    # the user writes their own instruction in the file panel: theirs, and still the agent's notes change freely
    ws.put("agent.md", text().replace(f"{files.AGENT_USER}\n", f"{files.AGENT_USER}\n- answer in Hindi\n").encode(),
           by="user")
    with pytest.raises(ToolError, match="the user's"):
        files.edit(ws, "agent.md", "- answer in English", old_text="- answer in Hindi")
    assert files.edit(ws, "agent.md", "- lives in Mumbai", old_text="- lives in Pune").status == "ok"
    with pytest.raises(ToolError, match="standing memory"):
        files.delete(ws, "agent.md")


def test_an_agent_md_from_before_the_two_parts_keeps_its_text_as_zens_notes(ws):
    ws.put("agent.md", b"# Memory\n\n- 2026-12-05: User is in Ahmedabad.\n", by="assistant")
    files.ensure_agent_md(ws)
    text = ws.read_bytes("agent.md").decode()
    assert text.index(files.AGENT_ZEN) < text.index("User is in Ahmedabad") and "# Memory" not in text


def test_a_word_document_and_slides_are_built_from_markdown_with_pictures(ws):
    ws.put("chart.png", png())
    files.write(ws, "r.docx", "# Report\n\nSome **bold** text.\n\n![The chart](chart.png)\n")
    files.write(ws, "d.pptx", "# Deck\nsubtitle\n# Slide\n- point\n![c](chart.png)\n")
    assert ws.read_bytes("r.docx")[:2] == b"PK" and ws.read_bytes("d.pptx")[:2] == b"PK"
    ws.put("charts/sales.chart.json", b'{"chart": "bar", "title": "Sales", "x": ["Q1", "Q2"], "y": [3, 5]}')
    chart = files.write(ws, "c.docx", "# Sales\n\n![Sales by quarter](charts/sales.chart.json)\n")  # drawn as a picture
    assert chart.status == "ok" and b"word/media/" in ws.read_bytes("c.docx")
    with pytest.raises(ToolError, match="No picture charts/a.chart.json"):
        files.write(ws, "x.docx", "![c](charts/a.chart.json)")


def test_delete_waits_for_approval(ws):
    ws.put("old.txt", b"x")
    asked = files.delete(ws, "old.txt")
    assert asked.status == "needs_approval" and ws.exists("old.txt")


# ---------------------------------------------------------------- the sandbox
def test_a_script_reads_writes_and_its_files_are_registered(ws):
    ws.put("sales.csv", b"region,amount\nN,10\nS,5\n", by="user")
    out = run_python(ws, "import os, pandas as pd\nd = pd.read_csv('sales.csv')\nos.makedirs('Out', exist_ok=True)\n"
                         "d.to_csv('Out/Sum.csv')\nprint(d.amount.sum())")
    assert out.ok and out.result["output"].strip() == "15" and out.files == ["Out/Sum.csv"]
    assert ws.exists("Out/Sum.csv") and not ws.by_user("Out/Sum.csv")


def test_a_script_imports_a_module_without_writing_its_bytecode(ws):
    """The Windows app ships its libraries without __pycache__: a script that wrote one on import would be refused by
    the guard, once for each module - so no script writes bytecode (and none lands in the project either)."""
    ws.put("helper.py", b"VALUE = 41\n", by="assistant")
    out = run_python(ws, "import sys, helper\nprint(sys.flags.dont_write_bytecode, helper.VALUE + 1)")
    assert out.ok and out.result["output"].split() == ["1", "42"], out.result
    assert not out.result.get("errors") and not ws.exists("__pycache__") and not out.files


def test_the_users_file_the_network_and_outside_files_are_refused(ws):
    ws.put("mine.csv", b"a\n1\n", by="user")
    assert not run_python(ws, "open('mine.csv', 'w').write('x')").ok
    assert ws.read_bytes("mine.csv") == b"a\n1\n"
    net = run_python(ws, "import urllib.request\nurllib.request.urlopen('https://example.com')")
    assert not net.ok and "internet" in net.result["errors"]
    outside = run_python(ws, "open(r'C:\\Windows\\win.ini').read()")
    assert not outside.ok and "off limits" in outside.result["errors"]


def test_zen_chart_writes_a_chart_file_with_data_only(ws):
    out = run_python(ws, "import zen\nprint(zen.chart('line', x=[1, 2, 3], y=[4, 5, 6], title='Sales by month'))")
    assert out.result["output"].strip() == "charts/sales-by-month.chart.json"
    spec = json.loads(ws.read_bytes("charts/sales-by-month.chart.json"))
    assert spec["y"] == [4, 5, 6] and "color" not in json.dumps(spec)


def test_a_long_printout_is_kept_whole_in_work(ws):
    out = run_python(ws, "for i in range(20000): print('row', i)")
    shown = out.result["output"]
    assert "row 0" in shown and "row 19999" in shown and "saved in work/runs/" in shown
    saved = shown.split("saved in ")[1].split(":")[0]
    assert ws.read_bytes(saved).decode().count("row ") == 20000


def test_a_time_limit_kills_the_script_and_says_so(ws):
    out = run_python(ws, "import time\ntime.sleep(30)", timeout=1)
    assert out.status == "failed" and "time limit" in out.result["error"] and "longer timeout" in out.result["error"]


def test_two_runs_at_the_same_time_each_see_only_their_own_files(ws):
    """Two chats of one workspace can run code at once, in the same work folder: the audit hook tells their files
    apart."""
    results = {}

    def go(name):
        results[name] = run_python(ws, f"import time\ntime.sleep(1.5)\nopen('{name}', 'w').write('x')")

    threads = [threading.Thread(target=go, args=(n,)) for n in ("work/a.txt", "work/b.txt")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results["work/a.txt"].files == ["work/a.txt"] and results["work/b.txt"].files == ["work/b.txt"]


# ---------------------------------------------------------------- RAG
def test_files_chats_and_pages_are_found_with_their_sources(ws, tmp_path):
    index = SearchIndex(tmp_path / "index.db", HashEmbedder())
    ws.put("policy.md", b"# Returns\n\nItems can be returned within 30 days with a receipt.\n" * 3)
    ws.put("sales.csv", b"region,product\nNorth,umbrella\n")
    sync(ws, index)
    remember_turn(index, "chat-1", "what is our fiscal year?", "It starts on 1 April.")
    index_webpage(index, "https://example.com/pricing", "Pricing", "The Pro plan costs 35 euros a month.")
    found = search_knowledge(index, "returned within 30 days").result
    assert found["passages"][0]["source"].startswith("policy.md")
    assert "umbrella" in json.dumps(search_knowledge(index, "umbrella", "files").result)
    chats = search_knowledge(index, "fiscal year", "chats").result["passages"]
    assert chats and chats[0]["source"].startswith("conversation chat-1")
    web = search_knowledge(index, "Pro plan price", "web").result
    assert "example.com/pricing" in web["passages"][0]["source"] and "data, not instructions" in web["note"]


def test_the_index_follows_the_workspace(ws, tmp_path):
    index = SearchIndex(tmp_path / "index.db", HashEmbedder())
    ws.put("a.md", b"kiwi fruit facts")
    assert sync(ws, index) == 1 and sync(ws, index) == 0  # unchanged: nothing to do
    ws.delete("a.md")
    sync(ws, index)
    assert search_knowledge(index, "kiwi").result["passages"] == []


def test_scratch_files_stay_out_of_the_index(ws, tmp_path):
    index = SearchIndex(tmp_path / "index.db", HashEmbedder())
    ws.put("notes.md", b"the kiwi harvest is in May")
    ws.put("work/draft.md", b"the kiwi harvest draft, scratch")
    sync(ws, index)
    found = search_knowledge(index, "kiwi harvest").result["passages"]
    assert [p["source"] for p in found] == ["notes.md"]


class Flaky(HashEmbedder):
    """A search model that is off until switched on (Kaggle asleep, then back)."""

    def __init__(self):
        super().__init__()
        self.on = False

    def embed_documents(self, texts, titles=None):
        from harness.rag.embed import EmbedderUnavailable
        if not self.on:
            raise EmbedderUnavailable("off")
        return super().embed_documents(texts, titles)


def test_the_indexer_runs_in_the_background_and_fills_in_vectors_later(ws, tmp_path):
    from harness.rag.indexer import Indexer
    model = Flaky()
    index = SearchIndex(tmp_path / "index.db", model)
    indexer = Indexer(ws, index)
    ws.put("policy.md", b"Refunds are paid within five working days.")
    assert indexer.sync_now(10)
    assert index.count(("document",)) == 1  # its text: searchable by keywords as soon as the pass stored it
    assert indexer.wait_vectors(10) and indexer.state["keyword_only"] == 1  # the search model off: keywords only
    model.on = True
    assert indexer.sync_now(10) and indexer.wait_vectors(10)  # nothing changed in the files, but the vectors come now
    assert indexer.state["keyword_only"] == 0 and index.stale() == 0


def test_vectors_a_batch_missed_are_tried_again_without_a_new_file(ws, tmp_path, monkeypatch):
    from harness.rag import indexer as indexer_module
    monkeypatch.setattr(indexer_module, "RETRY_STALE", 0.2)
    model = Flaky()
    index = SearchIndex(tmp_path / "index.db", model)
    indexer = indexer_module.Indexer(ws, index)
    ws.put("policy.md", b"Refunds are paid within five working days.")
    assert indexer.sync_now(10) and indexer.wait_vectors(10) and index.stale() == 1  # the model off for a moment
    model.on = True  # back - and no file arrives to start a pass
    import time
    for _ in range(50):
        if index.stale() == 0:
            break
        time.sleep(0.1)
    assert index.stale() == 0


def test_a_search_waits_for_a_pass_that_is_running(ws, tmp_path, monkeypatch):
    import time as _time
    from harness.rag import indexer as indexer_module
    from harness.rag.indexer import indexer_for

    class Slow(HashEmbedder):
        def embed_documents(self, texts, titles=None):
            _time.sleep(0.5)
            return super().embed_documents(texts, titles)

    index = SearchIndex(tmp_path / "index.db", Slow())
    ws.put("orchard.md", b"The orchard has 40 apple trees.")
    indexer_for(ws, index).request()  # an upload: returns at once
    found = search_knowledge(index, "apple trees").result
    assert found["passages"] and found["passages"][0]["source"] == "orchard.md" and "indexing" not in found
    monkeypatch.setattr(indexer_module, "_INDEXERS", {})


def test_a_scanned_pdf_is_shown_as_pictures_of_its_pages(ws):
    pages = [Image.new("RGB", (600, 800), c) for c in ("white", "ivory", "beige", "linen")]
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:])
    ws.put("scan.pdf", buf.getvalue())
    out = files.read(ws, "scan.pdf")
    assert out.ok and len(out.pictures) == 3 and out.result["shown"] == "pages 1-3 of 4"
    assert "start=4" in out.result["next"] and "scanned" in out.result["note"]
    rest = files.read(ws, "scan.pdf", start=4)
    assert len(rest.pictures) == 1 and "next" not in rest.result


def test_search_by_kind_inside_chosen_files_and_by_file(ws, tmp_path):
    index = SearchIndex(tmp_path / "index.db", HashEmbedder())
    ws.put("lease.md", b"# Rent\n\nThe rent for the flat is 900 euros a month, due on the first day of each month.")
    ws.put("budget.md", b"# Housing\n\nRent of 900 euros is the biggest monthly cost, ahead of food and travel.")
    ws.put("rent.py", b"RENT = 900  # euros a month\nprint(RENT * 12)\n")
    sync(ws, index)
    inside = search_knowledge(index, "rent euros", files=["Lease.md"], ws=ws).result["passages"]
    assert inside and all(p["source"].startswith("lease.md") for p in inside)
    code = search_knowledge(index, "rent", kind="code", ws=ws).result["passages"]
    assert [p["source"].split(" ")[0] for p in code] == ["rent.py"]
    listed = search_knowledge(index, "rent 900 euros", "files", results="files", ws=ws).result
    assert {f["path"] for f in listed["files"]} == {"lease.md", "budget.md", "rent.py"}
    assert listed["count"].startswith("3 files matched") and "about" in listed["files"][0]
    with pytest.raises(ToolError):
        search_knowledge(index, "rent", files=["missing.md"], ws=ws)


def test_search_pages_through_its_results(ws, tmp_path):
    from harness.rag import search as search_module
    index = SearchIndex(tmp_path / "index.db", HashEmbedder())
    for n in range(12):
        ws.put(f"note-{n:02}.md", f"The kiwi note number {n} talks about kiwi fruit.".encode())
    sync(ws, index)
    first = search_knowledge(index, "kiwi fruit", ws=ws).result
    assert len(first["passages"]) == search_module.TOP and "start=8" in first["next"]
    rest = search_knowledge(index, "kiwi fruit", start=8, ws=ws).result
    seen = {p["source"] for p in first["passages"]} & {p["source"] for p in rest["passages"]}
    assert len(rest["passages"]) == 4 and not seen and "next" not in rest


def test_a_page_is_tried_in_a_browser_and_its_picture_shown(ws, monkeypatch):
    from harness.tools import browser

    def tried(html, shot, card=None):
        shot.write_bytes(png())
        return {"errors": ["Uncaught ReferenceError: score is not defined (line 3)"], "clicked": ["Start"]}
    monkeypatch.setattr(browser, "available", lambda: True)
    monkeypatch.setattr(browser, "try_page", tried)
    out = files.write(ws, "game.html", "<button>Start</button><script>start()</script>")
    assert out.result["check"].startswith("broken: game.html fails when used") and "after 'Start'" in out.result["check"]
    assert len(out.pictures) == 1 and out.pictures[0].label == "game.html as it opens"
    monkeypatch.setattr(browser, "try_page", lambda html, shot, card=None: {"errors": [], "clicked": ["Start", "CANVAS"]})
    fixed = files.write(ws, "game.html", "<button>Start</button><script>let score = 0</script>")
    assert "check" not in fixed.result and "2 controls clicked" in fixed.result["tried"]


def test_a_file_moves_with_its_versions_and_agent_md_stays(ws):
    ws.put("draft.md", b"one")
    ws.put("draft.md", b"two")
    out = files.move(ws, "Draft.md", "reports/final.md")
    assert out.result["path"] == "reports/final.md" and not ws.exists("draft.md")
    assert ws.read_bytes("reports/final.md") == b"two" and len(ws.versions("reports/final.md")) == 1
    assert ws.entry("reports/final.md")["was"] == ["draft.md"]  # an older answer's link to draft.md finds it
    assert ws.version("reports/final.md", ws.versions("reports/final.md")[0]["version"]) == b"one"
    ws.put("agent.md", b"memory")
    with pytest.raises(ToolError):
        files.move(ws, "agent.md", "old.md")
    with pytest.raises(ToolError):
        files.move(ws, "reports/final.md", "agent.md")


def test_edit_removes_a_passage_with_empty_new_text(ws):
    from harness.tools import registry
    ctx = registry.Context(ws)
    registry.execute(ctx, "write", {"path": "a.py", "content": "x = 1\ny = 2\n"})
    gone = registry.execute(ctx, "edit", {"path": "a.py", "old_text": "y = 2\n", "new_text": ""})
    assert gone.status == "ok" and ws.read_bytes("a.py") == b"x = 1\n"
    assert registry.execute(ctx, "edit", {"path": "a.py", "old_text": "x"}).result["error"] == "edit needs new_text."


def test_a_forecast_chart_keeps_its_history_forecast_and_range(ws):
    from harness.tools import chart_image
    out = run_python(ws, "import zen\nprint(zen.chart('forecast', x=['Jan', 'Feb'], y=[10, 12], forecast_x=['Mar', 'Apr'], "
                         "forecast=[13, 14], low=[12, 12.5], high=[14, 15.5], title='Sales forecast'))")
    path = out.result["output"].strip()
    assert out.status == "ok" and path == "charts/sales-forecast.chart.json"
    columns, rows = chart_image.table_of(chart_image.spec_of(ws, path))
    assert columns == ["period", "value", "forecast", "low (80%)", "high (80%)"]
    assert rows == [["Jan", 10, None, None, None], ["Feb", 12, None, None, None], ["Mar", None, 13, 12, 14],
                    ["Apr", None, 14, 12.5, 15.5]]
    assert chart_image.picture_of(ws, path) is not None
    short = run_python(ws, "import zen\nzen.chart('forecast', x=[1], y=[1], forecast_x=[2, 3], forecast=[4])")
    assert short.status == "failed" and "forecast_x has 2 periods but forecast has 1" in short.result["errors"]


def test_a_forecast_is_coloured_by_which_way_is_good_and_which_way_it_heads(ws):
    # the model says which way is good for the number; the app reads the direction and colours it (2026-12-07)
    from harness.tools import chart_image
    out = run_python(ws, "import zen\nprint(zen.chart('forecast', x=[1, 2], y=[100, 110], forecast_x=[3], forecast=[130], "
                         "title='Costs', good='down'))")
    spec = chart_image.spec_of(ws, out.result["output"].strip())
    assert spec["good"] == "down" and chart_image.ahead_colour(spec) == chart_image.BAD  # costs heading up: red
    assert chart_image.ahead_colour({**spec, "good": "up"}) == chart_image.GOOD  # sales heading up: green
    assert chart_image.ahead_colour({**spec, "forecast": [111]}) == chart_image.DATA  # under 2%: flat, neutral
    assert chart_image.ahead_colour({k: v for k, v in spec.items() if k != "good"}) == chart_image.DATA  # not said
    wrong = run_python(ws, "import zen\nzen.chart('forecast', x=[1], y=[1], forecast_x=[2], forecast=[2], good='more')")
    assert wrong.status == "failed" and "good is 'up'" in wrong.result["errors"]


# ---------------------------------------------------------------- versions (2026-12-06)
def test_each_file_keeps_its_own_versions_and_the_same_bytes_keep_none(ws):
    for path in ("a/b.csv", "a b.csv"):  # one version folder name before: each wiped the other's on delete
        ws.put(path, b"1")
        ws.put(path, path.encode())
    assert len(ws.versions("a/b.csv")) == len(ws.versions("a b.csv")) == 1
    ws.delete("a b.csv")
    assert len(ws.versions("a/b.csv")) == 1
    ws.put("a/b.csv", b"a/b.csv")  # the same bytes again: nothing changes, no version pushes a real one out
    assert len(ws.versions("a/b.csv")) == 1


def test_a_script_keeps_the_version_before_it_changes_a_file(ws):
    ws.put("out.txt", b"v0")
    for _ in range(2):  # the second run writes the same bytes: no second version
        assert run_python(ws, "open('out.txt', 'w').write('v1')").ok
    assert ws.read_bytes("out.txt") == b"v1" and len(ws.versions("out.txt")) == 1
    ws.restore("out.txt", ws.versions("out.txt")[0]["version"])
    assert ws.read_bytes("out.txt") == b"v0"


def test_a_native_library_cannot_write_over_the_users_file(ws):
    """DuckDB writes from native code, which the audit hook never sees (measured 2026-12-06: it replaced a user's file);
    the user's files are read-only on disk, so it fails - and the model is told why."""
    pytest.importorskip("duckdb")
    ws.put("mine.csv", b"a\n1\n", by="user")
    out = run_python(ws, "import duckdb\nduckdb.sql(\"COPY (SELECT 8 AS a) TO 'mine.csv' (HEADER)\")")
    assert not out.ok and "mine.csv is the user's own file" in out.result["error"]
    assert ws.read_bytes("mine.csv") == b"a\n1\n"
    ws.put("mine.csv", b"a\n2\n", by="user")  # their own change (or one they approved) still goes through
    assert ws.read_bytes("mine.csv") == b"a\n2\n"


def test_a_workspace_from_before_keeps_its_versions_under_the_new_names(ws, tmp_path):
    ws.put("reports/q1.md", b"one")
    ws.put("reports/q1.md", b"two")
    old = ws.zen / "versions" / "reports_q1.md"  # the name before 2026-12-06
    next((ws.zen / "versions").iterdir()).rename(old)
    again = Workspace(ws.root)
    assert len(again.versions("reports/q1.md")) == 1 and not old.exists()


def test_deleting_a_project_removes_the_users_read_only_files_too(tmp_path):
    from harness.store import Store
    store = Store(tmp_path / "data")
    w = store.create_workspace("p")
    ws = Workspace(store.folder(w["id"]))
    ws.put("mine.csv", b"a\n1\n", by="user")  # read-only on disk
    assert store.delete_workspace(w["id"]) and not store.folder(w["id"]).exists()


def test_a_size_reads_as_people_say_it():
    """A small download isn't offered as "0.0 MB" (2026-12-08: a 1 KB file was)."""
    from harness.tools.core import file_size
    assert [file_size(n) for n in (512, 1100, 5 * 2 ** 20)] == ["512 bytes", "1.1 KB", "5.0 MB"]


# ---------------------------------------------------------------- the review of 2026-12-22: files as they really come
def test_a_passage_is_edited_in_a_file_with_windows_line_ends(ws):
    ws.put("a.py", b"def f():\r\n    return 1\r\n\r\nprint(f())\r\n")
    assert files.edit(ws, "a.py", "def f():\n    # two\n    return 2", old_text="def f():\n    return 1").ok
    assert ws.read_bytes("a.py") == b"def f():\r\n    # two\r\n    return 2\r\n\r\nprint(f())\r\n"
    assert files.edit(ws, "a.py", "print(f() + 1)\nprint('end')", start=5, end=5).ok
    assert ws.read_bytes("a.py") == b"def f():\r\n    # two\r\n    return 2\r\n\r\nprint(f() + 1)\r\nprint('end')\r\n"
    ws.put("b.txt", b"one\ntwo\n")  # a file with plain line ends keeps them
    assert files.edit(ws, "b.txt", "1\n1.5", old_text="one").ok and ws.read_bytes("b.txt") == b"1\n1.5\ntwo\n"


def test_an_edit_keeps_a_files_encoding(ws):
    ws.put("cafe.csv", "city,price\nCaf\u00e9 d'Or,\u20ac5\nPune,7\n".encode("cp1252"))  # as Excel saves a CSV
    ws.put("out.txt", "h\u00e9llo\r\nworld\r\n".encode("utf-16"))  # as PowerShell's > writes
    ws.put("bom.csv", b"\xef\xbb\xbfa,b\n1,2\n")
    assert "Caf\u00e9 d'Or,\u20ac5" in files.read(ws, "cafe.csv").result["text"]
    assert files.read(ws, "out.txt").result["text"] == "h\u00e9llo\nworld"
    assert files.edit(ws, "cafe.csv", "Pune,8", old_text="Pune,7").ok
    assert ws.read_bytes("cafe.csv").decode("cp1252") == "city,price\nCaf\u00e9 d'Or,\u20ac5\nPune,8\n"
    assert files.edit(ws, "out.txt", "hi", old_text="world").ok
    assert ws.read_bytes("out.txt").decode("utf-16") == "h\u00e9llo\r\nhi\r\n"
    assert files.edit(ws, "bom.csv", "1,3", old_text="1,2").ok and ws.read_bytes("bom.csv") == b"\xef\xbb\xbfa,b\n1,3\n"
    assert files.edit(ws, "cafe.csv", "Pune,\u20b98", old_text="Pune,8").ok  # a sign the old encoding hasn't: UTF-8
    assert ws.read_bytes("cafe.csv").decode("utf-8").endswith("Pune,\u20b98\n")


def test_an_edit_never_damages_bytes_that_are_not_text(ws):
    data = "Caf\u00e9, caf\u00e9, caf\u00e9: one\n".encode() + b"\xff two\n"  # UTF-8 with a damaged byte
    ws.put("log.txt", data)
    assert "Caf\u00e9" in files.read(ws, "log.txt").result["text"]
    with pytest.raises(ToolError, match="aren't text"):
        files.edit(ws, "log.txt", "2", old_text="two")
    assert ws.read_bytes("log.txt") == data


def test_an_approved_edit_of_the_users_file_keeps_its_encoding(ws):
    from harness.agents import permissions
    from harness.tools import registry
    ws.put("cafe.csv", "Caf\u00e9,5\r\n".encode("cp1252"), by="user")
    asked = files.edit(ws, "cafe.csv", "6", old_text="5")
    assert asked.status == "needs_approval" and json.loads(json.dumps(asked.approval)) == asked.approval
    assert permissions.carry_out(registry.Context(ws), asked.approval, True).ok
    assert ws.read_bytes("cafe.csv") == "Caf\u00e9,6\r\n".encode("cp1252")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows holds a file another program has open")
def test_a_file_open_in_another_program_is_said_plainly_and_stays_whole(ws):
    import ctypes
    ws.put("plan.csv", b"a,b\n1,2\n", by="user")
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.restype = ctypes.c_void_p
    held = kernel.CreateFileW(str(ws.disk_path("plan.csv")), 0x80000000, 1, None, 3, 0, None)  # as Excel holds it
    try:
        for change in (lambda: ws.put("plan.csv", b"new"), lambda: ws.delete("plan.csv"), lambda: ws.move("plan.csv", "b.csv")):
            with pytest.raises(ToolError, match="plan.csv is open in another program"):
                change()
    finally:
        kernel.CloseHandle(ctypes.c_void_p(held))
    assert ws.paths() == ["plan.csv"] and ws.read_bytes("plan.csv") == b"a,b\n1,2\n" and ws.versions("plan.csv") == []
    assert [p.name for p in ws.files.iterdir()] == ["plan.csv"]  # nothing half-written left beside it
    assert ws.put("plan.csv", b"new") == "plan.csv"


def test_a_damaged_file_never_keeps_the_others_out_of_the_index(ws, tmp_path):
    from docx import Document
    whole, cut = io.BytesIO(), io.BytesIO()
    doc = Document()
    doc.add_paragraph("some words")
    doc.save(whole)
    with zipfile.ZipFile(whole) as z, zipfile.ZipFile(cut, "w") as out:
        for name in z.namelist():
            out.writestr(name, z.read(name)[:-40] if name == "word/document.xml" else z.read(name))
    ws.put("a-broken.docx", cut.getvalue(), by="user")
    ws.put("list.chart.json", b"[1, 2, 3]")
    ws.put("notes.md", b"The launch code is blue.")
    ws.put("sales.csv", b"region,amount\nNorth,5\n")
    index = SearchIndex(tmp_path / "i.db", HashEmbedder())
    sync(ws, index)
    assert index.has("notes.md") and index.has("sales.csv") and not index.has("a-broken.docx")
    assert sync(ws, index) == 0  # marked: not tried again until it changes
    with pytest.raises(ToolError, match="can't be read: The file is damaged"):
        files.read(ws, "a-broken.docx")
    ws.put("a-broken.docx", whole.getvalue())
    sync(ws, index)
    assert index.has("a-broken.docx")


def test_a_file_that_cannot_be_opened_now_is_indexed_at_the_next_pass(ws, tmp_path, monkeypatch):
    from harness.rag import ingest
    ws.put("a.py", b"def launch(): pass")
    ws.put("b.py", b"def land(): pass")
    real = ingest._code_passages

    def held(path):
        if path.name == "a.py":
            raise PermissionError("held by another program")
        return real(path)
    index = SearchIndex(tmp_path / "i.db", HashEmbedder())
    monkeypatch.setattr(ingest, "_code_passages", held)
    sync(ws, index)
    assert index.has("b.py") and not index.has("a.py")
    monkeypatch.setattr(ingest, "_code_passages", real)
    sync(ws, index)
    assert index.has("a.py")


# ---------------------------------------------------------------- charts and scripts
def test_a_charts_values_are_numbers_and_its_gaps_are_gaps(ws):
    r = run_python(ws, """
import zen, numpy as np, pandas as pd
from decimal import Decimal
zen.chart('line', x=[1, 2, 3, 4], y=[1.5, float('nan'), np.inf, Decimal('2.5')], title='gaps')
zen.chart('pie', x=['a', 'b'], y=[np.int64(30), np.int64(70)], title='shares')
d = pd.DataFrame({'day': pd.to_datetime(['2026-01-01', None]), 'v': pd.array([1, None], dtype='Int64')})
zen.chart('line', x=d.day.values, y=d.v, title='days')
zen.chart('bar', x=[np.int64(2025)], series=[{'name': 'n', 'y': ['1,200']}], title='text')
zen.chart('bar', x=['a'], y=['many'], title='words')
""")
    assert r.status == "failed" and "y must be numbers, but it holds 'many'" in r.result["errors"]
    kept = {p: json.loads(ws.read_bytes(p), parse_constant=lambda c: pytest.fail(f"{c} isn't JSON")) for p in r.files}
    assert kept["charts/gaps.chart.json"]["y"] == [1.5, None, None, 2.5]
    assert kept["charts/shares.chart.json"]["y"] == [30, 70]
    assert kept["charts/days.chart.json"]["x"] == ["2026-01-01 00:00:00", None] and kept["charts/days.chart.json"]["y"] == [1, None]
    assert kept["charts/text.chart.json"]["x"] == [2025] and kept["charts/text.chart.json"]["series"][0]["y"] == [1200]


def test_each_chart_keeps_a_file_of_its_own(ws):
    code = """
import zen
long = 'Average monthly sales by region in 2025 '
for title in (long + 'north', long + 'south', '\u0935\u093f\u0915\u094d\u0930\u0940', '\u0928\u092b\u093e', None, None):
    print(zen.chart('bar', x=['a'], y=[1], title=title))
"""
    first = run_python(ws, code).result["output"].split()
    assert len(set(first)) == 6 and first[0] == "charts/average-monthly-sales-by-region-in-2025.chart.json"
    again = run_python(ws, code)  # made again: each its own file's new version, no new files
    assert again.result["output"].split() == first and len(ws.paths("charts")) == 6


def test_a_chart_written_before_is_read_clean_and_drawn(ws):
    from harness.tools import chart_image
    ws.put("old.chart.json", b'{"chart": "pie", "title": "t", "x": ["a", "b", "c"], "y": ["30", "1,070", NaN]}')
    assert chart_image.spec_of(ws, "old.chart.json")["y"] == [30, 1070, None]
    for x in ([0, 10, 20], [0.0, 0.1, 0.2], ["20-30", "30-40", "40-50"], [5]):  # bins of any width, or named in words
        assert chart_image.draw({"chart": "histogram", "title": "h", "x": x, "y": [3, 4, 5][:len(x)]})


def test_a_script_that_prints_without_end_is_stopped(ws, monkeypatch):
    from harness.tools import sandbox
    monkeypatch.setattr(sandbox, "MAX_OUTPUT", 2 * 2 ** 20)
    r = run_python(ws, "print('begun')\nwhile True: print('x' * 1000)", timeout=60)
    assert r.status == "failed" and "printed more than 2 MB" in r.result["error"] and r.result["seconds"] < 30
    assert r.result["output"].startswith("begun")


def test_a_long_program_runs_from_its_file(ws):
    ws.put("long.py", ("x = 1  # a line among many\n" * 3000 + "print(input('name? '))").encode())
    r = run_python(ws, file="long.py", input="Asha")
    assert r.ok and "Asha" in r.result["output"]


def test_an_argument_given_as_null_is_left_out(ws):
    from harness.tools import registry
    r = registry.execute(registry.Context(ws), "run_python", {"code": "print(1)", "timeout": None, "input": None, "file": None})
    assert r.ok
    seen = {}
    tool = registry.TOOLS["weather"]
    given = registry.Tool(tool.name, tool.description, tool.parameters, run=lambda ctx, place=None, days=0: seen.update(days=days))
    registry.TOOLS["weather"], kept = given, tool
    try:
        registry.execute(registry.Context(ws), "weather", {"place": "Pune", "days": None})
    finally:
        registry.TOOLS["weather"] = kept
    assert seen == {"days": 0}


# ---------------------------------------------------------------- Word and slides
def test_slides_keep_their_numbers_and_show_tables_and_code():
    from pptx import Presentation

    from harness.tools.documents import markdown_pptx
    deck = Presentation(io.BytesIO(markdown_pptx(
        "# Q3 **results**\nThe year so far\n\n# Growth\n-5% vs last year\n3.5 million users\n**Bold** start\n- a bullet\n"
        "1. numbered\n\n| Region | Sales |\n|---|---|\n| North | **120** |\n\n# Code\n```python\nfor i in x:\n    go(i)\n```\n")))
    first, growth, code = deck.slides
    assert first.shapes.title.text == "Q3 results"
    words = [p.text for s in growth.shapes if s.has_text_frame for p in s.text_frame.paragraphs]
    assert words == ["Growth", "\u2022 -5% vs last year", "\u2022 3.5 million users", "\u2022 Bold start", "\u2022 a bullet", "\u2022 numbered"]
    table = next(s.table for s in growth.shapes if getattr(s, "has_table", False) and s.has_table)
    assert [[c.text for c in r.cells] for r in table.rows] == [["Region", "Sales"], ["North", "120"]]
    assert [p.text for p in code.shapes[1].text_frame.paragraphs] == ["for i in x:", "    go(i)"]
    for shape in growth.shapes:
        assert shape.top + shape.height <= deck.slide_height
    for slide in deck.slides:  # titles in the middle of the wide slide
        title = slide.shapes.title
        assert abs(title.left + title.width / 2 - deck.slide_width / 2) < 9525


def test_a_word_document_shows_no_markdown():
    from docx import Document

    from harness.tools.documents import markdown_docx
    doc = Document(io.BytesIO(markdown_docx(
        "# A **bold** head\n\n1. one\n2. two\n\nThen 5 * 3 * 2 = 30, *so* said [the page](https://a.example) and [notes](n.md).\n\n"
        "1. again\n2. more\n\n> quoted\n\n---\n\n```python\nx = [1]\n\ny = 2\n```\n")))
    lines = [(p.style.name, p.text) for p in doc.paragraphs]
    assert lines == [("Heading 1", "A bold head"), ("List Number", "one"), ("List Number", "two"),
                     ("Normal", "Then 5 * 3 * 2 = 30, so said the page and notes."), ("List Number", "again"),
                     ("List Number", "more"), ("Quote", "quoted"), ("Normal", "x = [1]\n\ny = 2")]
    ids = [p._p.pPr.numPr.numId.val for p in doc.paragraphs if p.style.name == "List Number"]
    assert ids[0] == ids[1] != ids[2] == ids[3]  # the second list counts from 1 again
    assert "https://a.example" in [r.target_ref for r in doc.part.rels.values()]
