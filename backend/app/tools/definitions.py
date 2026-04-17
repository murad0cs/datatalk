TOOL_DECLARATIONS = [
    {
        "name": "query_database",
        "description": (
            "Execute a read-only SQL query against the Northwind PostgreSQL database. "
            "Only SELECT statements allowed. 5-second timeout. "
            "Revenue formula: unit_price * quantity * (1 - discount) from order_details."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "SQL SELECT query to execute"},
                "purpose": {"type": "string", "description": "What this query is looking for"},
            },
            "required": ["sql", "purpose"],
        },
    },
    {
        "name": "inspect_schema",
        "description": "Get column types, row counts, sample data, and relationships for specific tables.",
        "parameters": {
            "type": "object",
            "properties": {
                "tables": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Table names to inspect",
                },
            },
            "required": ["tables"],
        },
    },
    {
        "name": "suggest_visualization",
        "description": "Recommend a chart for query results. The frontend renders it automatically.",
        "parameters": {
            "type": "object",
            "properties": {
                "chart_type": {
                    "type": "string",
                    "enum": ["bar", "line", "pie", "area", "scatter"],
                    "description": "Chart type for this data",
                },
                "title": {"type": "string"},
                "data": {"type": "array", "items": {"type": "object"}, "description": "Chart data points"},
                "x_key": {"type": "string", "description": "Key for X axis / labels"},
                "y_keys": {"type": "array", "items": {"type": "string"}, "description": "Key(s) for Y axis / values"},
                "insight": {"type": "string", "description": "One-line insight about this chart"},
            },
            "required": ["chart_type", "title", "data", "x_key", "y_keys"],
        },
    },
    {
        "name": "detect_anomalies",
        "description": "Statistical anomaly detection on a dataset. Returns z-score outliers and concentration analysis.",
        "parameters": {
            "type": "object",
            "properties": {
                "data": {"type": "array", "items": {"type": "object"}, "description": "Data to analyze"},
                "metric_column": {"type": "string", "description": "Numeric column to check for anomalies"},
                "group_column": {"type": "string", "description": "Label column for grouping"},
            },
            "required": ["data", "metric_column"],
        },
    },
]
