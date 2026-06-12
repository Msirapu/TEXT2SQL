import os
from openai import OpenAI
from qdrant_client import QdrantClient
from qdrant_client import models
# 🌟 Import FastEmbed engines for BM25 and Reranking
from fastembed import SparseTextEmbedding, TextEmbedding

# Initialize local light-weight generators
# "bm25" generates sparse token-frequency vectors natively
sparse_embedding_model = SparseTextEmbedding(model_name="Qdrant/bm25")

openai_client = OpenAI(
    base_url=os.getenv("AZURE_OPENAI_ENDPOINT"),
    api_key=os.getenv("AZURE_OPENAI_API_KEY2")
)
qdrant_client = QdrantClient(host=os.getenv("QDRANT_HOST", "localhost"), port=6333)
COLLECTION_NAME = "payroll_metadata_anchors"


def resolve_semantic_filters(user_natural_query: str, match_limit: int = 4) -> list:
    """
    Executes a Hybrid (Dense + BM25) search against Qdrant, merges the results,
    and passes them through a Cross-Encoder Reranker.
    """
    # 1. Generate Dense Vector (Concept Search) via OpenAI
    dense_response = openai_client.embeddings.create(
        model="text-embedding-3-small",
        input=[user_natural_query]
    )
    dense_vector = dense_response.data[0].embedding

    # 2. Generate Sparse Vector (Keyword Search) via local BM25
    # fastembed outputs a generator; we grab the first result
    sparse_vector_raw = list(sparse_embedding_model.embed([user_natural_query]))[0]
    
    # Format for Qdrant payload consumption
    sparse_vector = models.SparseVector(
        indices=sparse_vector_raw.indices.tolist(),
        values=sparse_vector_raw.values.tolist()
    )

    # 3. Execute Hybrid Search using Qdrant Prefetch API
    # We pull a wider pool (e.g., top 12) so the reranker has room to sort out the absolute best options
    hybrid_pool = qdrant_client.query_points(
        collection_name=COLLECTION_NAME,
        prefetch=[
            # Channel A: Semantic Search
            models.Prefetch(query=dense_vector, using="", limit=12),
            # Channel B: Exact Keyword Search
            models.Prefetch(query=sparse_vector, using="text-sparse", limit=12)
        ],
        # RRF (Reciprocal Rank Fusion) blends the score lists seamlessly together
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        limit=12
    )

    if not hybrid_pool.points:
        return []

    # 4. Extract candidates for Reranking
    candidates = []
    for point in hybrid_pool.points:
        p = point.payload
        # Build a comprehensive context string for the reranker to look at
        context_string = f"Table: {p['target_table']} | Column: {p['target_column']} | Literal: {p['db_literal']} | Description: {p['resolved_description']}"
        candidates.append({
            "context_string": context_string,
            "payload": p,
            "initial_score": point.score
        })

    # 5. Execute Local Cross-Encoder Reranking
    # A cross-encoder analyzes the query and document simultaneously, providing extreme accuracy
    from fastembed import LateInteractionTextEmbedding
    # Using the standard highly optimized BGE reranker
    from fastembed.rerank.cross_encoder import TextCrossEncoder
    reranker = TextCrossEncoder(model_name="Xenova/ms-marco-MiniLM-L-6-v2")
    
    # Format strings for the scoring mechanism
    documents_to_score = [c["context_string"] for c in candidates]
    rerank_scores = list(reranker.rerank(user_natural_query, documents_to_score))

    # Bind the fresh high-fidelity scores back to our candidate dictionaries
    for idx, score in enumerate(rerank_scores):
        candidates[idx]["rerank_score"] = float(score)

    # Sort items descending based on what the reranker thinks is actually relevant
    candidates.sort(key=lambda x: x["rerank_score"], reverse=True)

    # 6. Build final payload limited to user requested match limit
    resolved_anchors = []
    for c in candidates[:match_limit]:
        # Filter out absolute junk results that survive fusion
        if c["rerank_score"] < -4.0: # Standard BGE lower boundary cutoff threshold
            continue
            
        p = c["payload"]
        resolved_anchors.append({
            "table": p["target_table"],
            "column": p["target_column"],
            "literal": p["db_literal"],
            "meaning": p["resolved_description"],
            "confidence": round(c["rerank_score"], 3) # Note: Cross encoder scores can be logistical logit limits
        })
    
    return resolved_anchors


if __name__ == "__main__":
    test_queries = [
        "Find workers getting JIT allowances",
        "Who works in the Paint Shop?",
        "List all single employees with home loans deducted"
    ]
    
    for q in test_queries:
        print(f"\n💬 Natural Query: '{q}'")
        matches = resolve_semantic_filters(q)
        for m in matches:
            print(f"    🎯 Match -> Table: {m['table']} | Col: {m['column']} | Value: {m['literal']} ({m['meaning']}) [Rerank Score: {m['confidence']}]")
