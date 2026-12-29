"""Read the field, wording, values and cue of each condition."""

from depositarai.api.conversation.turn.mentions import read_mentions

CLOCK = {
    "reference_time": "2025-06-18T09:00:00+08:00",
    "timezone": "Asia/Taipei",
}


def read(query, context=CLOCK):
    """Leave out the names that only the planner can call a condition."""
    return [
        (mention.field, mention.text, mention.values, mention.cue)
        for mention in read_mentions(query, context)
        if not mention.bare
    ]
