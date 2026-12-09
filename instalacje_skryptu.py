# Copyright (C) 2026 Jakub T. Jankiewicz <https://jakub.jankiewicz.org/>
#
# This file is part of WikiZEIT Bot.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

import re

import script_usage
from handlers import PageWrite, TemplateHandler
from parsing import find_template_in_text


_TEMPLATE_START_RE = re.compile(r"\{\{\s*(Instalacje skryptu)\s*", flags=re.I)
_LICZNIK_RE = re.compile(r'\|\s*licznik\s*=\s*[^|}]*')


def _splice_licznik(invocation, count):
    """Insert or update `licznik=<count>` inside a `{{...}}` invocation
    string, leaving every other character untouched — a full reserialize
    through build_template_invocation would also normalize the spacing of
    `nazwa`/`ścieżka`, which the bot has no reason to touch."""
    body = invocation[:-2]  # strip the closing '}}'
    if _LICZNIK_RE.search(body):
        new_body = _LICZNIK_RE.sub(f'|licznik={count}', body)
    else:
        new_body = f"{body} |licznik={count}"
    return new_body + '}}'


class InstalacjeSkryptuHandler(TemplateHandler):
    """{{Instalacje skryptu|nazwa=<etykieta>|ścieżka=<pełny tytuł skryptu>}}

    Unlike every other handler, there is no marker-delimited content block —
    the template's own `licznik=<n>` param IS the output. `handle()` rewrites
    just that param in place and returns a `raw=True` PageWrite whose body is
    the full page text with only the template's span replaced.

    Assumes one `{{Instalacje skryptu}}` invocation per page, same as every
    other handler assumes one managed template per page.
    """

    template_name = "Instalacje skryptu"

    def handle(self, site, page, params, new_only=False):
        path = params.get('ścieżka', '').strip()
        if not path:
            return [], None

        count, _pages = script_usage.count_installations(path)

        match = find_template_in_text(_TEMPLATE_START_RE, page.text)
        if match is None:
            return [], None
        _, _, start, end = match

        old_invocation = page.text[start:end]
        new_invocation = _splice_licznik(old_invocation, count)
        if new_invocation == old_invocation:
            return [], None

        new_text = page.text[:start] + new_invocation + page.text[end:]
        return [PageWrite(
            index=1,
            body=new_text,
            summary=f"[WikiZEIT] {self.template_name}: licznik={count}",
            raw=True,
        )], None
