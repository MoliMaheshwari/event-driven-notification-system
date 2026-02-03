from tasks.delivery import is_rate_limited


def test_rate_limit_email():
    user = "rate_test_user"

    # Allow first 5
    for _ in range(5):
        assert is_rate_limited(user, "email") is False

    # 6th should be blocked
    assert is_rate_limited(user, "email") is True
