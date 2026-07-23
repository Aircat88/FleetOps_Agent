from fleetops.context.token_counter import HeuristicTokenEstimator
from fleetops.context.truncator import ContextTruncator, TruncationDirection


def test_all_truncation_directions_obey_the_same_limits():
    truncator = ContextTruncator(HeuristicTokenEstimator())
    for direction in TruncationDirection:
        result = truncator.truncate(
            "0123456789" * 100,
            evidence_ref="ev-directions",
            max_tokens=40,
            max_bytes=160,
            max_chars=160,
            direction=direction,
        )
        assert result.truncated
        assert result.kept_bytes <= 160
        assert result.estimated_tokens <= 40
