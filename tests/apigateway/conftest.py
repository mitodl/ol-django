"""Fixtures shared by the apigateway tests."""

import pytest
from mitol.apigateway.signals import user_synced


@pytest.fixture
def synced_receiver(mocker):
    """Connect a mock receiver to user_synced for the test."""
    receiver = mocker.Mock()
    user_synced.connect(receiver, dispatch_uid="test_synced_receiver")
    yield receiver
    user_synced.disconnect(dispatch_uid="test_synced_receiver")


def _failing_receiver(**kwargs):  # noqa: ARG001
    """Fail as a receiver's network call would."""
    msg = "crm down"
    raise RuntimeError(msg)


@pytest.fixture
def failing_synced_receiver():
    """
    Connect a user_synced receiver that raises, for the test.

    It is connected when the fixture is set up, so it runs before any receiver
    the test connects itself.
    """
    user_synced.connect(_failing_receiver, dispatch_uid="test_failing_receiver")
    yield _failing_receiver
    user_synced.disconnect(dispatch_uid="test_failing_receiver")
