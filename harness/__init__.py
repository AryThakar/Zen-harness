# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Zen-harness v2: two agents on one self-hosted model, joined by a task protocol.

    model/    the one model endpoint (Qwen 4 + EmbeddingGemma on Kaggle) through the OpenAI SDK
    agents/   main and the background worker (LangGraph), the task protocol, context, validation
    tools/    the 13 tools (+ 2 for the worker), the permission layer, the sandbox, the workspace
    rag/      chunking, embeddings, hybrid search (BM25 + vectors, reciprocal rank fusion)
    store/    chats, task records, traces (SQLite)
    api/      FastAPI routes and the event stream the page reads

The design and the measurements behind it: ../zen-v2/ (04-lean-plan.md, 05-limits-tools-thinking.md).
"""
