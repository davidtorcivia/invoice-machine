"""The bot skill file must match the API it describes: bots follow it literally."""

import json
import re

from invoice_machine.main import app
from invoice_machine.skill_manifest import render_skill_manifest

SKILL = render_skill_manifest("https://example.test")


def _json_examples() -> list[dict]:
    return [json.loads(block) for block in re.findall(r"```json\n(.*?)```", SKILL, re.S)]


def _anonymous(path: str) -> str:
    """The path with its parameter names removed; the skill says {id} for invoice_id."""
    return re.sub(r"\{\w+\}", "{}", path)


def test_every_documented_endpoint_exists():
    documented = set(re.findall(r"^(GET|POST|PUT|DELETE) (/api/[^\s?]*)", SKILL, re.M))
    assert ("POST", "/api/invoices/{id}/payments") in documented

    served = {
        (method.upper(), _anonymous(path))
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    }
    missing = [
        (method, path)
        for method, path in sorted(documented)
        # The workflow examples use a literal id.
        if (method, _anonymous(re.sub(r"/\d+", "/{id}", path))) not in served
    ]
    assert missing == []


def test_email_examples_contain_line_breaks():
    """A double-escaped newline reaches clients as a literal backslash-n."""
    bodies = [
        value
        for example in _json_examples()
        for key, value in example.items()
        if key in ("body_template", "email_body_template")
    ]
    assert bodies
    assert all("\n" in body and "\\n" not in body for body in bodies)
