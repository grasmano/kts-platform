"""The enrollment QR code is an image a browser can draw (found at the first real sign-in)."""

from urllib.parse import unquote
from xml.etree import ElementTree

from app.core.security import totp

SVG = "{http://www.w3.org/2000/svg}"


def test_the_qr_code_is_a_standalone_svg_image() -> None:
    uri = totp.provisioning_uri(totp.new_secret(), "admin")
    data = totp.qr_data_uri(uri)
    head, _, body = data.partition(",")
    assert head.startswith("data:image/svg+xml")
    root = ElementTree.fromstring(unquote(body))  # noqa: S314 - our own generated SVG
    # An <img> draws an SVG only in the SVG namespace; the HTML-inline form has none.
    assert root.tag == f"{SVG}svg"
    assert root.find(f".//{SVG}path") is not None
