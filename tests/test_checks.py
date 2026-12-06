# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The reply checks. Live, the app puts right what it can check exactly, in the reply (repair: a made-up picture
address, a link to a missing file, work whose test failed) - no rewrite. The number and currency measures are the
evals' (grounding), on the cases that once sent good replies back in a real chat: maths taken for money, a currency the
page wrote in words, old years."""

from harness.agents import validation



def test_maths_is_not_money():
    reply = ("The condition forces $C_1 = 1$, and with $x = e^t$ we get $$L = \\frac{(\\ln 2)^3}{3} - (\\ln 2)^2 "
             "+ 2\\ln 2 \\approx 1.0168$$ as the limit.")
    assert validation.grounding(reply, ["L numeric: 1.01684956453133"]) == []


def test_money_is_still_money():
    reply = "Sales were $41,200 in March."
    problems = validation.grounding(reply, ["march 41200"])
    assert any("$" in p for p in problems)
    assert validation.without_math("costs $5 and $10 today") == "costs $5 and $10 today"


def test_a_currency_written_in_words_backs_its_sign():
    page = 'Combos & Deals: "2 Regular Pizza @ Rs.99 each"'
    assert validation.grounding("The deal is 2 regular pizzas at ₹99 each.", [page]) == []
    assert validation.grounding("It costs €99.", [page]) != []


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


def test_numbers_in_code_and_maths_are_not_checked():
    reply = ("Run `docker run -p 8080:80 dvwa` then `gobuster -t 10`; the integral is $12\\ln 2 - 6$ and "
             "$2(\\ln 2)^3 - 6(\\ln 2)^2$.")
    assert validation.grounding(reply, ["ok"]) == []


def test_placement_lines_with_where_they_go():
    """![caption](address "side") is still checked; ![..](weather) is the app's own place, not a file; the numbers in a
    ```stats block are the answer's claims, so they are checked like prose."""
    found = "https://upload.example.org/tesla_1890.jpg"
    assert validation.unfound_media(f'![Tesla]({found} "side")', [found]) == []
    assert validation.unfound_media('![Tesla](https://example.org/made_up.jpg "side")', [found]) != []
    assert validation.placed_paths("![Weather in Pune](weather) and [the script](primes.py)") == ["primes.py"]
    stats = "```stats\n74% | women survived\n19% | men survived\n41.7 | mean fare\n```"
    problems = validation.grounding(stats, ["nothing numeric here"])
    assert any("74%" in p for p in problems)


def test_old_years_said_as_years_are_dates_not_data():
    # measured 2026-12-06: "Who was Nikola Tesla?" sent back for 1884, 1895 and 86 - a rewrite of 40 s for no error
    reply = ("Nikola Tesla (1856–1943) came to New York in 1884; by the 1890s his AC system lit the 1893 World's Fair, "
             "and Niagara's plant ran on it from 1895. He was born on 10 July 1856 and died at 86.")
    assert validation.grounding(reply, ["Nikola Tesla - Wikipedia"]) == []
    made_up = "Sales were 1500 units in March, 1720 in April and 1655 in May."
    assert any("1500" in p for p in validation.grounding(made_up, ["march"]))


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
