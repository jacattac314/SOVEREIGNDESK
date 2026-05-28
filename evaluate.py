#!/usr/bin/env python3
"""
Offline RAG Triad Evaluation Engine using Arize Phoenix Evals and Local Ollama Judges.
Calculates Groundedness (Faithfulness), Answer Relevance (Correctness), and Context Relevance.
"""
import sys
import asyncio
import argparse
import pandas as pd
import urllib.request
import json

try:
    from phoenix.client import AsyncClient
    from phoenix.evals.llm import LLM
    from phoenix.evals.metrics import (
        FaithfulnessEvaluator,
        CorrectnessEvaluator,
        DocumentRelevanceEvaluator
    )
    from phoenix.evals.utils import to_annotation_dataframe
except ImportError as e:
    print(f"Error importing required modules: {e}")
    print("Ensure you have activated the virtual environment and installed requirements.txt.")
    sys.exit(1)

# Helper function to extract text from list representation of documents
def extract_context(val):
    if not val:
        return "No context retrieved."
    if isinstance(val, list):
        return "\n".join([doc.get("document.content", "") if isinstance(doc, dict) else str(doc) for doc in val])
    if isinstance(val, str):
        try:
            # Attempt to parse JSON string representation
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return "\n".join([doc.get("document.content", "") if isinstance(doc, dict) else str(doc) for doc in parsed])
        except Exception:
            pass
    return str(val)

def get_installed_ollama_models(api_base):
    """Hits the local Ollama API to find active pulled models as fallbacks."""
    try:
        url = api_base.replace("/v1", "/api/tags") if "/v1" in api_base else "http://localhost:11434/api/tags"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=2) as response:
            data = json.loads(response.read().decode('utf-8'))
            return [m["name"] for m in data.get("models", [])]
    except Exception:
        return []

async def main():
    parser = argparse.ArgumentParser(description="Arize Phoenix Offline Evaluation Runner")
    parser.add_argument("--project", default="local-agent-pipeline", help="OpenTelemetry project name")
    parser.add_argument("--phoenix-url", default="http://localhost:6006", help="Arize Phoenix receiver url")
    parser.add_argument("--ollama-url", default="http://localhost:11434/v1", help="Ollama standard API base url")
    parser.add_argument("--judge-model", default="ollama/phi4:latest", help="Ollama model string to act as LLM-as-a-Judge")
    args = parser.parse_args()

    print("====================================================")
    print("🚀 Starting Arize Phoenix Offline Evaluation Engine")
    print(f"• Project Name: {args.project}")
    print(f"• Phoenix Server: {args.phoenix-url}")
    print(f"• Ollama Endpoint: {args.ollama-url}")
    print(f"• Primary Judge Model: {args.judge-model}")
    print("====================================================\n")

    # Step 1: Connect to the local Arize Phoenix receiver
    print("Step 1: Connecting to local Arize Phoenix storage...")
    try:
        px_client = AsyncClient(base_url=args.phoenix_url)
    except Exception as e:
        print(f"❌ Failed to connect to Arize Phoenix at {args.phoenix_url}: {e}")
        print("Ensure Arize Phoenix is running (e.g. 'python3 -m phoenix.server.run')")
        sys.exit(1)

    # Retrieve telemetry trace dataset
    print(f"Retrieving spans for project '{args.project}'...")
    try:
        trace_dataset = await px_client.spans.get_spans_dataframe(project_identifier=args.project)
    except Exception as e:
        print(f"❌ Failed to retrieve spans from Arize Phoenix: {e}")
        sys.exit(1)

    if trace_dataset.empty:
        print("\n⚠️ Telemetry database is empty.")
        print("Please execute some queries against your instrumented FastAPI server first.")
        return

    # Filter and extract spans representing the LLM generation step
    print(f"Parsing {len(trace_dataset)} retrieved spans...")
    eval_records = []
    
    # Trace dataset might have multi-level index or flat index. 
    # Typically, in phoenix, the index contains the span_id.
    for span_id, span in trace_dataset.iterrows():
        # Check for LLM span kind or attributes
        span_kind = span.get("span_kind")
        if span_kind == "LLM" or span.get("attributes.llm.model_name"):
            # Fetch prompt/completion values
            input_val = span.get("attributes.input.value") or span.get("attributes.llm.prompt") or ""
            output_val = span.get("attributes.output.value") or span.get("attributes.llm.completion") or ""
            
            # Fetch context
            context_val = span.get("attributes.retrieval.documents") or span.get("attributes.input.mime_type") or ""
            
            eval_records.append({
                "span_id": span_id,
                "input": str(input_val),
                "output": str(output_val),
                "context": extract_context(context_val)
            })

    df = pd.DataFrame(eval_records)
    if df.empty:
        print("\n⚠️ No LLM spans discovered in telemetry traces.")
        print("Ensure your FastAPI endpoints are instrumented and making LLM calls via LiteLLM.")
        return

    print(f"✅ Discovered {len(df)} LLM generation spans for evaluation.")

    # Step 2: Configure Judge LLM and verify model presence
    # Check if selected judge model exists, or fall back to an active model
    judge_model_id = args.judge_model
    installed_models = get_installed_ollama_models(args.ollama_url)
    
    clean_judge_name = judge_model_id.replace("ollama/", "")
    if installed_models and clean_judge_name not in installed_models:
        # Fallback to the first available model that is not an embed model
        fallback = None
        for m in installed_models:
            if "embed" not in m:
                fallback = f"ollama/{m}"
                break
        if fallback:
            print(f"⚠️ Selected judge model '{judge_model_id}' was not found in local Ollama.")
            print(f"🔄 Falling back to installed model: '{fallback}'")
            judge_model_id = fallback
        else:
            print(f"⚠️ Warning: Model '{judge_model_id}' not detected in Ollama tags. Proceeding anyway.")
    
    print(f"Initializing local judge model: {judge_model_id}...")
    try:
        judge_llm = LLM(
            provider="openai",
            model=judge_model_id,
            api_base=args.ollama_url
        )
    except Exception as e:
        print(f"❌ Failed to initialize Judge LLM: {e}")
        sys.exit(1)

    # Initialize RAG Triad Evaluators
    print("Configuring RAG Triad metrics...")
    faithfulness_evaluator = FaithfulnessEvaluator(llm=judge_llm)
    correctness_evaluator = CorrectnessEvaluator(llm=judge_llm)
    relevance_evaluator = DocumentRelevanceEvaluator(llm=judge_llm)

    # Step 3: Run evaluations in parallel
    print("\nStep 3: Running evaluations in parallel (this might take a moment)...")
    
    try:
        # Run evaluations asynchronously
        # 1. Faithfulness / Groundedness (Response vs Context)
        print("→ Evaluating Faithfulness (Groundedness)...")
        faithfulness_scores = await faithfulness_evaluator.async_evaluate(
            dataframe=df,
            input_mapping={"input": "input", "output": "output", "context": "context"}
        )

        # 2. Correctness / Answer Relevance (Response vs Input)
        print("→ Evaluating Correctness (Answer Relevance)...")
        correctness_scores = await correctness_evaluator.async_evaluate(
            dataframe=df,
            input_mapping={"input": "input", "output": "output"}
        )

        # 3. Document Relevance / Context Relevance (Input vs Context)
        print("→ Evaluating Document Relevance (Context Relevance)...")
        relevance_scores = await relevance_evaluator.async_evaluate(
            dataframe=df,
            input_mapping={"input": "input", "context": "context"}
        )
        
        print("✅ Evaluations completed successfully.")

    except Exception as e:
        print(f"❌ Error executing evaluations: {e}")
        print("Make sure your Ollama service is running and has the judge model pulled.")
        sys.exit(1)

    # Step 4: Submit annotations to Arize Phoenix
    print("\nStep 4: Submitting annotations back to Phoenix trace dashboard...")
    annotations_list = [
        ("faithfulness", faithfulness_scores),
        ("correctness", correctness_scores),
        ("context_relevance", relevance_scores)
    ]

    success_count = 0
    for label, scores_df in annotations_list:
        try:
            # Convert evaluation scores to Phoenix annotation format
            annotation_df = to_annotation_dataframe(scores_df)
            
            # Map index back to original span IDs in Phoenix
            # This aligns the evaluations with the trace rows in the dashboard
            annotation_df.index = df["span_id"]
            
            # Log the annotations
            await px_client.spans.log_span_annotations_dataframe(
                dataframe=annotation_df,
                annotator_kind="LLM"
            )
            print(f"🎉 Successfully logged '{label}' annotations to Arize Phoenix.")
            success_count += 1
        except Exception as e:
            print(f"⚠️ Failed to log '{label}' annotations: {e}")

    print("\n====================================================")
    print(f"📊 Summary: Logged {success_count}/3 annotation vectors to Phoenix.")
    print("Open your trace dashboard at http://localhost:6006 to audit details.")
    print("====================================================")

if __name__ == "__main__":
    if sys.platform == "darwin":
        asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())
    asyncio.run(main())
