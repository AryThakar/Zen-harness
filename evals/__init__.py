# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Evals on the real model: python -m evals.run decisions|analysis|rag|rag_answers|speed|all [--repeats N]

    decisions    one hard moment of a turn, sent as the app sends it - one model call, its decision graded by code
    analysis     the whole agent on six analyses, each with its truth built into seeded data
    rag          retrieval: the right document and the right PDF page - recall@1, recall@5, MRR - keywords vs hybrid
    rag_answers  the whole agent answering over documents: cited, "not there", injected orders, a pinned file
    speed        the slot's speed as the prompt grows: reading, the first token, writing
Every pass rate comes with its 95% Wilson interval; reports land in evals/results/, tagged with the prompt version.
"""
