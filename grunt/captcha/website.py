"""The widget on server-rendered pages: ``{{ captcha_html(widget) }}`` in a form,
where *widget* is what :func:`grunt.captcha.service.captcha_widget` returned.

The page names no provider: ``public/js/captcha.js`` mounts whichever one is on
and puts its token in the ``captcha_token`` field.
"""

import json
from typing import Any

from markupsafe import Markup

from grunt.captcha.service import TOKEN_FIELD
from grunt.i18n import _, translation_service

_HTML = Markup(
    '<div data-captcha="{data}">'
    "<div data-captcha-widget></div>"
    '<p data-captcha-message role="alert" hidden></p>'
    '<input type="hidden" name="{field}">'
    "<noscript>{noscript}</noscript>"
    '<script type="module" src="/assets/grunt/js/captcha.js"></script>'
    "</div>"
)


def captcha_html(widget: dict[str, Any] | None) -> Markup:
    if widget is None:
        return Markup("")
    data = {
        "module": widget["module"],
        "options": widget["options"],
        "lang": translation_service.get_lang(),
        "texts": {
            "failed": _("The robot check could not be loaded. Reload the page."),
            "required": _("Confirm that you are not a robot and try again"),
        },
    }
    return _HTML.format(
        data=json.dumps(data, ensure_ascii=False),
        field=TOKEN_FIELD,
        noscript=_("Turn on JavaScript to send this form: it is protected from robots."),
    )
