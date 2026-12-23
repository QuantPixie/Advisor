"""An image bound on all container interfaces must never start anonymously."""

import os
from unittest.mock import Mock

import pytest

from advisor import container


@pytest.mark.parametrize("value", ["", "   ", " short "])
def test_image_requires_password_before_listening(monkeypatch, value):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("ADVISOR_PASSWORD", value)
    start = Mock()
    monkeypatch.setattr(container, "listen_and_serve", start)
    with pytest.raises(SystemExit, match="ADVISOR_PASSWORD"):
        container.main()
    start.assert_not_called()


def test_image_password_is_fixed_and_removed_from_child_environment(monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("ADVISOR_PASSWORD", " test-only ")
    start = Mock()
    monkeypatch.setattr(container, "listen_and_serve", start)
    container.main()
    assert start.call_args.args[0].password == "test-only"
    assert "ADVISOR_PASSWORD" not in os.environ
