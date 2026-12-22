# SPDX-License-Identifier: Apache-2.0
"""The reply checks the app makes live: it puts right what it can check exactly, in the reply (repair: a made-up
picture address, a link to a missing file, work whose test failed) - no rewrite, and the words are never judged."""

from harness.agents import validation


def test_a_picture_at_another_size_is_the_same_picture():
    found = "https://static0.cbrimages.com/wp/2026/11/op_1200_m_08.png?q=49&fit=crop&w=480&h=400&dpr=2"
    shown = "https://static0.cbrimages.com/wp/2026/11/op_1200_m_08.png?q=70&fit=crop&w=825&dpr=1"
    assert validation.unfound_media(f"![Robin reads]({shown})", [f'"pictures": ["{found}"]']) == []
    made_up = "https://static0.cbrimages.com/wp/2026/11/op_1200_m_99.png"
    assert validation.unfound_media(f"![x]({made_up})", [found]) == [made_up]


def test_a_video_must_match_whole():
    found = "https://www.youtube.com/watch?v=-YlmnPh-6rE"
    other = "https://www.youtube.com/watch?v=AAAAAAAAAAA"
    assert validation.unfound_media(f"![song]({found})", [found]) == []
    assert validation.unfound_media(f"![song]({other})", [found]) == [other]


def test_placement_lines_with_where_they_go():
    """![caption](address "side") is still checked; ![..](weather) is the app's own place, not a file."""
    found = "https://upload.example.org/tesla_1890.jpg"
    assert validation.unfound_media(f'![Tesla]({found} "side")', [found]) == []
    assert validation.unfound_media('![Tesla](https://example.org/made_up.jpg "side")', [found]) != []
    assert validation.placed_paths("![Weather in Pune](weather) and [the script](primes.py)") == ["primes.py"]


def test_the_app_puts_right_what_it_can_check_exactly():
    found = "https://upload.example.org/Tesla_(1856-1943)_portrait.jpg"
    reply = (f'![Tesla]({found} "side")\n\nHe was an inventor. ![Made up](https://example.org/nope.jpg)\n\n'
             "The script: [rename.py](rename.py). ![Chart](charts/none.png) ![Pune](weather)")
    fixed, did = validation.repair(reply, exists=lambda p: p == "game.html", evidence=[found])
    assert fixed == f'![Tesla]({found} "side")\n\nHe was an inventor. \n\nThe script: rename.py.  ![Pune](weather)'
    assert len(did) == 3 and "nope.jpg" in did[0]


def test_work_whose_test_failed_gets_a_note_not_a_rewrite():
    broken = {"game.html": "game.html fails when used: Uncaught TypeError: x is null (tried in a browser, after "
                           "'Start'). Fix it before saying it works."}
    fixed, did = validation.repair("Here's your game! ![Game](game.html)", exists=lambda p: True, evidence=[],
                                   broken=broken)
    assert fixed.endswith("> **Note:** game.html fails when used: Uncaught TypeError: x is null (tried in a browser, "
                          "after 'Start') - it may not work yet.") and did == ["noted that game.html failed its test"]
    assert validation.repair("All good.", exists=lambda p: True, evidence=[]) == ("All good.", [])


def test_code_in_a_reply_is_left_exactly_as_written():
    """2026-12-22: handlers[name](event) in an answer's code was taken for a link to a missing file: handlersname."""
    code = "```js\nhandlers[name](event);\n\n\n\nmatrix[i](x)\n```"
    text = f"Use [the notes](gone.md):\n\n{code}\n\nAnd `callbacks[key](value)`, or ``a[b](c) ` d``."
    fixed, did = validation.repair(text, exists=lambda p: False, evidence=[])
    assert code in fixed and "`callbacks[key](value)`" in fixed and "``a[b](c) ` d``" in fixed
    assert fixed.startswith("Use the notes:") and len(did) == 1  # the words' own link still put right
    still_open = "~~~py\nrows[0](x)"
    assert validation.repair(still_open, exists=lambda p: False, evidence=[]) == (still_open, [])
    assert validation.placed_paths("`![a](a.png)` and ![b](b.png)") == ["b.png"]
