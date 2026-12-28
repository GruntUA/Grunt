"""Installed apps get their icon as an image, and the route that draws it."""

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from grunt.site.doctypes.AppMenu.app_menu import default_color
from grunt.startup import app_install
from grunt.testkit import write_app_manifest
from grunt.utils.icons import _nodes, icon_svg, icon_url


@pytest.mark.asyncio
async def test_sync_app_info(ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(app_install.site_manager, "bench_dir", tmp_path)
    apps = tmp_path / "apps"
    write_app_manifest(apps / "with_menu", {"description": "Mail"}, icon="scan-line")
    write_app_manifest(apps / "no_menu", {"description": "Scans"}, icon="scan-line")
    write_app_manifest(apps / "bare")
    write_app_manifest(apps / "own_logo", icon="mail")
    (apps / "own_logo" / "public").mkdir()
    (apps / "own_logo" / "public" / "icon.svg").write_text("<svg/>")
    write_app_manifest(apps / "uploaded", icon="mail")
    for name in ("with_menu", "no_menu", "bare", "own_logo", "uploaded"):
        await ctx.new_doc("GruntInstalledApp", {"name": name, "title": name})
    await ctx.save_doc("GruntInstalledApp", "uploaded", {"image": "/api/v1/files/a.png"})
    await ctx.new_doc(
        "AppMenu",
        {"name": "with_menu", "label": "M", "app": "with_menu", "icon": "mail", "color": "#112233"},
    )

    await app_install.sync_app_info()

    async def info(name):
        doc = await ctx.get_doc("GruntInstalledApp", name)
        return doc.get("image"), doc.get("description") or ""

    assert await info("with_menu") == ("/api/v1/icons/mail.svg?color=112233", "Mail")
    assert await info("no_menu") == (icon_url("scan-line", default_color("no_menu")), "Scans")
    assert await info("bare") == (icon_url("package", default_color("bare")), "")
    assert (await info("own_logo"))[0] == "/assets/own_logo/icon.svg"
    assert (await info("uploaded"))[0] == "/api/v1/files/a.png"
    assert await app_install.sync_app_info() == []  # an unchanged migrate writes nothing


def test_every_icon_in_the_bundle_is_drawn():
    """All icons parse, so a new lucide bundle in another format fails here."""
    names = list(_nodes())
    assert len(names) > 1000
    kebab = {n: re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", n).lower() for n in names}
    drawn = [ET.fromstring(svg) for k in kebab.values() if (svg := icon_svg(k))]  # noqa: S314
    assert len(drawn) > 1000
    assert all(len(svg[1]) for svg in drawn)


@pytest.mark.asyncio
async def test_icon_route(client):
    ok = await client.get("/api/v1/icons/mail.svg?color=112233")
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("image/svg+xml")
    assert "#112233" in ok.text
    assert (await client.get("/api/v1/icons/no-such-icon.svg")).status_code == 404


def test_icon_svg_rejects_bad_input():
    assert icon_svg("no-such-icon") is None
    assert icon_svg('mail"><script>') is None
    assert "script" not in (icon_svg("mail", '"><script>') or "")


def test_the_framework_menu_icon_exists():
    menu = json.loads(
        (Path(app_install.__file__).parents[1] / "fixtures" / "grunt_workspace.json").read_text()
    )
    assert icon_svg(menu["icon"])
