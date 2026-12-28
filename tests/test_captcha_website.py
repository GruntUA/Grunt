"""The widget on server-rendered pages: ``{{ captcha_html(widget) }}``."""

import json
import re
from html import unescape

from markupsafe import Markup

from grunt.captcha.website import captcha_html

_WIDGET = {
    "place": "form",
    "provider": "fake",
    "module": "/assets/fake/fake.js",
    "options": {"key": '"><script>alert(1)</script>'},
    "required": True,
}


def test_no_widget_no_markup():
    assert captcha_html(None) == Markup("")


def test_html_escapes_options():
    html = captcha_html(_WIDGET)
    assert isinstance(html, Markup)
    assert "<script>alert" not in html
    data = re.search(r'data-captcha="([^"]*)"', html)
    assert data and json.loads(unescape(data[1]))["options"] == _WIDGET["options"]


def test_html_has_field_script_and_noscript():
    html = captcha_html(_WIDGET)
    assert '<input type="hidden" name="captcha_token">' in html
    assert '<script type="module" src="/assets/grunt/js/captcha.js"></script>' in html
    assert "<noscript>" in html


def test_optional_widget_does_not_hold_the_form():
    """After failures only: the page may send the form without a token."""
    for required in (True, False):
        html = captcha_html({**_WIDGET, "required": required})
        data = re.search(r'data-captcha="([^"]*)"', html)
        assert data and json.loads(unescape(data[1]))["required"] is required
        assert ("<noscript>" in html) is required


def test_broken_widget_says_so():
    html = captcha_html({**_WIDGET, "module": None})
    data = re.search(r'data-captcha="([^"]*)"', html)
    assert data and json.loads(unescape(data[1]))["module"] is None


def test_templates_have_the_global(tmp_path):
    from grunt.website.router import WebsiteRegistry

    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "x.html").write_text("x")
    site = WebsiteRegistry()
    site.discover_app(tmp_path, "fake")
    assert site._envs["fake"].globals["captcha_html"] is captcha_html
