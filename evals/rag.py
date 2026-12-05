# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Retrieval eval: does search_knowledge find the right document?

A fixed corpus of twelve short policy documents and 24 labelled questions - half asked in the documents' own words,
half paraphrased (no shared key word), which is where search by meaning earns its place. Each question has one right
document. The same index is searched two ways: keywords alone (BM25) and hybrid (BM25 + EmbeddingGemma vectors,
fused by reciprocal rank fusion). Metrics: recall@1, recall@5 and mean reciprocal rank (MRR).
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
K = 5


def ranks(index: SearchIndex) -> list[int | None]:
    """For each question, the rank (1 = first) of the right document among the documents returned, or None."""
    out = []
    for question, right, _ in QUESTIONS:
        hits, _ = index.search(question, (DOCUMENT,), 20)
        order = list(dict.fromkeys(h.ref for h in hits))
        out.append(order.index(right) + 1 if right in order else None)
    return out


def metrics(rs: list[int | None], subset=None) -> dict:
    picked = [r for r, q in zip(rs, QUESTIONS) if subset is None or q[2] == subset]
    n = len(picked)
    at1, at5 = sum(r == 1 for r in picked if r), sum(r <= K for r in picked if r)
    return {"n": n, "recall@1": at1 / n, "recall@5": at5 / n, "MRR": sum(1 / r for r in picked if r) / n,
            "recall@1 CI": [round(x, 2) for x in wilson(at1, n)]}


def run(repeats: int = 1, level: str = "", endpoint=None) -> tuple[list[Run], dict]:
    tmp = Path(tempfile.mkdtemp(prefix="zen-rag-"))
    ws = Workspace(tmp / "ws")
    for name, text in DOCS.items():
        ws.put(name, text.encode(), by="user")
    keyword = SearchIndex(tmp / "keywords.db", None)
    hybrid = SearchIndex(tmp / "hybrid.db", kaggle_embedder(endpoint))
    sync(ws, keyword)
    sync(ws, hybrid)
    result = {"keywords": ranks(keyword), "hybrid": ranks(hybrid)}
    runs = [Run(f"{how}: {q[2]}", r == 1, f"{q[0]} -> rank {r}") for how, rs in result.items()
            for q, r in zip(QUESTIONS, rs)]
    table = {how: {"all": metrics(rs), "same words": metrics(rs, "same words"), "paraphrased": metrics(rs, "paraphrased")}
             for how, rs in result.items()}
    for how, parts in table.items():
        for part, m in parts.items():
            print(f"{how:9} {part:12} recall@1 {m['recall@1']:.2f}  recall@5 {m['recall@5']:.2f}  MRR {m['MRR']:.2f}",
                  flush=True)
    return runs, {"embedding model": "EmbeddingGemma 2 (Kaggle)", "questions": len(QUESTIONS), "metrics": table}
