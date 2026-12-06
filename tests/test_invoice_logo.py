"""The business's logo on the invoice PDF: drawn from the platform's own uploads, never fetched, and never able to stop an invoice."""
import io

import pytest

from app.services import invoice_logo
from tests.pay_support import india_gst, world  # noqa: F401
from tests.test_pay_invoices import API, paid

TEMPLATES = f"{API}/templates"


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    """The upload folder, in a temporary directory."""
    monkeypatch.setattr("app.services.generic_upload_service.generic_upload_root", lambda: tmp_path)
    (tmp_path / "invoices").mkdir()
    return tmp_path / "invoices"


def png(path, size=(200, 80), color=(200, 30, 30, 255)):
    from PIL import Image

    Image.new("RGBA", size, color).save(path, format="PNG")
    return path


def images_in(pdf: bytes) -> int:
    fitz = pytest.importorskip("fitz")
    return sum(len(page.get_images()) for page in fitz.open(stream=pdf, filetype="pdf"))


def invoice_pdf(world):
    payment = paid(world)
    resp = world.as_user(world.people.priya).get(f"{API}/{payment['invoice_id']}/download")
    assert resp.status_code == 200 and resp.content.startswith(b"%PDF")
    return resp.content


def save_logo(world, url):
    resp = world.as_user(world.people.asha).put(TEMPLATES, json={"logo_url": url})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_an_uploaded_logo_is_drawn_on_the_invoice_pdf(world, uploads):
    india_gst(world)
    png(uploads / "logo.png")
    assert images_in(invoice_pdf(world)) == 0                                                    # no logo yet: none drawn

    saved = save_logo(world, "/api/v1/uploads/invoices/logo.png")                                # the url POST /uploads/ returns
    assert saved["logo_url"] == "/api/v1/uploads/invoices/logo.png" and saved["logo_status"] == "ok"
    assert world.as_user(world.people.asha).get(TEMPLATES).json()["logo_status"] == "ok"
    assert images_in(invoice_pdf(world)) == 1

    save_logo(world, "https://api.example.test/api/v1/uploads/invoices/logo.png?v=2")           # the same file by its full address on this site
    assert images_in(invoice_pdf(world)) == 1


def test_a_logo_that_cannot_be_drawn_says_why_and_never_blocks_the_invoice(world, uploads, monkeypatch):
    india_gst(world)

    def no_network(*args, **kwargs):
        raise AssertionError("the PDF must never fetch a logo over the network")

    monkeypatch.setattr("requests.get", no_network)
    monkeypatch.setattr("requests.request", no_network)
    (uploads / "notes.png").write_bytes(b"this is not a picture")
    (uploads / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'/>")
    png(uploads / "huge.png", size=(4001, 2))
    png(uploads.parent.parent / "secret.png")                                                   # outside the upload root (uploads.parent)
    cases = {
        "https://cdn.example.test/logo.png": "external_url_not_rendered",
        "/static/logo.png": "external_url_not_rendered",
        "/api/v1/uploads/invoices/missing.png": "file_not_found",
        "/api/v1/uploads/invoices/notes.png": "unsupported_format",
        "/api/v1/uploads/invoices/logo.svg": "unsupported_format",
        "/api/v1/uploads/invoices/huge.png": "too_large",
        "/api/v1/uploads/../secret.png": "file_not_found",                                        # a real picture OUTSIDE the upload folder: never read
        "/api/v1/uploads/../../secret.png": "external_url_not_rendered",                          # not an upload address at all
    }
    for url, status in cases.items():
        assert save_logo(world, url)["logo_status"] == status, url
        assert images_in(invoice_pdf(world)) == 0, url                                           # the invoice is still made, without a logo


def test_the_logo_loader_reduces_and_keeps_the_proportions(uploads):
    from PIL import Image

    png(uploads / "wide.png", size=(1800, 300))
    data, status = invoice_logo.load("/api/v1/uploads/invoices/wide.png")
    assert status == "ok"
    width, height = Image.open(io.BytesIO(data)).size
    assert width <= 600 and height <= 240 and round(width / height, 1) == 6.0
    assert invoice_logo.load(None) == (None, "none") and invoice_logo.load("   ") == (None, "none")
