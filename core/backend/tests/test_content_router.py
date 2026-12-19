"""End-to-end tests for /api/v1/sane/content/* routes."""

from __future__ import annotations

from httpx import AsyncClient

from sane_core.content.models import Media, Post, PostStatus, Tag
from tests.usernames import username_for

EMAIL = "writer@example.com"
PASSWORD = "correct-horse-battery-staple"


async def _register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert response.status_code == 201


# ---------------------------------------------------------------------------
# Auth enforcement
# ---------------------------------------------------------------------------


async def test_list_posts_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.get("/api/v1/sane/content")
    assert response.status_code == 401


async def test_create_post_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/sane/content",
        json={"slug": "x", "title": "x"},
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Posts CRUD
# ---------------------------------------------------------------------------


async def test_create_post_happy_path(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/sane/content",
        json={
            "slug": "hello-world",
            "title": "Hello, world",
            "summary": "A first post.",
            "body_markdown": "# Hi",
            "status": "draft",
            "tags": ["intro", "Ops"],
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["slug"] == "hello-world"
    assert body["title"] == "Hello, world"
    assert body["status"] == "draft"
    assert body["published_at"] is None
    # Tags are lowercased + deduped
    names = sorted(t["name"] for t in body["tags"])
    assert names == ["intro", "ops"]


async def test_create_post_duplicate_slug_returns_409(client: AsyncClient) -> None:
    await _register(client)
    await client.post(
        "/api/v1/sane/content",
        json={"slug": "dup", "title": "first"},
    )
    response = await client.post(
        "/api/v1/sane/content",
        json={"slug": "dup", "title": "second"},
    )
    assert response.status_code == 409


async def test_create_post_invalid_slug_pattern_returns_422(
    client: AsyncClient,
) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/sane/content",
        json={"slug": "Bad Slug With Spaces", "title": "x"},
    )
    assert response.status_code == 422


async def test_create_post_published_stamps_published_at(
    client: AsyncClient,
) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/sane/content",
        json={"slug": "live", "title": "x", "status": "published"},
    )
    assert response.status_code == 201
    assert response.json()["published_at"] is not None


async def test_list_posts_returns_only_owners(client: AsyncClient) -> None:
    await _register(client)
    await client.post("/api/v1/sane/content", json={"slug": "mine", "title": "x"})

    await client.post("/api/v1/auth/logout")
    client.cookies.clear()
    await client.post(
        "/api/v1/auth/register",
        json={"email": "other@example.com", "username": "other", "password": PASSWORD},
    )
    response = await client.get("/api/v1/sane/content")
    assert response.status_code == 200
    assert response.json() == []


async def test_get_post_by_id(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post("/api/v1/sane/content", json={"slug": "p", "title": "x"})
    post_id = create.json()["id"]
    response = await client.get(f"/api/v1/sane/content/{post_id}")
    assert response.status_code == 200
    assert response.json()["id"] == post_id


async def test_get_unknown_post_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.get("/api/v1/sane/content/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404


async def test_update_post_title_and_status(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post("/api/v1/sane/content", json={"slug": "p", "title": "old"})
    post_id = create.json()["id"]
    response = await client.patch(
        f"/api/v1/sane/content/{post_id}",
        json={"title": "new", "status": "published"},
    )
    assert response.status_code == 200
    assert response.json()["title"] == "new"
    assert response.json()["status"] == "published"
    assert response.json()["published_at"] is not None


async def test_update_post_slug_success(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post("/api/v1/sane/content", json={"slug": "old-slug", "title": "t"})
    post_id = create.json()["id"]
    response = await client.patch(
        f"/api/v1/sane/content/{post_id}",
        json={"slug": "new-slug"},
    )
    assert response.status_code == 200
    assert response.json()["slug"] == "new-slug"


async def test_update_post_slug_collision_returns_409(client: AsyncClient) -> None:
    await _register(client)
    await client.post("/api/v1/sane/content", json={"slug": "a", "title": "a"})
    other = await client.post("/api/v1/sane/content", json={"slug": "b", "title": "b"})
    response = await client.patch(
        f"/api/v1/sane/content/{other.json()['id']}",
        json={"slug": "a"},
    )
    assert response.status_code == 409


async def test_update_unknown_post_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.patch(
        "/api/v1/sane/content/00000000-0000-0000-0000-000000000000",
        json={"title": "x"},
    )
    assert response.status_code == 404


async def test_update_tags_replaces_set(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/sane/content",
        json={"slug": "t", "title": "t", "tags": ["a", "b"]},
    )
    post_id = create.json()["id"]
    response = await client.patch(
        f"/api/v1/sane/content/{post_id}",
        json={"tags": ["c"]},
    )
    names = [t["name"] for t in response.json()["tags"]]
    assert names == ["c"]


async def test_delete_post(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post("/api/v1/sane/content", json={"slug": "p", "title": "x"})
    post_id = create.json()["id"]
    response = await client.delete(f"/api/v1/sane/content/{post_id}")
    assert response.status_code == 204
    follow_up = await client.get(f"/api/v1/sane/content/{post_id}")
    assert follow_up.status_code == 404


async def test_delete_unknown_post_is_idempotent(client: AsyncClient) -> None:
    await _register(client)
    response = await client.delete("/api/v1/sane/content/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 204


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------


async def test_tags_list_returns_created_tags(client: AsyncClient) -> None:
    await _register(client)
    await client.post(
        "/api/v1/sane/content",
        json={"slug": "x", "title": "x", "tags": ["alpha", "beta"]},
    )
    response = await client.get("/api/v1/sane/content/tags")
    assert response.status_code == 200
    names = sorted(t["name"] for t in response.json())
    assert names == ["alpha", "beta"]


# ---------------------------------------------------------------------------
# Media
# ---------------------------------------------------------------------------


async def test_media_create_and_list(client: AsyncClient) -> None:
    await _register(client)
    created = await client.post(
        "/api/v1/sane/content/media",
        json={
            "filename": "hero.png",
            "mime_type": "image/png",
            "size_bytes": 12345,
            "url": "https://cdn.example.com/hero.png",
            "alt_text": "Hero",
        },
    )
    assert created.status_code == 201
    media_id = created.json()["id"]

    listed = await client.get("/api/v1/sane/content/media")
    assert listed.status_code == 200
    assert [m["id"] for m in listed.json()] == [media_id]

    deleted = await client.delete(f"/api/v1/sane/content/media/{media_id}")
    assert deleted.status_code == 204


async def test_media_delete_unknown_is_idempotent(client: AsyncClient) -> None:
    await _register(client)
    response = await client.delete(
        "/api/v1/sane/content/media/00000000-0000-0000-0000-000000000000"
    )
    assert response.status_code == 204


# ---------------------------------------------------------------------------
# Partial update paths (exercises service coverage on individual fields)
# ---------------------------------------------------------------------------


async def test_update_post_all_fields_individually(client: AsyncClient) -> None:
    """Exercise every `if payload.X is not None` branch in service.update_post."""
    await _register(client)
    create = await client.post(
        "/api/v1/sane/content",
        json={"slug": "x", "title": "t", "summary": "s", "body_markdown": "# a"},
    )
    post_id = create.json()["id"]
    updates = [
        {"summary": "new summary"},
        {"body_markdown": "# new body"},
        {"body_html": "<h1>rendered</h1>"},
    ]
    for payload in updates:
        response = await client.patch(f"/api/v1/sane/content/{post_id}", json=payload)
        assert response.status_code == 200
        for key, value in payload.items():
            assert response.json()[key] == value


async def test_create_post_reuses_existing_tag(client: AsyncClient) -> None:
    """Second post referencing an existing tag should reuse it, not create a duplicate."""
    await _register(client)
    await client.post(
        "/api/v1/sane/content",
        json={"slug": "first", "title": "x", "tags": ["shared"]},
    )
    await client.post(
        "/api/v1/sane/content",
        json={"slug": "second", "title": "y", "tags": ["shared"]},
    )
    tags = await client.get("/api/v1/sane/content/tags")
    names = [t["name"] for t in tags.json()]
    # "shared" should appear exactly once despite being referenced by two posts.
    assert names.count("shared") == 1


# ---------------------------------------------------------------------------
# __repr__ coverage
# ---------------------------------------------------------------------------


def test_post_tag_media_repr_is_informative() -> None:
    post = Post(
        id="p-1",
        owner_id="u-1",
        slug="hello",
        title="t",
        body_markdown="",
        body_html="",
        status=PostStatus.DRAFT,
    )
    tag = Tag(id="t-1", owner_id="u-1", name="x")
    media = Media(
        id="m-1",
        owner_id="u-1",
        filename="f.png",
        mime_type="image/png",
        url="https://x",
    )
    assert "hello" in repr(post)
    assert "x" in repr(tag)
    assert "f.png" in repr(media)
