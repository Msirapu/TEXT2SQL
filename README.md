# Text2SQL — Enterprise Natural Language to Oracle SQL Gateway

A production-grade Text-to-SQL pipeline that converts natural language questions into executable Oracle SQL queries. Built on a dual-track RAG architecture combining a structured schema index with hybrid semantic search, backed by a self-healing execution loop that autonomously repairs failed queries.

Deployed entirely on a single **Azure VM** with Oracle XE, Qdrant (Docker), and FastAPI running together.

---

## How It Works — Pipeline Overview

A user sends a plain English question to the FastAPI `/query` endpoint. The request travels through 5 sequential phases before returning rows from the database.

```
User Question
      │
      ▼
┌─────────────────────────────┐
│  Phase 1: Guardrails        │  Intent classification + query cleaning
│  (GPT-4.1-mini)             │  Routes: SQL_RETRIEVAL / METADATA_DISCOVERY / CHITCHAT
└─────────────┬───────────────┘
              │
              ▼
┌─────────────────────────────────────────────────────────┐
│  Phase 2: Parallel Dual-Track Retrieval                 │
│                                                         │
│  Track A (Cosmos DB)         Track B (Qdrant)           │
│  ─────────────────           ──────────────────         │
│  Pull full schema index  │   Hybrid Search:             │
│  GPT prunes to only      │   • Dense vector (OpenAI     │
│  relevant tables         │     text-embedding-3-small)  │
│                          │   • Sparse BM25 (FastEmbed)  │
│                          │   • RRF Fusion               │
│                          │   • Cross-Encoder Reranker   │
│  → Pruned schema         │   → Semantic anchors         │
│    (table + columns)     │   (literal code translations)│
└─────────────┬────────────────────────┬──────────────────┘
              │                        │
              └──────────┬─────────────┘
                         ▼
┌─────────────────────────────────────────────────────────┐
│  Phase 2.5: Combined Context Reranking                  │
│                                                         │
│  Track A tables + Track B anchors are converted into    │
│  text strings and scored together against the user      │
│  query using the Cross-Encoder (ms-marco-MiniLM-L-6-v2) │
│  Results below -4.0 threshold are discarded.            │
│  → Reranked schema + reranked anchors                   │
└─────────────┬───────────────────────────────────────────┘
              ▼
┌─────────────────────────────┐
│  Phase 3: Context           │  GPT compresses reranked schema + anchors
│  Optimization               │  into a lean, precise prompt blueprint
│  (GPT-4.1-mini)             │
└─────────────┬───────────────┘
              ▼
┌─────────────────────────────┐
│  Phase 4: SQL Generation    │  GPT generates Oracle SQL
│  (GPT-4.1-mini)             │  from the optimized context
└─────────────┬───────────────┘
              ▼
┌─────────────────────────────────────────────────────────┐
│  Phase 5: Self-Healing Execution Loop (max 4 attempts)  │
│                                                         │
│  For each attempt:                                      │
│  1. AST Security Check — blocks DROP/DELETE/UPDATE etc  │
│     and enforces table allowlist via sqlglot            │
│  2. Execute SQL against Oracle XE                       │
│  3. If 0 rows → Reflection Repair (SEMANTIC_EMPTY_SET)  │
│  4. If rows returned → Semantic Critic audit            │
│     (GPT checks logic, joins, WHERE filters)            │
│  5. If critic rejects → Reflection Repair              │
│     (SEMANTIC_LOGIC_FLAW)                               │
│  6. If Oracle error → Reflection Repair                 │
│     (SYNTAX_COMPILER_ERROR)                             │
│  On each repair, full SQL history is passed so the      │
│  model never regenerates a previously failed query.     │
└─────────────┬───────────────────────────────────────────┘
              ▼
     Final SQL + Rows + Full Audit Trail
```

---

## Architecture — The Two Tracks Explained

### Track A — Page Index (Cosmos DB)

The schema of your Oracle database is extracted using Oracle's `DBMS_METADATA` utility and parsed by `generate_page_index.py` into a structured JSON file (`page_index.json`). This file contains every table and its columns. It is uploaded to **Azure Cosmos DB** via `upload_to_cosmos.py` as a single document.

At query time, the full table list is fetched from Cosmos DB and GPT selects only the tables relevant to the user's question — discarding everything else before building the prompt.

### Track B — Hybrid Semantic Search (Qdrant)

The second track solves a different problem: **implicit literal values**. When a user asks *"Who works in the Paint Shop?"*, your database doesn't store `"Paint Shop"` — it stores a department code like `1111`. A schema alone can't bridge that gap.

`sync_metadata.py` reads a hand-curated `METADATA_SYNC_MANIFEST` dictionary containing every meaningful code and its human-readable meaning. For each entry it generates:
- A **dense vector** via `text-embedding-3-small` (semantic understanding)
- A **sparse BM25 vector** via FastEmbed (keyword matching)

Both vectors are stored in Qdrant as a hybrid collection.

At query time, `metadata_search_resolver.py` runs the user's query through the same dual-vector search, fuses results with **Reciprocal Rank Fusion (RRF)**, then reranks the top candidates using a **Cross-Encoder** (`ms-marco-MiniLM-L-6-v2`). The resulting "semantic anchors" (e.g. `DEPARTMENT_CODE = '1111' means Paint Shop`) are returned as a clean, ranked list.

### Phase 2.5 — Combined Context Reranking

After both tracks complete, their outputs are merged and reranked **together** before anything reaches the context compression step. Track A's pruned tables and Track B's semantic anchors are each serialised into descriptive text strings and scored simultaneously against the user query using the same Cross-Encoder model. This second reranking pass ensures that only the most query-relevant tables and anchors survive into the prompt — discarding anything that passed early filters but is not truly relevant to the specific question asked. A safety fallback preserves the original outputs if the reranker discards everything.

---

## Project Structure

```
text2sql/
│
├── main.py                    # FastAPI app — main orchestration pipeline
├── metadata_search_resolver.py # Qdrant hybrid search + reranking at query time
├── sync_metadata.py            # One-time script: builds Qdrant hybrid collection
├── generate_page_index.py      # One-time script: parses Oracle DDL → page_index.json
├── upload_to_cosmos.py         # One-time script: pushes page_index.json to Cosmos DB
├── metadata_sync_manifest.py   # Your curated code-to-meaning dictionary (see below)
├── table_metadata.txt          # Shell command to export Oracle DDL via DBMS_METADATA
├── evaluate_ragas.py           # RAGAS evaluation script — runs all four metrics
└── ragas_test_dataset.json     # 15 test questions with ground truth for evaluation
```

---

## Tech Stack

| Component | Technology |
|---|---|
| API Framework | FastAPI |
| LLM | Azure AI Foundry — `gpt-4.1-mini` (via OpenAI Python SDK) |
| Embeddings | Azure AI Foundry — `text-embedding-3-small` (via OpenAI Python SDK) |
| Sparse Search | FastEmbed BM25 (`Qdrant/bm25`) |
| Reranker | FastEmbed Cross-Encoder (`Xenova/ms-marco-MiniLM-L-6-v2`) |
| Vector Database | Qdrant (Docker) |
| Schema Store | Azure Cosmos DB |
| Target Database | Oracle XE |
| SQL Parser / Security | sqlglot |
| Infrastructure | Azure VM (single instance) |

---

## Setup Guide

### Prerequisites

- Azure VM (Ubuntu recommended)
- Oracle XE installed and running
- Docker installed (for Qdrant)
- Python 3.10+
- Azure AI Foundry deployments for `gpt-4.1-mini` and `text-embedding-3-small`
- Azure Cosmos DB instance with a database and container created

### 1. Clone the Repository

```bash
git clone https://github.com/your-username/text2sql.git
cd text2sql
```

### 2. Install Dependencies

```bash
pip install fastapi uvicorn openai azure-cosmos oracledb sqlglot qdrant-client fastembed
```

### 3. Configure Environment Variables

Create a `.env` file or export these in your shell. **Never hardcode credentials in source files.**

```bash
# Azure AI Foundry — GPT-4.1-mini (used in main.py and metadata_search_resolver.py)
export AZURE_OPENAI_ENDPOINT="https://your-foundry-endpoint.openai.azure.com/"
export AZURE_OPENAI_API_KEY="your-gpt-key-here"

# Azure AI Foundry — text-embedding-3-small (used in sync_metadata.py only)
export AZURE_OPENAI_API_KEY2="your-embedding-key-here"

# Azure Cosmos DB
export COSMOS_ENDPOINT="https://your-cosmos-account.documents.azure.com:443/"
export COSMOS_KEY="your-cosmos-key-here"

# Oracle XE
export ORACLE_USER="your_schema_user"
export ORACLE_PASSWORD="your_password"
export ORACLE_DSN="localhost:1521/XE"

# Qdrant (default: localhost, change if remote)
export QDRANT_HOST="localhost"
```

### 4. Start Qdrant via Docker

```bash
docker run -d -p 6333:6333 qdrant/qdrant
```

### 5. Export Your Oracle Schema

Use the command in `table_metadata.txt` to export your Oracle DDL:

```bash
docker exec -it your-oracle-container bash -c "sqlplus -s SYSTEM/YOUR_PASSWORD@//localhost:1521/XE <<EOF
SET LONG 200000
SET PAGESIZE 0
SET LINESIZE 1000
SET FEEDBACK OFF
SET HEAD OFF
SET ECHO OFF

EXEC DBMS_METADATA.SET_TRANSFORM_PARAM(DBMS_METADATA.SESSION_TRANSFORM, 'STORAGE', FALSE);
EXEC DBMS_METADATA.SET_TRANSFORM_PARAM(DBMS_METADATA.SESSION_TRANSFORM, 'TABLESPACE', FALSE);
EXEC DBMS_METADATA.SET_TRANSFORM_PARAM(DBMS_METADATA.SESSION_TRANSFORM, 'SEGMENT_ATTRIBUTES', FALSE);

SELECT DBMS_METADATA.GET_DDL('TABLE', table_name, 'YOUR_SCHEMA_NAME')
FROM all_tables
WHERE owner = 'YOUR_SCHEMA_NAME';

EXIT;
EOF" > clean_database_schema.sql
```

> **Oracle XE Note:** Oracle XE ships with a Container Database (CDB) architecture containing two databases: `CDB$ROOT` (the root container) and `XEPDB1` (the pluggable database). If you create your tables inside `XEPDB1` but connect at the CDB level, your tables will not be visible and queries will fail. To avoid this, either connect directly to `XEPDB1` by changing your DSN to `localhost:1521/XEPDB1`, or use the session-level bridge already present in `main.py` (`ALTER SESSION SET CONTAINER = CDB$ROOT`) if your tables live in the root container. Check which container holds your tables by running `SELECT owner, table_name, con_id FROM cdb_tables WHERE owner = 'YOUR_SCHEMA_NAME';` inside SQL*Plus.

### 6. Generate the Page Index

```bash
python generate_page_index.py
```

This reads `clean_database_schema.sql` and outputs `page_index.json`.

### 7. Upload Page Index to Cosmos DB

Open `upload_to_cosmos.py` and ensure `ENDPOINT`, `KEY`, `DATABASE_NAME`, and `CONTAINER_NAME` are read from environment variables (not hardcoded), then run:

```bash
python upload_to_cosmos.py
```

### 8. Prepare Your Metadata Sync Manifest

Create a file called `metadata_sync_manifest.py` and populate it with your database's coded values and their human-readable meanings. This is what allows the system to translate natural language phrases like *"Paint Shop"* or *"JIT allowance"* into the exact codes stored in your database.

Follow this format:

```python
METADATA_SYNC_MANIFEST = {
    "YOUR_TABLE_NAME": {
        "YOUR_COLUMN_NAME": {
            "context_label": "Plain English description of what this column represents",
            "glossary": {
                "CODE_VALUE": "What that code means in plain English",
                "A":  "Active employee",
                "I":  "Inactive employee",
            }
        },
        "ANOTHER_COLUMN_WITH_NO_CODES": {
            "context_label": "Describe what this column stores — no glossary needed",
            "glossary": {}
        }
    },
    "ANOTHER_TABLE": {
        "STATUS_CODE": {
            "context_label": "Record status indicator",
            "glossary": {
                "Y": "Yes / Enabled",
                "N": "No / Disabled"
            }
        }
    }
}
```

The more accurately you describe your columns and codes here, the better the system will resolve natural language into correct SQL `WHERE` clauses.

### 9. Build the Qdrant Vector Collection

Import your manifest into `sync_metadata.py` and run:

```bash
python sync_metadata.py
```

This drops any existing collection, recreates it with dual dense + sparse vector channels, and uploads all your metadata anchors.

### 10. Start the API

```bash
python main.py
```

The server starts on `http://0.0.0.0:8000`.

---

## API Usage

**Endpoint:** `POST /query`

**Request:**
```json
{
  "user_input": "Who works in the Paint Shop?"
}
```

**Response:**
```json
{
  "status": "success",
  "pipeline_summary": {
    "detected_intent": "SQL_RETRIEVAL",
    "rephrased_query": "List all employees working in the Paint Shop department",
    "tables_selected": ["EMPLOYEE_MASTER", "DEPARTMENT_MASTER"],
    "injected_semantic_anchors": [
      {
        "table": "DEPARTMENT_MASTER",
        "column": "DEPARTMENT_CODE",
        "literal": "1111",
        "meaning": "PAINT SHOP",
        "confidence": 4.812
      }
    ]
  },
  "database_execution": {
    "executable_syntax": "SELECT e.EMPLOYEE_NAME FROM EMPLOYEE_MASTER e JOIN DEPARTMENT_MASTER d ON e.DEPT_CODE = d.DEPARTMENT_CODE WHERE d.DEPARTMENT_CODE = '1111'",
    "returned_rows_count": 23,
    "payload": [...]
  },
  "audit_trail": {
    "Phase_1_Guardrails": { "success": true, "latency_ms": 412.3, ... },
    "Phase_2_Parallel_Retrieval": { "success": true, "latency_ms": 891.7, ... },
    ...
  }
}
```

---

## Security

- **AST-level SQL validation** via `sqlglot` — every generated query is parsed before execution. Any DDL or DML mutation statement (`DROP`, `DELETE`, `UPDATE`, `INSERT`, `TRUNCATE`, `ALTER`, `CREATE`) is blocked outright.
- **Table allowlist enforcement** — the AST traversal verifies that every table referenced in the generated SQL was explicitly selected by the schema pruning step. Queries touching unlisted tables are rejected.
- **Self-healing loop history** — the reflection repair engine receives the full history of all previously attempted SQL statements, preventing the model from regenerating the same failed query.

---

## Audit Trail

Every request returns a full `audit_trail` object. Each pipeline phase is recorded with:
- `success` — whether the phase completed without error
- `latency_ms` — wall-clock time for that phase
- `error_summary` — error detail if the phase failed
- `artifacts` — key outputs (generated SQL, row counts, pruned tables, etc.)

This makes it straightforward to pinpoint exactly which phase failed and why.

---

## Environment Variables Reference

| Variable | Used In | Purpose |
|---|---|---|
| `AZURE_OPENAI_ENDPOINT` | `main.py`, `metadata_search_resolver.py`, `sync_metadata.py` | Azure AI Foundry endpoint URL |
| `AZURE_OPENAI_API_KEY` | `main.py` | API key for GPT-4.1-mini |
| `AZURE_OPENAI_API_KEY2` | `metadata_search_resolver.py`, `sync_metadata.py` | API key for text-embedding-3-small |
| `COSMOS_ENDPOINT` | `main.py` | Cosmos DB account URL |
| `COSMOS_KEY` | `main.py` | Cosmos DB access key |
| `ORACLE_USER` | `main.py` | Oracle DB username |
| `ORACLE_PASSWORD` | `main.py` | Oracle DB password |
| `ORACLE_DSN` | `main.py` | Oracle connection string (host:port/service) |
| `QDRANT_HOST` | `metadata_search_resolver.py`, `sync_metadata.py` | Qdrant host (default: localhost) |

---

## Evaluation — RAGAS

Once your system is set up and running, the next step is to evaluate how well the RAG pipeline is performing. This project uses **RAGAS** (Retrieval-Augmented Generation Assessment System), an open-source evaluation framework designed specifically for RAG pipelines. RAGAS uses an LLM as a judge — meaning it does not require human annotations to score the system. It evaluates both the retrieval layer (what context was pulled in) and the generation layer (what SQL was produced from that context).

Two files are provided for this:

- `ragas_test_dataset.json` — 15 pre-built test questions with ground truth answers, covering departments, allowances, payroll codes, and employee filters from the HR/payroll domain. **Replace or extend these with questions specific to your own database and business domain for more meaningful results.**
- `evaluate_ragas.py` — the evaluation script that calls your live API, collects outputs, and runs all four RAGAS metrics.

### What RAGAS Measures

RAGAS evaluates four dimensions of your pipeline. All scores range from **0.0 to 1.0** where higher is better.

**1. Faithfulness** — *Does the generated SQL stay within the retrieved context?*

Faithfulness measures whether every element of the generated SQL (tables, columns, filter values) can be directly traced back to what was retrieved from Cosmos DB (Track A) and Qdrant (Track B). A low score means the model is hallucinating schema elements — generating column names or tables that were never in the retrieved context.

```
Score = Claims in SQL supported by context / Total claims in SQL
```

**2. Answer Relevancy** — *Does the generated SQL actually answer the user's question?*

Answer Relevancy measures how well the SQL addresses the original natural language question. A low score means the SQL is syntactically valid but answers the wrong question — for example, returning all employees instead of filtering to a specific department.

```
Score = Embedding similarity between original question and questions
        that the generated SQL answer would address
```

**3. Context Precision** — *Was the retrieved context focused and clean?*

Context Precision measures whether the tables and semantic anchors that were retrieved are genuinely relevant to answering the question — penalising noise. A low score means irrelevant tables or misleading literal mappings are polluting the prompt, which can cause the LLM to generate incorrect SQL.

```
Score = Proportion of retrieved context items that are relevant
        to answering the question, weighted by rank
```

**4. Context Recall** — *Was everything needed actually retrieved?*

Context Recall measures whether the retrieved context covers all the information required to answer the question correctly. A low score means the system is missing critical tables or literal code mappings — for example, failing to retrieve the department code translation that maps "Paint Shop" to `'1111'`.

```
Score = Ground truth statements that can be attributed to retrieved context
        / Total ground truth statements
```

### Industry Standard Thresholds

These thresholds are widely used across production RAG systems and academic benchmarks:

| Score Range | Status | What It Means |
|---|---|---|
| **>= 0.90** | GOOD | System is performing well. Safe to deploy and monitor in production. |
| **0.80 – 0.89** | ACCEPTABLE | Functional system with room to improve. Review weaker metrics before production. |
| **0.70 – 0.79** | NEEDS WORK | Performance gaps exist. Investigate and tune the relevant pipeline component. |
| **< 0.70** | CRITICAL | System requires immediate attention. Do not deploy until resolved. |

As a reference point, well-tuned production RAG systems across domains commonly achieve Context Precision and Context Recall above 0.90, Faithfulness above 0.90, and Answer Relevancy in the 0.85–0.92 range.

### What To Do Based On Your Scores

**Low Faithfulness (< 0.80)**
The SQL generation step in Phase 4 is referencing schema elements not present in the retrieved context — this is hallucination. Review the Phase 3 context compression output to confirm the schema blueprint being passed to Phase 4 is complete. Tighten the Phase 4 system prompt to strictly forbid generating columns or tables not present in the provided schema.

**Low Answer Relevancy (< 0.80)**
The generated SQL does not address the user's actual question. Check Phase 1 — the intent may be misclassified as `METADATA_DISCOVERY` when it should be `SQL_RETRIEVAL`, or the query cleaning step may be stripping important filter terms. Review the cleaned query in the audit trail to confirm it preserves the intent.

**Low Context Precision (< 0.80)**
Too many irrelevant tables or semantic anchors are being retrieved and injected into the prompt, causing the LLM to produce incorrect SQL. To fix this: make the GPT pruning prompt in Phase 2 Track A more restrictive; lower the `match_limit` in `metadata_search_resolver.py`; or raise the Phase 2.5 reranker discard threshold above `-4.0`.

**Low Context Recall (< 0.80)**
The pipeline is failing to retrieve tables or literal code mappings that are necessary to answer the question. To fix this: expand your `METADATA_SYNC_MANIFEST` with more glossary entries for columns that use coded values; check that all relevant tables exist in `page_index.json` and have been uploaded to Cosmos DB; verify that `sync_metadata.py` was re-run after any manifest changes.

### Running the Evaluation

**Step 1 — Install RAGAS dependencies**

```bash
pip install ragas datasets langchain-openai
```

**Step 2 — Start your Text2SQL API server**

```bash
python main.py
```

**Step 3 — Confirm your environment variables are set** (same ones used by the main application — `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_API_KEY` are required by the RAGAS judge LLM)

**Step 4 — Review the test dataset**

Open `ragas_test_dataset.json`. Each entry has a `question` and a `ground_truth`. The ground truth describes what the correct SQL should retrieve in plain English — RAGAS uses this to evaluate Context Recall and Context Precision. The 15 questions provided cover the HR/payroll domain. **Add or replace questions to reflect your actual business queries for more meaningful evaluation results.**

**Step 5 — Run the evaluation script**

```bash
python evaluate_ragas.py
```

The script will call your live API once per test question, collect the generated SQL and retrieved context from the response, then run all four RAGAS metrics. This process uses your Azure OpenAI models as the judge and may take 3–10 minutes depending on the number of questions.

**Step 6 — Read the output**

Scores are printed to the console with threshold status for each metric, along with targeted guidance on what to fix if a metric falls below threshold. Full numeric results are also saved to `ragas_results.json` for record-keeping.

**What the evaluation script collects from your API response:**

| RAGAS Field | Source in API Response |
|---|---|
| `question` | The original test question from `ragas_test_dataset.json` |
| `answer` | `database_execution.executable_syntax` (the generated SQL) |
| `contexts` | `pipeline_summary.tables_selected` + `pipeline_summary.injected_semantic_anchors` |
| `ground_truth` | The expected answer description from `ragas_test_dataset.json` |

---

## License

MIT License. See `LICENSE` for details.
