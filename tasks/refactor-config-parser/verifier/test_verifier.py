import inspect
import pytest
from errors import ConfigParseError
import service_a
import service_b
import shared_parser


def test_shared_parser_handles_comments_blanks_and_values_with_equals():
    text = """
    # header comment
    host = example.com
    url = https://a.test/x?k=v=1
    """
    expected = {"host": "example.com", "url": "https://a.test/x?k=v=1"}
    assert shared_parser.parse_kv_text(text) == expected
    assert service_a.load_a(text) == expected
    assert service_b.load_b(text) == expected


def test_duplicate_key_and_empty_key_raise():
    with pytest.raises(ConfigParseError):
        shared_parser.parse_kv_text("a=1\na=2\n")
    with pytest.raises(ConfigParseError):
        shared_parser.parse_kv_text("=value\n")
    with pytest.raises(ConfigParseError):
        service_a.load_a("badline\n")


def test_services_delegate_to_shared_parser():
    assert "parse_kv_text" in inspect.getsource(service_a.load_a)
    assert "parse_kv_text" in inspect.getsource(service_b.load_b)
