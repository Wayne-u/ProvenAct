from src.marker import marker_value


def test_marker_value():
    assert marker_value() == "runtime-stable-prefix"
