import pytest

from cuaboss.mock import MockA11y, MockDesktop
from cuaboss.perception import Perceiver


@pytest.fixture
def desk():
    d = MockDesktop(render_delay=0.02)
    d.perceiver = Perceiver(d, [MockA11y(d)], ttl=0.0)
    return d
