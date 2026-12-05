# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The reply checks on the cases that sent good replies back in a real chat (2026-12-05): maths taken for money, a
currency the page wrote in words, a CDN picture at another size - and that they still catch what they are for."""

from harness.agents import validation

CHECK = dict(exists=lambda p: True, used_tools=True)


def test_maths_is_not_money():
    reply = ("The condition forces $C_1 = 1$, and with $x = e^t$ we get $$L = \\frac{(\\ln 2)^3}{3} - (\\ln 2)^2 "
             "+ 2\\ln 2 \\approx 1.0168$$ as the limit.")
    assert validation.check_reply(reply, evidence=["L numeric: 1.01684956453133"], **CHECK) == []


def test_money_is_still_money():
    reply = "Sales were $41,200 in March."
    problems = validation.check_reply(reply, evidence=["march 41200"], **CHECK)
    assert any("$" in p for p in problems)
    assert validation.without_math("costs $5 and $10 today") == "costs $5 and $10 today"


def test_a_currency_written_in_words_backs_its_sign():
    page = 'Combos & Deals: "2 Regular Pizza @ Rs.99 each"'
    assert validation.check_reply("The deal is 2 regular pizzas at ₹99 each.", evidence=[page], **CHECK) == []
    assert validation.check_reply("It costs €99.", evidence=[page], **CHECK) != []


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
    assert validation.check_reply(reply, evidence=["ok"], **CHECK) == []
