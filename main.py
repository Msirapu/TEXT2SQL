import os
import json
import datetime
import traceback
import time
from concurrent.futures import ThreadPoolExecutor
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from openai import OpenAI
from azure.cosmos import CosmosClient
import oracledb
import sqlglot
from sqlglot import exp

# 🌟 IMPORT: Vector search resolver module
from metadata_search_resolver import resolve_semantic_filters

# 🌟 IMPORT: Cross-Encoder Reranker for Phase 2.5 combined context reranking
from fastembed.rerank.cross_encoder import TextCrossEncoder

# Initialize reranker once at startup — expensive to load per-request
print("🔁 Warming up Cross-Encoder Reranker for combined context ranking...")
combined_reranker = TextCrossEncoder(model_name="Xenova/ms-marco-MiniLM-L-6-v2")
print("✅ Cross-Encoder Reranker ready.")

app = FastAPI(title="Text-to-SQL Enterprise Gateway with Audit Trace")

# 1. Initialize OpenAI Gateway Client
client = OpenAI(
    base_url=os.getenv("AZURE_OPENAI_ENDPOINT"),
    api_key=os.getenv("AZURE_OPENAI_API_KEY")
)

# 2. Attach Cosmos Clients
try:
    cosmos_client = CosmosClient(os.getenv("COSMOS_ENDPOINT"), credential=os.getenv("COSMOS_KEY"))
    database = cosmos_client.get_database_client("text2sqldb")
    container = database.get_container_client("HR")
    print("✅ Cosmos DB Clients attached")
except Exception as e:
    print(f"❌ Cosmos DB initialization failed: {e}")

# 3. Initialize Oracle XE Connection Pool
ORACLE_USER = os.getenv("ORACLE_USER", "system")
ORACLE_PASSWORD = os.getenv("ORACLE_PASSWORD", "greavesoracle")
ORACLE_DSN = os.getenv("ORACLE_DSN", "localhost:1521/XE")

def init_oracle_session(connection, requested_tag):
    with connection.cursor() as cursor:
        cursor.execute("ALTER SESSION SET CONTAINER = CDB$ROOT")
        print("⚓ Connection Pool context pinned safely to CDB$ROOT")

try:
    pool = oracledb.create_pool(
        user=ORACLE_USER,
        password=ORACLE_PASSWORD,
        dsn=ORACLE_DSN,
        min=1,
        max=5,
        increment=1,
        session_callback=init_oracle_session
    )
    print("✅ Oracle XE Connection Pool established successfully")
except Exception as e:
    print(f"❌ Oracle XE Connection failed: {e}")
    pool = None

class QueryRequest(BaseModel):
    user_input: str

class ProcessedQuery(BaseModel):
    intent: str
    cleaned_query: str

class AuditTrail:
    """Manages system execution state metrics to pinpoint data-loss or processing bugs."""
    def __init__(self):
        self.traces = {}
        self.start_times = {}

    def start_phase(self, phase_name: str):
        self.start_times[phase_name] = time.perf_counter()

    def log_phase(self, phase_name: str, payload: dict, success: bool = True, error: str = None):
        duration = time.perf_counter() - self.start_times.get(phase_name, time.perf_counter())
        self.traces[phase_name] = {
            "success": success,
            "latency_ms": round(duration * 1000, 2),
            "error_summary": error,
            "artifacts": payload
        }

# --- PHASE 1: GUARDRAILS ---
def phase_1_guardrail_filters(raw_query: str) -> ProcessedQuery:
    current_date = datetime.date.today().strftime("%B %d, %Y")
    system_prompt = f"""
    You are the Guardrail and Routing engine for a Text-to-SQL system. Today's date is: {current_date}.
    Classify the query into 'SQL_RETRIEVAL', 'METADATA_DISCOVERY', or 'GENERAL_CHITCHAT'.
    Clean the query and expand relative timelines.
    Output raw JSON: {{"intent": "...", "cleaned_query": "..."}}
    """
    response = client.chat.completions.create(
        model="gpt-4.1-mini",
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": raw_query}],
        temperature=0.0
    )
    return ProcessedQuery(**json.loads(response.choices[0].message.content))

# --- PHASE 2: PARALLEL RETRIEVAL ---
def run_route_a_cosmos(cleaned_query: str) -> dict:
    """Track A: Sync pull of global database catalog and pruning logic matrix."""
    try:
        global_schema = container.read_item(item='schema_v1', partition_key='CORE_MODULE')
        all_tables = list(global_schema['modules']['CORE']['tables'].keys())
        
        pruning_prompt = """
        You are an expert Database Architect. Select ONLY the table names from the list that are absolutely necessary to answer the user's question. Discard all irrelevant tables.
        Output raw JSON: {"relevant_tables": ["TABLE_NAME_1"]}
        """
        user_context = f"Question: {cleaned_query}\nAvailable Tables: {json.dumps(all_tables)}"
        response = client.chat.completions.create(
            model="gpt-4.1-mini",
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": pruning_prompt}, {"role": "user", "content": user_context}],
            temperature=0.0
        )
        isolated_tables = json.loads(response.choices[0].message.content).get("relevant_tables", [])
        
        pruned_schema_context = {
            table: global_schema['modules']['CORE']['tables'][table] 
            for table in isolated_tables if table in global_schema['modules']['CORE']['tables']
        }
        return {"isolated_tables": isolated_tables, "pruned_schema_context": pruned_schema_context, "error": None}
    except Exception as e:
        return {"isolated_tables": [], "pruned_schema_context": {}, "error": str(e)}

def run_route_b_qdrant(cleaned_query: str) -> dict:
    """Track B: Resolves semantic translations for implicit literals inside vectors."""
    try:
        semantic_anchors = resolve_semantic_filters(cleaned_query, match_limit=6)
        return {"anchors": semantic_anchors, "error": None}
    except Exception as e:
        return {"anchors": [], "error": str(e)}

# --- PHASE 2.5: COMBINED CONTEXT RERANKING ---
def phase_2_5_rerank_combined_context(cleaned_query: str, pruned_schema: dict, semantic_anchors: list) -> tuple:
    """
    Reranks the merged output of Track A (schema tables) and Track B (semantic anchors)
    using the Cross-Encoder before passing context to the compression engine.
    
    Track A tables and Track B anchors are each converted into descriptive text strings,
    scored together against the user query, and filtered by relevance rank.
    Returns a reranked, trimmed pruned_schema and semantic_anchors list.
    """
    print("⚖️  Triggering Phase 2.5: Cross-Encoder Combined Context Reranker...")

    candidates = []

    # --- Build candidates from Track A: one entry per table ---
    for table_name, metadata in pruned_schema.items():
        columns = metadata.get("columns", [])
        # Flatten columns to a readable string regardless of format
        if isinstance(columns, list):
            col_str = ", ".join(
                (c.get("name") or c.get("column_name") or str(c)) if isinstance(c, dict) else str(c)
                for c in columns
            )
        elif isinstance(columns, dict):
            col_str = ", ".join(columns.keys())
        else:
            col_str = ""

        context_string = (
            f"[SCHEMA] Table: {table_name} | "
            f"Description: {metadata.get('description', '')} | "
            f"Columns: {col_str}"
        )
        candidates.append({
            "type": "schema",
            "key": table_name,
            "context_string": context_string,
            "original": metadata
        })

    # --- Build candidates from Track B: one entry per semantic anchor ---
    for anchor in semantic_anchors:
        context_string = (
            f"[ANCHOR] Table: {anchor.get('table')} | "
            f"Column: {anchor.get('column')} | "
            f"Literal: {anchor.get('literal')} | "
            f"Meaning: {anchor.get('meaning')}"
        )
        candidates.append({
            "type": "anchor",
            "key": anchor.get("table") + "." + anchor.get("column"),
            "context_string": context_string,
            "original": anchor
        })

    if not candidates:
        print("⚠️  Phase 2.5: No candidates to rerank. Passing through as-is.")
        return pruned_schema, semantic_anchors

    # --- Run Cross-Encoder scoring across all combined candidates ---
    documents_to_score = [c["context_string"] for c in candidates]
    rerank_scores = list(combined_reranker.rerank(cleaned_query, documents_to_score))

    for idx, score in enumerate(rerank_scores):
        candidates[idx]["rerank_score"] = float(score)

    # Sort all candidates descending by rerank score
    candidates.sort(key=lambda x: x["rerank_score"], reverse=True)

    # --- Separate back into schema and anchors, preserving rerank order ---
    reranked_schema = {}
    reranked_anchors = []

    for c in candidates:
        if c["rerank_score"] < -4.0:
            # Below relevance threshold — discard
            continue
        if c["type"] == "schema":
            reranked_schema[c["key"]] = c["original"]
        elif c["type"] == "anchor":
            reranked_anchors.append(c["original"])

    # Safety fallback: if reranker filtered everything out, pass originals through
    if not reranked_schema:
        print("⚠️  Phase 2.5: Reranker discarded all schema candidates. Falling back to original.")
        reranked_schema = pruned_schema
    if not reranked_anchors:
        print("⚠️  Phase 2.5: Reranker discarded all anchor candidates. Falling back to original.")
        reranked_anchors = semantic_anchors

    print(f"✅ Phase 2.5 Complete: {len(reranked_schema)} tables | {len(reranked_anchors)} anchors retained after reranking.")
    return reranked_schema, reranked_anchors


# --- PHASE 3: ACTIVE COMPRESSION & DATADICTIONARY OPTIMIZATION ---
def phase_3_optimize_context(cleaned_query: str, pruned_schema: dict, semantic_anchors: list) -> tuple:
    print("🧹 Triggering GPT-4.1-mini Context Compression Engine...")
    
    # Structural parsing configuration
    schema_blueprint = ""
    for table, metadata in pruned_schema.items():
        schema_blueprint += f"\nTable: {table}\n"
        schema_blueprint += f"Description: {metadata.get('description', 'No description corporate context available.')}\n"
        schema_blueprint += "Columns:\n"
        
        columns_data = metadata.get("columns", [])
        # Re-built mapping interface to interpret either flat-array layout or complex dictionaries
        if isinstance(columns_data, list):
            for col in columns_data:
                if isinstance(col, dict):
                    name = col.get("name") or col.get("column_name")
                    datatype = col.get("datatype") or col.get("type") or "UNKNOWN"
                    constraint = " [PK/FK]" if col.get("primary_key") or col.get("foreign_key") else ""
                    desc = f" - {col.get('description')}" if col.get('description') else ""
                    schema_blueprint += f"  - {name} ({datatype}){constraint}{desc}\n"
                elif isinstance(col, str):
                    schema_blueprint += f"  - {col} (DataType Context Missing)\n"
        elif isinstance(columns_data, dict):
            for col_name, col_type in columns_data.items():
                schema_blueprint += f"  - {col_name} ({col_type})\n"

    raw_uncompressed_context = {
        "structural_database_schemas": schema_blueprint.strip(),
        "retrieved_semantic_translations": semantic_anchors
    }

    compression_instruction = """
    You are a Context Optimization Engine. Your task is to process raw database schema configurations 
    and vector metadata mappings, then compress them down to the absolute essential elements required 
    to write a precise Oracle SQL query for the user's intent.

    CRITICAL SYSTEM SAFETY RULES:
    1. NEVER discard column names that act as join vectors, references, or IDs between table interfaces.
    2. Maintain any explicit metadata regarding Column DataType attributes (e.g. DATE vs NUMBER casts).
    3. Output the optimized results into a high-density, cleaned JSON blueprint matching the output format exactly.
    """

    compression_response = client.chat.completions.create(
        model="gpt-4.1-mini",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": compression_instruction},
            {"role": "user", "content": f"User Request: {cleaned_query}\n\nRaw Context Data:\n{json.dumps(raw_uncompressed_context)}"}
        ],
        temperature=0.0
    )
    
    optimized_data = json.loads(compression_response.choices[0].message.content)
    final_blueprint = optimized_data.get("structural_database_schemas", schema_blueprint)
    final_anchors = optimized_data.get("retrieved_semantic_translations", semantic_anchors)
    
    anchor_cheat_sheet = ""
    if final_anchors:
        anchor_cheat_sheet = "\nCRITICAL DATA LITERAL TRANSLATIONS FOR WHERE INJECTIONS:\n"
        for anchor in final_anchors:
            anchor_cheat_sheet += (
                f"- In Table '{anchor.get('table')}', Column '{anchor.get('column')}': "
                f"The concept '{anchor.get('meaning')}' maps strictly to literal value code '{anchor.get('literal')}'\n"
            )

    system_prompt = f"""
    You are a professional Oracle developer. Generate a syntactically correct Oracle SQL query based on the user's question and the precise allowed table schemas provided.
    
    CRITICAL SYNTACTIC COMPILING CONDITIONS:
    1. Look at data type contexts closely. If a column is a DATE type and filtering by value like '200512', wrap it with explicit Oracle conversion tools: TO_DATE('2005-12-01', 'YYYY-MM-DD').
    2. Do NOT append trailing semicolons inside the generated JSON structure.
    3. Return ONLY a raw JSON object containing the sql string.

    {anchor_cheat_sheet}

    Output format:
    {{ "generated_sql": "SELECT column_name FROM table_name WHERE ..." }}
    """
    user_prompt = f"User Request: {cleaned_query}\n\nAllowed Schema Context:\n{final_blueprint}"
    return {"system_prompt": system_prompt, "user_prompt": user_prompt}, raw_uncompressed_context

# --- PHASE 4: LLM GENERATION ---
def phase_4_llm_generation(optimized_context: dict) -> str:
    response = client.chat.completions.create(
        model="gpt-4.1-mini",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": optimized_context["system_prompt"]},
            {"role": "user", "content": optimized_context["user_prompt"]}
        ],
        temperature=0.0
    )
    return json.loads(response.choices[0].message.content).get("generated_sql", "")

# --- PHASE 4.5: ADVERSARIAL SEMANTIC CRITIC ---
def phase_4_5_semantic_critic(user_intent: str, generated_sql: str, pruned_schema: dict) -> dict:
    critic_prompt = """
    You are an adversarial Oracle Database Code Reviewer. Audit the generated SQL against the user's intent and schema footprint.
    Determine if there are logical flaws, misaligned WHERE filters, incorrect join columns, or datatype mismatched errors.
    Output raw JSON: { "logic_is_sound": true/false, "critic_feedback": "..." }
    """
    execution_context = f"User Intent: {user_intent}\nGenerated SQL Syntax: {generated_sql}\nAllowed Schema Context: {json.dumps(pruned_schema)}"
    response = client.chat.completions.create(
        model="gpt-4.1-mini",
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": critic_prompt}, {"role": "user", "content": execution_context}],
        temperature=0.0
    )
    return json.loads(response.choices[0].message.content)

# --- PHASE 5: AST SECURITY TRAVERSAL ---
def verify_sql_safety_ast(sql: str, allowed_tables: list) -> bool:
    try:
        if not sql or not sql.strip():
            return False
        parsed_expressions = sqlglot.parse(sql, read="oracle")
        for expression in parsed_expressions:
            node_type = type(expression).__name__.upper()
            if any(m in node_type for m in ["DROP", "DELETE", "UPDATE", "INSERT", "TRUNCATE", "ALTER", "CREATE"]):
                return False
            for node in expression.walk():
                if isinstance(node, exp.Table) and node.name.upper() not in [t.upper() for t in allowed_tables]:
                    return False
        return True
    except Exception:
        return False

# --- PHASE 6: AUTONOMOUS REFLECTION ENGINE ---
def autonomous_reflection_repair(feedback_type: str, tracking_error: str, failed_sql: str, context: str, pruned_schema: dict, structural_history: list) -> str:
    print(f"🔄 Triggering Self-Healing Subprocess Matrix for validation classification: [{feedback_type}]")
    
    repair_prompt = f"""
    You are an expert Oracle developer healing an automated Text-to-SQL loop.
    The previous query attempt failed verification.
    Classification Vector: {feedback_type}
    Reason / Error Trace: {tracking_error}
    
    CRITICAL INSTRUCTION: Review the parsing history below. Do NOT generate syntax identical to previous attempts.
    Execution Syntax Failure History: {json.dumps(structural_history)}

    TASK: Regenerate a repaired, alternative SQL statement. Address datatype casting and structural link components explicitly. Output raw JSON.
    Output format: {{ "generated_sql": "SELECT fixed_syntax FROM ..." }}
    """
    user_context = f"User Intent: {context}\nFailed Generation Script: {failed_sql}\nSchema Blueprint: {json.dumps(pruned_schema)}"
    response = client.chat.completions.create(
        model="gpt-4.1-mini",
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": repair_prompt}, {"role": "user", "content": user_context}],
        temperature=0.0
    )
    return json.loads(response.choices[0].message.content).get("generated_sql", failed_sql)


@app.post("/query")
def orchestrate_pipeline(request: QueryRequest):
    audit = AuditTrail()
    reflection_syntax_history = []
    
    # Phase 1: Intent Routing Guardrails
    audit.start_phase("Phase_1_Guardrails")
    try:
        processed = phase_1_guardrail_filters(request.user_input)
        audit.log_phase("Phase_1_Guardrails", {"detected_intent": processed.intent, "cleaned_query": processed.cleaned_query})
    except Exception as e:
        audit.log_phase("Phase_1_Guardrails", {}, success=False, error=str(e))
        raise HTTPException(status_code=500, detail="Guardrail operational error.")

    if processed.intent == "GENERAL_CHITCHAT":
        return {"status": "success", "route": "chat", "data": "Hello! Ask me data-related queries.", "audit_trail": audit.traces}
        
    if processed.intent in ["SQL_RETRIEVAL", "METADATA_DISCOVERY"]:
        
        # Phase 2: Concurrent Dual Track Execution
        audit.start_phase("Phase_2_Parallel_Retrieval")
        with ThreadPoolExecutor(max_workers=2) as executor:
            future_route_a = executor.submit(run_route_a_cosmos, processed.cleaned_query)
            future_route_b = executor.submit(run_route_b_qdrant, processed.cleaned_query)
            
            route_a_res = future_route_a.result()
            route_b_res = future_route_b.result()
            
        isolated_tables = route_a_res["isolated_tables"]
        pruned_schema_context = route_a_res["pruned_schema_context"]
        semantic_anchors = route_b_res["anchors"]
        
        has_error = route_a_res["error"] or route_b_res["error"]
        audit.log_phase(
            "Phase_2_Parallel_Retrieval", 
            {"isolated_tables": isolated_tables, "semantic_anchors_count": len(semantic_anchors)},
            success=not has_error, 
            error=f"TrackA_Err: {route_a_res['error']} | TrackB_Err: {route_b_res['error']}" if has_error else None
        )
        
        # Phase 3: Combined Context Reranking
        audit.start_phase("Phase_2_5_Combined_Reranking")
        try:
            reranked_schema, reranked_anchors = phase_2_5_rerank_combined_context(
                processed.cleaned_query, pruned_schema_context, semantic_anchors
            )
            audit.log_phase(
                "Phase_2_5_Combined_Reranking",
                {
                    "tables_after_rerank": list(reranked_schema.keys()),
                    "anchors_after_rerank": len(reranked_anchors)
                }
            )
        except Exception as e:
            audit.log_phase("Phase_2_5_Combined_Reranking", {}, success=False, error=str(e))
            raise HTTPException(status_code=500, detail="Combined context reranking failure.")

        # Phase 3: Token Context Optimization
        audit.start_phase("Phase_3_Context_Optimization")
        try:
            optimized_context, raw_context = phase_3_optimize_context(processed.cleaned_query, reranked_schema, reranked_anchors)
            audit.log_phase("Phase_3_Context_Optimization", {"raw_context_fed": raw_context})
        except Exception as e:
            audit.log_phase("Phase_3_Context_Optimization", {}, success=False, error=str(e))
            raise HTTPException(status_code=500, detail="Context optimization pipeline failure.")

        # Phase 4: Base Core SQL Generation
        audit.start_phase("Phase_4_SQL_Generation")
        try:
            sql_query = phase_4_llm_generation(optimized_context)
            audit.log_phase("Phase_4_SQL_Generation", {"base_generated_sql": sql_query})
        except Exception as e:
            audit.log_phase("Phase_4_SQL_Generation", {}, success=False, error=str(e))
            raise HTTPException(status_code=500, detail="SQL generation generation failure.")

        if not pool:
            raise HTTPException(status_code=500, detail="Database connection pool unavailable.")
            
        # Unified Self-Healing Cycle Execution Track
        database_records = []
        max_attempts = 3
        current_attempt = 0
        active_sql = sql_query
        
        audit.start_phase("Phase_5_Self_Healing_Loop")
        while current_attempt <= max_attempts:
            reflection_syntax_history.append(active_sql)
            
            # Hard AST Security Traversal
            if not verify_sql_safety_ast(active_sql, isolated_tables):
                err_msg = "SQL blocked by AST security boundary check."
                audit.log_phase(f"Loop_Pass_{current_attempt}_Verification", {"sql_attempted": active_sql}, success=False, error=err_msg)
                raise HTTPException(status_code=400, detail=err_msg)

            try:
                database_records = []
                with pool.acquire() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(active_sql)
                        columns = [col[0] for col in cursor.description]
                        for row in cursor.fetchall():
                            database_records.append(dict(zip(columns, row)))
                
                # Dynamic Logic Gate: Cardinality Verification Checks
                if len(database_records) == 0:
                    warn_msg = "Query executed cleanly but hit Empty Set Trap (0 rows)."
                    print(f"⚠️ Loop Pass {current_attempt}: {warn_msg}")
                    if current_attempt == max_attempts:
                        audit.log_phase(f"Loop_Pass_{current_attempt}_Verification", {"sql": active_sql, "rows": 0})
                        break
                    
                    current_attempt += 1
                    active_sql = autonomous_reflection_repair(
                        "SEMANTIC_EMPTY_SET", "Query returned 0 rows. Verify string mappings and values.",
                        active_sql, processed.cleaned_query, reranked_schema, reflection_syntax_history
                    )
                    continue
                
                # Dynamic Logic Gate: Adversarial Semantic Critic Audit
                critic_report = phase_4_5_semantic_critic(processed.cleaned_query, active_sql, reranked_schema)
                if not critic_report.get("logic_is_sound"):
                    feedback = critic_report.get("critic_feedback")
                    print(f"🛑 Loop Pass {current_attempt} Critic Rejection: {feedback}")
                    if current_attempt == max_attempts:
                        audit.log_phase(f"Loop_Pass_{current_attempt}_Verification", {"sql": active_sql}, success=False, error=feedback)
                        raise HTTPException(status_code=500, detail=f"Strategic semantic logic error: {feedback}")
                    
                    current_attempt += 1
                    active_sql = autonomous_reflection_repair(
                        "SEMANTIC_LOGIC_FLAW", feedback,
                        active_sql, processed.cleaned_query, reranked_schema, reflection_syntax_history
                    )
                    continue

                # Success clearance reached
                audit.log_phase(f"Loop_Pass_{current_attempt}_Verification", {"sql": active_sql, "rows_returned": len(database_records)})
                break
                
            except oracledb.DatabaseError as exc:
                error_obj, = exc.args
                ora_code = f"ORA-{error_obj.code:05d}" if hasattr(error_obj, 'code') else "ORA-UNKNOWN"
                error_msg = error_obj.message
                print(f"❌ Loop Pass {current_attempt} Oracle Runtime Error: {ora_code} - {error_msg}")
                
                if current_attempt == max_attempts:
                    audit.log_phase(f"Loop_Pass_{current_attempt}_Verification", {"sql": active_sql}, success=False, error=f"{ora_code}: {error_msg}")
                    raise HTTPException(status_code=500, detail=f"Oracle compilation ceiling hit: {error_msg} ({ora_code})")
                
                current_attempt += 1
                active_sql = autonomous_reflection_repair(
                    "SYNTAX_COMPILER_ERROR", f"{ora_code} : {error_msg}", 
                    active_sql, processed.cleaned_query, reranked_schema, reflection_syntax_history
                )
                
        audit.log_phase("Phase_5_Self_Healing_Loop", {"final_cycles_spent": current_attempt, "final_query": active_sql})
        
        return {
            "status": "success",
            "pipeline_summary": {
                "detected_intent": processed.intent,
                "rephrased_query": processed.cleaned_query,
                "tables_selected": isolated_tables,
                "injected_semantic_anchors": reranked_anchors
            },
            "database_execution": {
                "executable_syntax": active_sql,
                "returned_rows_count": len(database_records),
                "payload": database_records
            },
            "audit_trail": audit.traces
        }

if __name__ == "__main__":
    import uvicorn
    print("\n🚀 Launching Text-to-SQL API Production Server...")
    print("==================================================")
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
