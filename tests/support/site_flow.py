"""Load a site's own flow with the in-memory search and model fixtures."""

from pathlib import Path

from depositarai.api.conversation.agents.load import load, read_settings
from depositarai.api.conversation.engine import ConversationEngine
from tests.support.dataset_fixtures import ConversationFixture


def site_engine(folder: Path):
    """Run the flow in folder with fake models and a fake catalog."""
    backend = ConversationFixture()
    return ConversationEngine(
        backend.retrieval_settings,
        backend,
        extensions=load(read_settings(None), folder),
    )
