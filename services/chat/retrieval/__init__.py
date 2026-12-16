"""Retrieval (B20): find the chunks of a tenant's knowledge that answer a question.

    from retrieval.search import search

    result = search(tenant_id, masked_question)
    result.relevant      # False = nothing relevant enough: say so, do not guess
    result.chunks        # best first: text, url, page_number, scores

Decision: docs/decisions/0020-retrieval.md
"""
