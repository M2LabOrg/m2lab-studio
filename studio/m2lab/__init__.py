"""M2Lab Studio inbox agent.

Drop any file into a watched folder. A LangGraph pipeline extracts it, a
Deep Agent works out what it is and reviews it, a lightweight GraphRAG links
it to everything seen before, and a human can approve before anything is
published to the knowledge base.

Keep this module import-light: the Flask app imports ``m2lab.ledger``,
``m2lab.settings`` and ``m2lab.graph_store`` without the agent
runtime dependencies installed.
"""

__version__ = "0.1.0"
