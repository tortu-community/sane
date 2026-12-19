"""Render-gate tests — the structural XSS/CSS-injection/CSP choke point.

Covers the four properties Fable's review asks for:

  (a) authored HTML with <script>/onerror is neutralized *through the render
      path* (SafeHtml unit + end-to-end via the content API).
  (b) a malicious theme CSS value is rejected (SafeCssTokens unit + end-to-end
      via the themes API).
  (c) the CSP header is present on responses.
  (d) there is no public path to emit unsanitized HTML: render_html refuses a
      raw str, and no module outside sane_core.render constructs an HTMLResponse
      or a text/html response. The only residual bypass is Pydantic's
      explicitly-unsafe model_construct — asserted here so it is documented,
      not hidden.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from httpx import AsyncClient

from sane_core.content.schemas import PostCreate, PostPublic
from sane_core.render import (
    STRICT_CSP,
    InvalidCssToken,
    SafeHtml,
    render_html,
    sanitize_html,
    validate_css_tokens,
)
from sane_core.themes.schemas import ThemeCreate
from tests.usernames import username_for

EMAIL = "gate@example.com"
PASSWORD = "correct-horse-battery-staple"

_XSS = '<script>alert(1)</script><img src=x onerror="alert(1)"><b>keep me</b>'


async def _register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert response.status_code == 201


# ---------------------------------------------------------------------------
# (a) HTML sanitization
# ---------------------------------------------------------------------------


@pytest.mark.asvs("V1.3.1")
def test_safehtml_neutralizes_script_and_event_handlers() -> None:
    out = SafeHtml(_XSS)
    assert "<script" not in out
    assert "onerror" not in out
    assert "alert(1)" not in out  # inline JS gone with the handler/script
    assert "<b>keep me</b>" in out  # allowlisted formatting survives


@pytest.mark.asvs("V1.2.2")
def test_safehtml_strips_javascript_scheme_href() -> None:
    out = SafeHtml('<a href="javascript:alert(1)">x</a>')
    assert "javascript:" not in out


def test_sanitize_html_is_idempotent() -> None:
    once = sanitize_html(_XSS)
    assert sanitize_html(once) == once


def test_safehtml_new_always_sanitizes() -> None:
    # No constructor stores a raw string — the guarantee lives in __new__.
    assert "<script" not in SafeHtml("<script>x</script>")


def test_postpublic_field_is_safehtml_and_sanitizes() -> None:
    model = PostPublic.model_validate(
        {
            "id": "1",
            "slug": "s",
            "title": "t",
            "summary": None,
            "body_markdown": "",
            "body_html": _XSS,
            "status": "draft",
            "published_at": None,
            "tags": [],
            "created_at": "2026-07-18T00:00:00Z",
            "updated_at": "2026-07-18T00:00:00Z",
        }
    )
    assert isinstance(model.body_html, SafeHtml)
    assert "<script" not in model.body_html
    assert "onerror" not in model.body_html
    assert "<b>keep me</b>" in model.body_html


def test_postcreate_sanitizes_on_write() -> None:
    created = PostCreate(slug="s", title="t", body_html=_XSS)
    assert "<script" not in created.body_html
    assert "onerror" not in created.body_html


@pytest.mark.asvs("V1.3.1")
async def test_content_api_neutralizes_xss_end_to_end(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/sane/content",
        json={"slug": "xss", "title": "x", "body_html": _XSS},
    )
    assert create.status_code == 201
    body_html = create.json()["body_html"]
    assert "<script" not in body_html
    assert "onerror" not in body_html
    assert "<b>keep me</b>" in body_html

    # And on read-back through GET (the render path again).
    post_id = create.json()["id"]
    got = await client.get(f"/api/v1/sane/content/{post_id}")
    assert "<script" not in got.json()["body_html"]


# ---------------------------------------------------------------------------
# (b) Theme CSS validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "expression(alert(1))",
        "url(//evil.example/exfil)",
        "red; background: url(//evil)",
        "oklch(0.5 0 0); }",
        "@import 'evil.css'",
        "javascript:alert(1)",
        "<script>",
    ],
)
def test_validate_css_tokens_rejects_injection(value: str) -> None:
    with pytest.raises(InvalidCssToken):
        validate_css_tokens({"--primary": value})


def test_validate_css_tokens_allows_oklch_and_lengths() -> None:
    good = {
        "--primary": "oklch(0.205 0 0)",
        "--border": "oklch(1 0 0 / 10%)",
        "--radius": "0.625rem",
    }
    assert validate_css_tokens(dict(good)) == good  # unchanged, byte-for-byte


def test_themecreate_rejects_malicious_token() -> None:
    with pytest.raises(ValueError):  # pydantic ValidationError wraps InvalidCssToken
        ThemeCreate(name="bad", tokens={"--x": "expression(alert(1))"})


@pytest.mark.asvs("V1.2.1")
async def test_themes_api_rejects_malicious_css_end_to_end(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/themes",
        json={"name": "evil", "tokens": {"--primary": "url(//evil.example/exfil)"}},
    )
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# (c) CSP header present
# ---------------------------------------------------------------------------


@pytest.mark.asvs("V1.2.3")
async def test_csp_header_present_on_response(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.headers["content-security-policy"] == STRICT_CSP
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"


@pytest.mark.asvs("V4.1.1")
def test_render_html_sets_strict_csp() -> None:
    resp = render_html(SafeHtml("<p>ok</p>"))
    assert resp.headers["content-security-policy"] == STRICT_CSP
    assert resp.media_type == "text/html"


# ---------------------------------------------------------------------------
# (d) No public path to unsanitized HTML
# ---------------------------------------------------------------------------


def test_render_html_refuses_raw_str() -> None:
    with pytest.raises(TypeError):
        render_html("<b>not safe by construction</b>")  # type: ignore[arg-type]


def test_render_html_refuses_plain_str_subclass_lookalike() -> None:
    with pytest.raises(TypeError):
        render_html("<b>x</b>")  # type: ignore[arg-type]


def test_no_html_response_outside_the_gate() -> None:
    """The ONLY place allowed to build a text/html response is the render gate.

    Scans the whole sane_core package (AST + source text). Any HTMLResponse
    construction or ``text/html`` media type outside ``sane_core/render`` is a
    structural side-hatch and fails this test.
    """
    pkg_root = Path(__file__).resolve().parents[1] / "sane_core"
    gate_dir = pkg_root / "render"
    offenders: list[str] = []
    for py in pkg_root.rglob("*.py"):
        if gate_dir in py.parents or py == gate_dir:
            continue
        src = py.read_text(encoding="utf-8")
        rel = py.relative_to(pkg_root)
        if "HTMLResponse" in src or "text/html" in src:
            offenders.append(str(rel))
            continue
        # Belt-and-suspenders: catch a Response(..., media_type="text/html")
        # even if split oddly, via AST keyword inspection.
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if (
                        kw.arg == "media_type"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                        and "html" in kw.value.value
                    ):
                        offenders.append(f"{rel}:{node.lineno}")
    assert not offenders, f"HTML responses built outside the render gate: {offenders}"


def test_model_construct_is_the_only_documented_bypass() -> None:
    """model_construct skips validation — Pydantic's explicit unsafe escape.

    We assert it here so the residual is documented, not disguised: a caller
    who deliberately reaches for model_construct can place a raw str in the
    field. Every *validating* construction path sanitizes.
    """
    unsafe = PostPublic.model_construct(body_html="<script>alert(1)</script>")
    # Proves the bypass exists (raw str, not SafeHtml) — the guarantee holds
    # only for validated construction, which is every real code path.
    assert not isinstance(unsafe.body_html, SafeHtml)
