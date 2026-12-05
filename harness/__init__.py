# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Zen-harness v2: one agent on one self-hosted model, with retrieval, a Python sandbox and the web.

    model/    the one model endpoint (Qwen 4 + EmbeddingGemma on Kaggle) through the OpenAI SDK
    agents/   the agent (LangGraph), context engineering, the permission layer, output validation
    tools/    the tools, the sandbox, the workspace
    rag/      chunking, embeddings, hybrid search (BM25 + vectors, reciprocal rank fusion)
    store/    chats, messages, traces (SQLite)
    api/      FastAPI routes and the event stream the page reads

The design and the measurements behind it: ../zen-v2/ (04-lean-plan.md, 05-limits-tools-thinking.md, 07).
"""
