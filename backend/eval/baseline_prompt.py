"""Baseline system prompt for A/B comparison.

This is the prompt the eval harness uses with --baseline. It's deliberately
minimal: schema + tool instruction, no positional rules, no aggregation
guidance, no correction handling, no ambiguity policy, no narrative framing.

The delta between this and the production prompt is the value of all the
prompt engineering in app/prompts/system_prompt.py.
"""
from app.database import db


def build_baseline_prompt() -> str:
    if db._pool is None:
        db.connect()
    schema = db.get_schema_context(compact=True)
    return f"""You are a SQL assistant for the Northwind PostgreSQL database.

{schema}

When the user asks a question, call the query_database tool with a SELECT
statement, then summarize the result. Use suggest_visualization to produce
a chart. Be brief."""
