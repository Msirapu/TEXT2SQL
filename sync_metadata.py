import os
import sys
from openai import OpenAI
from qdrant_client import QdrantClient
from qdrant_client import models
from fastembed import SparseTextEmbedding

# 1. Environment & Client Infrastructure Verification
AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT")
AZURE_OPENAI_API_KEY = os.getenv("AZURE_OPENAI_API_KEY2")
QDRANT_HOST = os.getenv("QDRANT_HOST", "localhost")
QDRANT_PORT = int(os.getenv("QDRANT_PORT", 6333))
COLLECTION_NAME = "payroll_metadata_anchors"

if not AZURE_OPENAI_ENDPOINT or not AZURE_OPENAI_API_KEY:
    print("❌ Critical Execution Error: Azure OpenAI environment variables are completely unassigned!")
    sys.exit(1)

print("🤖 Connecting to Azure OpenAI Embedding Engine...")
openai_client = OpenAI(
    base_url=AZURE_OPENAI_ENDPOINT,
    api_key=AZURE_OPENAI_API_KEY
)

print(f"📡 Attaching Qdrant Engine Connection Pool via {QDRANT_HOST}:{QDRANT_PORT}...")
qdrant_client = QdrantClient(host=QDRANT_HOST, port=QDRANT_PORT)

print("🔤 Warming up local BM25 Tokenizer Engine (FastEmbed)...")
sparse_embedding_model = SparseTextEmbedding(model_name="Qdrant/bm25")


# 2. Hard Collection Clean & Rebuild Matrix
def initialize_hybrid_collection():
    """Wipes out any legacy collections and forces a clean hybrid setup."""
    if qdrant_client.collection_exists(COLLECTION_NAME):
        print(f"🗑️ Stale collection layout detected for '{COLLECTION_NAME}'. Dropping collection...")
        qdrant_client.delete_collection(COLLECTION_NAME)
    
    print(f"🏗️ Building fresh multi-vector hybrid collection footprint: '{COLLECTION_NAME}'")
    qdrant_client.create_collection(
        collection_name=COLLECTION_NAME,
        # Channel A Configuration: Standard Dense Vector Layout
        vectors_config=models.VectorParams(
            size=1536, 
            distance=models.Distance.COSINE
        ),
        # Channel B Configuration: Sparse Keyword Vector Layout
        sparse_vectors_config={
            "text-sparse": models.SparseVectorParams(
                index=models.SparseIndexParams(on_disk=False)
            )
        }
    )
    print("✅ Collection structural registration completed successfully.")


# 3. Main Data Vectorization Loop Engine
def sync_metadata_pipeline():
    """Loops through your nested manifest dictionary, flattens metadata targets,

    encodes them into dense + sparse vectors, and ships them to Qdrant.
    """
    
    # =========================================================================
    # 🌟 MANIFEST is imported from metadata_sync_manifest.py
    # Edit that file to add your own tables, columns, and code translations.
    # After editing, re-run this script to rebuild the Qdrant collection.
    # =========================================================================
    from metadata_sync_manifest import METADATA_SYNC_MANIFEST

    # =========================================================================

    if not METADATA_SYNC_MANIFEST:
        print("⚠️ Ingestion Pipeline Halted: 'METADATA_SYNC_MANIFEST' is empty.")
        return

    print("🚀 Processing data compaction & vector generation...")
    
    points_batch = []
    current_point_id = 1  # Auto-incrementing unique identifier for Qdrant points

    # Loop Level 1: Traverse Tables
    for table_name, columns_dict in METADATA_SYNC_MANIFEST.items():
        table = table_name.upper().strip()
        
        # Loop Level 2: Traverse Columns inside the Table
        for col_name, col_meta in columns_dict.items():
            column = col_name.upper().strip()
            context_label = col_meta.get("context_label", "").strip()
            glossary = col_meta.get("glossary", {})

            # Scenario A: Column contains explicit code translations (Glossary items)
            if glossary:
                for literal_code, code_description in glossary.items():
                    literal = str(literal_code).strip()
                    description = str(code_description).strip()

                    # Compile detailed tracking text string for hybrid index tracking
                    text_to_index = (
                        f"Table: {table} | Column: {column} | "
                        f"Literal: {literal} | Description: {description} | "
                        f"Context: {context_label}"
                    )
                    
                    try:
                        # Channel A Inference: OpenAI Dense Floating Array
                        dense_response = openai_client.embeddings.create(
                            model="text-embedding-3-small",
                            input=[text_to_index]
                        )
                        dense_vector = dense_response.data[0].embedding

                        # Channel B Inference: Local BM25 Token Frequencies
                        sparse_generator = list(sparse_embedding_model.embed([text_to_index]))
                        sparse_raw_output = sparse_generator[0]
                        
                        point_payload = models.PointStruct(
                            id=current_point_id,
                            vector={
                                "": dense_vector,
                                "text-sparse": models.SparseVector(
                                    indices=sparse_raw_output.indices.tolist(),
                                    values=sparse_raw_output.values.tolist()
                                )
                            },
                            payload={
                                "target_table": table,
                                "target_column": column,
                                "db_literal": literal,
                                "resolved_description": description
                            }
                        )
                        points_batch.append(point_payload)
                        print(f"   ⚙️ Processed ID {current_point_id:04d} -> [{table}.{column}] Literal: '{literal}' -> '{description}'")
                        current_point_id += 1

                    except Exception as ex:
                        print(f"❌ Error indexing literal '{literal}' in {table}.{column}: {ex}")
                        continue

            # Scenario B: Column does not use standard encoded mapping codes, but contains text descriptions
            else:
                text_to_index = f"Table: {table} | Column: {column} | Description: {context_label}"
                
                try:
                    dense_response = openai_client.embeddings.create(
                        model="text-embedding-3-small",
                        input=[text_to_index]
                    )
                    dense_vector = dense_response.data[0].embedding

                    sparse_generator = list(sparse_embedding_model.embed([text_to_index]))
                    sparse_raw_output = sparse_generator[0]
                    
                    point_payload = models.PointStruct(
                        id=current_point_id,
                        vector={
                            "": dense_vector,
                            "text-sparse": models.SparseVector(
                                indices=sparse_raw_output.indices.tolist(),
                                values=sparse_raw_output.values.tolist()
                            )
                        },
                        payload={
                            "target_table": table,
                            "target_column": column,
                            "db_literal": "", # Blank literal identifier
                            "resolved_description": context_label
                        }
                    )
                    points_batch.append(point_payload)
                    print(f"   ⚙️ Processed ID {current_point_id:04d} -> [{table}.{column}] Static Description Context")
                    current_point_id += 1

                except Exception as ex:
                    print(f"❌ Error indexing standard context for {table}.{column}: {ex}")
                    continue

    # Final execution gate inside batch ingestion sequence
    if points_batch:
        print(f"\n📦 Transporting {len(points_batch)} flattened dual-vector configurations to Qdrant...")
        qdrant_client.upsert(
            collection_name=COLLECTION_NAME,
            points=points_batch
        )
        print("✨ Qdrant DB successfully synchronized! Everything is ready to support hybrid lookups.")
    else:
        print("⚠️ Pipeline Execution Closed: No valid point vectors were extracted.")


if __name__ == "__main__":
    print("====================================================================")
    print("⚡ ENTERPRISE HYBRID METADATA INITIALIZATION PIPELINE")
    print("====================================================================")
    initialize_hybrid_collection()
    sync_metadata_pipeline()
