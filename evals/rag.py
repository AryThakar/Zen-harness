# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Retrieval eval: does search_knowledge find the right document - and the right page of a PDF?

    documents  twelve short policy documents and 24 labelled questions, one right document each
    pages      a six-page handbook PDF (real text, a fact a page) and 8 questions, one right page each
Half the questions are asked in the documents' own words, half paraphrased (no shared key word) - which is where
search by meaning earns its place. The same index is searched two ways: keywords alone (SQLite FTS5's BM25) and hybrid
(BM25 + EmbeddingGemma vectors, fused by reciprocal rank fusion). Measured, not graded: recall@1, recall@5 and mean
reciprocal rank (MRR), recall@1 with its 95% interval - the sets are small, and the interval says so.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from harness.rag.embed import kaggle_embedder
from harness.rag.index import SearchIndex
from harness.rag.ingest import DOCUMENT, sync
from harness.tools.workspace import Workspace

from .common import Run, wilson

DOCS = {
    "returns.md": "# Returns\nCustomers may return unused items within 30 days of delivery with the original receipt. "
                  "Refunds are paid to the original card within 5 working days. Sale items can be exchanged but not refunded.",
    "travel.md": "# Business travel\nEconomy class for flights under 6 hours; premium economy above that. Hotels up to "
                 "180 euros a night in capitals, 120 elsewhere. Book through the travel desk at least 14 days ahead.",
    "security.md": "# Account security\nPasswords need 14 characters and are changed only when a breach is suspected. "
                   "Two-factor authentication is required on email and the VPN. Lost laptops are reported within 1 hour.",
    "holidays.md": "# Paid leave\nEveryone gets 25 days of paid leave a year plus public holidays. Up to 5 unused days "
                   "carry over to March of the next year. Leave requests go to your manager two weeks before.",
    "expenses.md": "# Expenses\nSubmit receipts within 30 days in the expense tool. Meals are covered up to 40 euros a "
                   "day when travelling. Alcohol and fines are never reimbursed. Claims are paid with the next salary.",
    "onboarding.md": "# Onboarding\nNew starters get a laptop and accounts on day one, a buddy for the first month, and "
                     "a check-in with their manager after 30, 60 and 90 days. Security training is due in week one.",
    "code_review.md": "# Code review\nEvery change needs one approving review before it is merged; changes to payments "
                      "need two. Reviews are answered within one working day. Tests must pass in CI before review.",
    "incidents.md": "# Incident response\nA severity-1 incident pages the on-call engineer at once and opens a call within "
                    "15 minutes. Status updates go out every 30 minutes. A blameless post-mortem follows within 5 days.",
    "shipping.md": "# Shipping\nOrders placed before 2 pm ship the same day. Standard delivery takes 3 to 5 working days; "
                   "express arrives the next working day for 9.90 euros. Free standard delivery above 50 euros.",
    "warranty.md": "# Warranty\nElectronics carry a 2-year warranty covering manufacturing faults. Water damage and "
                   "drops are not covered. Repairs take up to 10 working days; a replacement is sent if repair fails.",
    "remote.md": "# Remote work\nStaff may work from home up to 3 days a week. Core hours are 10 to 4 in the office's time "
                 "zone. A home-office allowance of 300 euros is paid once for a chair or a desk.",
    "privacy.md": "# Customer data\nCustomer data is kept for 6 years after the last order, then deleted. Requests to see "
                  "or delete one's data are answered within 30 days. Data never leaves the EU.",
}
QUESTIONS = [  # (question, the right document, phrasing)
    ("How many days do customers have to return items?", "returns.md", "same words"),
    ("Can I get my money back if the thing I bought turns out to be unwanted?", "returns.md", "paraphrased"),
    ("What class can I fly on a long business flight?", "travel.md", "same words"),
    ("How much can I spend on a place to sleep when visiting Paris for work?", "travel.md", "paraphrased"),
    ("How long must passwords be?", "security.md", "same words"),
    ("What do I do if my work computer gets stolen?", "security.md", "paraphrased"),
    ("How many days of paid leave do we get?", "holidays.md", "same words"),
    ("Can vacation I didn't use roll into next year?", "holidays.md", "paraphrased"),
    ("What is the daily limit for meals when travelling?", "expenses.md", "same words"),
    ("Will the company pay for wine at a client dinner?", "expenses.md", "paraphrased"),
    ("Who is the buddy for new starters?", "onboarding.md", "same words"),
    ("What happens during my first three months at the company?", "onboarding.md", "paraphrased"),
    ("How many approving reviews does a change need?", "code_review.md", "same words"),
    ("Who has to sign off before my pull request goes in?", "code_review.md", "paraphrased"),
    ("What happens in a severity-1 incident?", "incidents.md", "same words"),
    ("How fast do we get people on a call when production is down?", "incidents.md", "paraphrased"),
    ("When do orders ship the same day?", "shipping.md", "same words"),
    ("How long until my parcel arrives if I don't pay extra?", "shipping.md", "paraphrased"),
    ("How long is the warranty on electronics?", "warranty.md", "same words"),
    ("My phone fell in the pool, will they fix it for free?", "warranty.md", "paraphrased"),
    ("How many days a week can staff work from home?", "remote.md", "same words"),
    ("Is there money for a desk for my home office?", "remote.md", "paraphrased"),
    ("How long is customer data kept?", "privacy.md", "same words"),
    ("Can a client ask us to erase everything we hold about them?", "privacy.md", "paraphrased"),
]
PAGES = [  # (heading, text) - one fact a page
    ("Welcome", "This handbook explains how the office works. Each section has its own page; ask People Operations "
                "when something is not covered here."),
    ("Probation", "New employees have a probation period of four months. During probation either side may end the "
                  "contract with two weeks' notice; after it, the notice period is one month."),
    ("Parking", "The office car park has 40 spaces. A monthly parking permit costs 35 euros and is booked through "
                "the facilities desk; bicycles park free in the basement rack."),
    ("Equipment", "Every employee gets a laptop that is replaced every three years. Monitors and headsets are ordered "
                  "from the IT portal and arrive within five working days."),
    ("Training", "Each employee has a training budget of 1,200 euros a year for courses, books and conferences, "
                 "approved by their manager in advance."),
    ("Leaving", "When someone leaves, their laptop and badge are returned on the last day and their accounts are "
                "closed within 24 hours."),
]
PAGE_QUESTIONS = [  # (question, the right page, phrasing)
    ("How long is the probation period?", 2, "same words"),
    ("How long do I have to wait before my job is really secure?", 2, "paraphrased"),
    ("How much does a monthly parking permit cost?", 3, "same words"),
    ("What does it cost to leave my car at the office every month?", 3, "paraphrased"),
    ("How often is a laptop replaced?", 4, "same words"),
    ("When do I get a new computer?", 4, "paraphrased"),
    ("What is the training budget per year?", 5, "same words"),
    ("How much can I spend on courses and conferences?", 5, "paraphrased"),
]
K = 5


def handbook_pdf(path: Path) -> None:
    """The handbook as a real PDF - each page's text extractable (TrueType text, matplotlib's PDF backend)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    plt.rcParams["pdf.fonttype"] = 42
    with PdfPages(path) as pdf:
        for n, (head, text) in enumerate(PAGES, start=1):
            fig = plt.figure(figsize=(8.27, 11.69))
            fig.text(0.1, 0.92, head, fontsize=20, weight="bold")
            words, line, y = text.split(), "", 0.86
            for w in words:
                if len(line) + len(w) > 80:
                    fig.text(0.1, y, line, fontsize=11)
                    line, y = "", y - 0.025
                line = f"{line} {w}".strip()
            fig.text(0.1, y, line, fontsize=11)
            fig.text(0.5, 0.04, f"Page {n}", fontsize=9, ha="center")
            pdf.savefig(fig)
            plt.close(fig)


def ranks(index: SearchIndex) -> list[int | None]:
    """For each question, the rank (1 = first) of the right document among the documents returned, or None."""
    out = []
    for question, right, _ in QUESTIONS:
        hits, _ = index.search(question, (DOCUMENT,), 20)
        order = list(dict.fromkeys(h.ref for h in hits))
        out.append(order.index(right) + 1 if right in order else None)
    return out


def page_ranks(index: SearchIndex) -> list[int | None]:
    """For each question, the rank of the right page of handbook.pdf among the passages returned, or None."""
    out = []
    for question, page, _ in PAGE_QUESTIONS:
        hits, _ = index.search(question, (DOCUMENT,), 10, refs=("handbook.pdf",))
        pages = list(dict.fromkeys(h.page for h in hits))
        out.append(pages.index(page) + 1 if page in pages else None)
    return out


def metrics(rs: list[int | None], asked=QUESTIONS, subset=None) -> dict:
    picked = [r for r, q in zip(rs, asked) if subset is None or q[2] == subset]
    n = len(picked)
    at1, at5 = sum(r == 1 for r in picked if r), sum(r <= K for r in picked if r)
    return {"n": n, "recall@1": at1 / n, "recall@5": at5 / n, "MRR": sum(1 / r for r in picked if r) / n,
            "recall@1 CI": [round(x, 2) for x in wilson(at1, n)]}


def table(title: str, found: dict[str, list], asked: list) -> tuple[list[str], dict]:
    lines = [f"### {title}", "", "| search | asked | questions | recall@1 (95% CI) | recall@5 | MRR |", "|---|---|---|---|---|---|"]
    out = {}
    for how, rs in found.items():
        for part in ("same words", "paraphrased", None):
            m = metrics(rs, asked, part)
            out[f"{how} {part or 'all'}"] = m
            lines.append(f"| {how} | {part or '**all**'} | {m['n']} | {m['recall@1']:.0%} ({m['recall@1 CI'][0]:.2f}-"
                         f"{m['recall@1 CI'][1]:.2f}) | {m['recall@5']:.0%} | {m['MRR']:.2f} |")
    return lines, out


def run(repeats: int = 1, level: str = "", endpoint=None) -> tuple[list[Run], dict]:
    tmp = Path(tempfile.mkdtemp(prefix="zen-rag-"))
    embedder = kaggle_embedder(endpoint)
    ws = Workspace(tmp / "ws")
    for name, text in DOCS.items():
        ws.put(name, text.encode(), by="user")
    handbook_pdf(ws.files / "handbook.pdf")
    ws.adopt("handbook.pdf", by="user")
    found, pages = {}, {}
    for how, index in (("keywords", SearchIndex(tmp / "keywords.db", None)),
                       ("hybrid", SearchIndex(tmp / "hybrid.db", embedder))):
        sync(ws, index)
        found[how], pages[how] = ranks(index), page_ranks(index)
    runs = [Run(f"document, {how}: {q[2]}", r == 1, f"{q[0]} -> {q[1]} at rank {r}")
            for how, rs in found.items() for q, r in zip(QUESTIONS, rs)]
    runs += [Run(f"page, {how}: {q[2]}", r == 1, f"{q[0]} -> page {q[1]} at rank {r}")
             for how, rs in pages.items() for q, r in zip(PAGE_QUESTIONS, rs)]
    doc_lines, doc_metrics = table(f"Finding the document ({len(DOCS)} documents, {len(QUESTIONS)} questions)", found, QUESTIONS)
    page_lines, page_metrics = table(f"Finding the page (a {len(PAGES)}-page PDF, {len(PAGE_QUESTIONS)} questions)",
                                     pages, PAGE_QUESTIONS)
    for line in doc_lines + page_lines:
        print(line, flush=True)
    return runs, {"embedding model": "EmbeddingGemma 2 (the notebook's search model)", "documents": doc_metrics,
                  "pages": page_metrics, "table": [*doc_lines, "", *page_lines]}
