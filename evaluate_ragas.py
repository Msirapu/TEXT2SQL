"""
RAGAS Evaluation Script for Text2SQL Pipeline
==============================================
This script evaluates the Text2SQL RAG pipeline using four RAGAS metrics:
  - Faithfulness
  - Answer Relevancy
  - Context Precision
  - Context Recall

HOW IT WORKS:
  For each test question, this script:
  1. Calls your live Text2SQL /query API endpoint
  2. Collects the generated SQL (answer) and retrieved context (tables + anchors)
  3. Compares against the ground truth in ragas_test_dataset.json
  4. Feeds all four fields (question, answer, contexts, ground_truth) into RAGAS
  5. Prints a per-question breakdown and final aggregate scores

REQUIREMENTS:
  pip install ragas datasets openai langchain-openai

BEFORE RUNNING:
  1. Make sure your Text2SQL API server is running: python main.py
  2. Set environment variables for RAGAS LLM judge (uses Azure OpenAI):
       export AZURE_OPENAI_ENDPOINT="..."
       export AZURE_OPENAI_API_KEY="..."
  3. Confirm RAGAS_API_URL below points to your running server.
"""

import os
import json
import requests
from datasets import Dataset
from ragas import evaluate
from ragas.metrics import (
    faithfulness,
    answer_relevancy,
    context_precision,
    context_recall,
)
from ragas.llms import LangchainLLMWrapper
from ragas.embeddings import LangchainEmbeddingsWrapper
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings

# =========================================================================
# CONFIGURATION — update these to match your environment
# =========================================================================
RAGAS_API_URL     = "http://localhost:8000/query"  # Your running Text2SQL API
TEST_DATASET_PATH = "ragas_test_dataset.json"      # Path to test question file

# Azure OpenAI config for RAGAS judge LLM (same models you already use)
AZURE_ENDPOINT    = os.getenv("AZURE_OPENAI_ENDPOINT")
AZURE_API_KEY     = os.getenv("AZURE_OPENAI_API_KEY")
AZURE_API_VERSION = "2024-02-01"
CHAT_DEPLOYMENT   = "gpt-4.1-mini"
EMBED_DEPLOYMENT  = "text-embedding-3-small"
# =========================================================================


def build_ragas_llm_and_embeddings():
    """
    Wraps Azure OpenAI models in LangChain adapters so RAGAS can use them
    as the judge LLM and embedding model during evaluation.
    """
    llm = AzureChatOpenAI(
        azure_endpoint=AZURE_ENDPOINT,
        azure_deployment=CHAT_DEPLOYMENT,
        api_key=AZURE_API_KEY,
        api_version=AZURE_API_VERSION,
        temperature=0.0
    )
    embeddings = AzureOpenAIEmbeddings(
        azure_endpoint=AZURE_ENDPOINT,
        azure_deployment=EMBED_DEPLOYMENT,
        api_key=AZURE_API_KEY,
        api_version=AZURE_API_VERSION,
    )
    return LangchainLLMWrapper(llm), LangchainEmbeddingsWrapper(embeddings)


def call_text2sql_api(question: str) -> dict:
    """
    Calls the Text2SQL /query endpoint and extracts the four RAGAS fields:
      - answer   : the generated SQL query string
      - contexts : list of context strings (pruned schema tables + semantic anchors)
    Returns None on API failure.
    """
    try:
        response = requests.post(
            RAGAS_API_URL,
            json={"user_input": question},
            timeout=120
        )
        response.raise_for_status()
        data = response.json()

        # --- Extract generated SQL as the "answer" ---
        answer = data.get("database_execution", {}).get("executable_syntax", "")

        # --- Build context strings from Track A and Track B pipeline outputs ---
        contexts = []

        # Track A: tables selected by schema pruning (Cosmos DB)
        tables_selected = data.get("pipeline_summary", {}).get("tables_selected", [])
        if tables_selected:
            contexts.append(f"Retrieved schema tables: {', '.join(tables_selected)}")

        # Track B: semantic anchors resolved from Qdrant hybrid search + reranking
        anchors = data.get("pipeline_summary", {}).get("injected_semantic_anchors", [])
        for anchor in anchors:
            anchor_str = (
                f"Table: {anchor.get('table')} | "
                f"Column: {anchor.get('column')} | "
                f"Literal: {anchor.get('literal')} | "
                f"Meaning: {anchor.get('meaning')}"
            )
            contexts.append(anchor_str)

        return {"answer": answer, "contexts": contexts}

    except requests.exceptions.ConnectionError:
        print(f"  ERROR: Connection refused — is your Text2SQL server running at {RAGAS_API_URL}?")
        return None
    except Exception as e:
        print(f"  ERROR: API call failed: {e}")
        return None


def build_evaluation_dataset(test_data: list) -> Dataset:
    """
    Iterates through all test questions, calls the live API for each,
    and assembles the four-column RAGAS dataset:
      question | answer | contexts | ground_truth
    """
    questions     = []
    answers       = []
    contexts      = []
    ground_truths = []

    print(f"\nRunning {len(test_data)} test questions through the Text2SQL pipeline...\n")
    print("=" * 70)

    for i, item in enumerate(test_data, start=1):
        question     = item["question"]
        ground_truth = item["ground_truth"]

        print(f"[{i:02d}/{len(test_data)}] Q: {question}")
        result = call_text2sql_api(question)

        if result is None:
            print(f"       WARNING: Skipping — API returned no result.\n")
            continue

        sql_preview = result['answer'][:80] + ('...' if len(result['answer']) > 80 else '')
        print(f"       SQL: {sql_preview}")
        print(f"       Contexts captured: {len(result['contexts'])}\n")

        questions.append(question)
        answers.append(result["answer"])
        contexts.append(result["contexts"])
        ground_truths.append(ground_truth)

    print("=" * 70)
    print(f"\nDataset assembled: {len(questions)} valid samples out of {len(test_data)} questions.\n")

    return Dataset.from_dict({
        "question":     questions,
        "answer":       answers,
        "contexts":     contexts,
        "ground_truth": ground_truths,
    })


def print_results(result):
    """
    Prints RAGAS scores with industry threshold guidance for each metric.
    """
    scores = {
        "Faithfulness":      round(float(result["faithfulness"]), 4),
        "Answer Relevancy":  round(float(result["answer_relevancy"]), 4),
        "Context Precision": round(float(result["context_precision"]), 4),
        "Context Recall":    round(float(result["context_recall"]), 4),
    }

    thresholds = {
        "needs_work": 0.70,
        "acceptable": 0.80,
        "good":       0.90,
    }

    print("\n" + "=" * 70)
    print("  RAGAS EVALUATION RESULTS  —  Text2SQL Pipeline")
    print("=" * 70)

    for metric, score in scores.items():
        if score >= thresholds["good"]:
            status = "GOOD"
        elif score >= thresholds["acceptable"]:
            status = "ACCEPTABLE"
        elif score >= thresholds["needs_work"]:
            status = "NEEDS WORK"
        else:
            status = "CRITICAL"
        print(f"  {metric:<22}  {score:.4f}   [{status}]")

    overall = round(sum(scores.values()) / len(scores), 4)
    print("-" * 70)
    print(f"  {'Overall RAGAS Score':<22}  {overall:.4f}")
    print("=" * 70)

    print("""
THRESHOLD REFERENCE (all metrics scored 0.0 to 1.0):
  >= 0.90  GOOD        System is performing well. Safe to use in production.
  >= 0.80  ACCEPTABLE  Functional but review weaker areas before production.
  >= 0.70  NEEDS WORK  Investigate and tune the relevant pipeline component.
   < 0.70  CRITICAL    Requires immediate attention before any deployment.

WHAT TO DO PER METRIC:

  Faithfulness (< threshold)
    The generated SQL references columns or tables not supported by the
    retrieved context. This usually means the SQL generation prompt in
    Phase 4 is hallucinating schema elements. Review the context
    compression output in Phase 3 and tighten the Phase 4 system prompt.

  Answer Relevancy (< threshold)
    The generated SQL does not address the user's actual question. Check
    Phase 1 guardrails — the intent may be misclassified or the query
    cleaning step may be stripping important terms.

  Context Precision (< threshold)
    Too many irrelevant tables or literal anchors are being retrieved and
    fed into the prompt. Tune the GPT pruning prompt in Phase 2 Track A
    (Cosmos DB) to be more selective, or lower the match_limit in Track B
    (Qdrant) and tighten the Phase 2.5 reranker threshold from -4.0.

  Context Recall (< threshold)
    Necessary tables or code mappings are missing from the retrieved
    context. Expand your METADATA_SYNC_MANIFEST with more glossary entries,
    or add the missing tables to your page_index.json and re-upload to
    Cosmos DB.
""")

    output = {"per_metric_scores": scores, "overall_ragas_score": overall}
    with open("ragas_results.json", "w") as f:
        json.dump(output, f, indent=4)
    print("  Results saved to: ragas_results.json\n")


def main():
    print("\nText2SQL RAGAS Evaluation Pipeline Starting...")
    print("=" * 70)

    # 1. Load test dataset
    print(f"\nLoading test dataset from: {TEST_DATASET_PATH}")
    with open(TEST_DATASET_PATH, "r") as f:
        test_data = json.load(f)
    print(f"   {len(test_data)} test questions loaded.")

    # 2. Configure RAGAS judge LLM
    print("\nConfiguring RAGAS judge LLM via Azure OpenAI...")
    ragas_llm, ragas_embeddings = build_ragas_llm_and_embeddings()

    for metric in [faithfulness, answer_relevancy, context_precision, context_recall]:
        metric.llm = ragas_llm
        if hasattr(metric, "embeddings"):
            metric.embeddings = ragas_embeddings
    print("   Judge LLM and embeddings configured.")

    # 3. Build evaluation dataset by calling live API
    eval_dataset = build_evaluation_dataset(test_data)

    if len(eval_dataset) == 0:
        print("ERROR: No valid samples collected. Aborting evaluation.")
        print("   Make sure your Text2SQL server is running: python main.py")
        return

    # 4. Run RAGAS evaluation
    print("Running RAGAS evaluation across all four metrics...")
    print("   (Uses Azure OpenAI as judge — may take a few minutes)\n")

    result = evaluate(
        dataset=eval_dataset,
        metrics=[
            faithfulness,
            answer_relevancy,
            context_precision,
            context_recall,
        ],
    )

    # 5. Print results with threshold guidance
    print_results(result)


if __name__ == "__main__":
    main()
