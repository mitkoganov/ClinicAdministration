from app.models.notification_outbox import MAX_RETRY_BACKOFF_SECONDS
from app.services.notification_retry import compute_backoff_seconds, is_retry_exhausted


def test_backoff_doubles_each_attempt_without_jitter():
    assert compute_backoff_seconds(60, 1, jitter=False) == 60
    assert compute_backoff_seconds(60, 2, jitter=False) == 120
    assert compute_backoff_seconds(60, 3, jitter=False) == 240
    assert compute_backoff_seconds(60, 4, jitter=False) == 480


def test_backoff_capped_at_max():
    assert compute_backoff_seconds(60, 20, jitter=False) == MAX_RETRY_BACKOFF_SECONDS


def test_backoff_with_jitter_stays_within_bound():
    for _ in range(50):
        value = compute_backoff_seconds(60, 3, jitter=True)
        assert 216 <= value <= 264  # 240 +/- 10%


def test_backoff_rejects_zero_attempt_count():
    import pytest

    with pytest.raises(ValueError):
        compute_backoff_seconds(60, 0)


def test_is_retry_exhausted():
    assert is_retry_exhausted(5, 5) is True
    assert is_retry_exhausted(6, 5) is True
    assert is_retry_exhausted(4, 5) is False
