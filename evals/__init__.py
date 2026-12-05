# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Evals on the real model: python -m evals.run protocol|analysis|rag [--repeats N]

    protocol   main's decisions with v2's real prompt and tool specs - one model call per case, graded by code
    analysis   the worker end to end on six analyses with truths built into seeded data
    rag        retrieval: recall@1, recall@5 and MRR on a labelled question set, keywords alone vs hybrid
Every rate comes with its 95% Wilson interval; reports land in evals/results/.
"""
