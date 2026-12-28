"""Icons as images: ``/api/v1/icons/<lucide name>.svg?color=<hex>`` (:mod:`grunt.utils.icons`)."""

from fastapi import HTTPException, Response

from grunt.api.router import GruntRouter
from grunt.utils.icons import icon_svg

# An <img> sends no token, and an icon is no secret.
router = GruntRouter(optional_auth=True)


@router.get("/icons/{name}.svg")
async def get_icon(name: str, color: str = "") -> Response:
    """The icon on a tinted tile."""
    svg = icon_svg(name, color)
    if svg is None:
        raise HTTPException(404)
    return Response(
        svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=604800"}
    )
