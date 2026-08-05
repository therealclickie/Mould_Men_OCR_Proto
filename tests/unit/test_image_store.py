"""Unit tests for quote_intake.image_store (SPEC §13.1: content addressing,
manifest schema, delete-before-write; SC-7 idempotency)."""

import json

import pytest

from quote_intake.image_store import ImageStore
from quote_intake.models import ImageAsset, ImageRole
from tests.eml_builder import png_bytes, jpeg_bytes, heic_bytes


@pytest.fixture
def store(tmp_path) -> ImageStore:
    return ImageStore(tmp_path / "images")


# --- content addressing ----------------------------------------------------


class TestContentAddressing:
    def test_hash_is_sha256_first16(self, store, tmp_path):
        a = store.store_attachment("e1", png_bytes(100, 100, (10, 20, 30)),
                                   filename="x.png")
        import hashlib
        # recompute on the stored (normalized) file
        stored = (tmp_path / "images" / "e1" / a.stored_path.split("/")[-1]).read_bytes()
        assert a.hash == hashlib.sha256(stored).hexdigest()[:16]

    def test_path_format(self, store):
        a = store.store_attachment("e1", png_bytes(50, 50), filename="p.png")
        assert a.stored_path == f"images/e1/{a.hash}.png"
        assert (store.base_dir / "e1" / f"{a.hash}.png").exists()

    def test_same_content_same_hash(self, store):
        raw = png_bytes(80, 80, (1, 2, 3))
        a1 = store.store_attachment("e1", raw, filename="a.png")
        a2 = store.store_attachment("e1", raw, filename="b.png")
        assert a1.hash == a2.hash

    def test_different_content_different_hash(self, store):
        a1 = store.store_attachment("e1", png_bytes(80, 80, (1, 2, 3)), filename="a.png")
        a2 = store.store_attachment("e1", png_bytes(80, 80, (9, 8, 7)), filename="b.png")
        assert a1.hash != a2.hash


# --- role / provenance -----------------------------------------------------


class TestRoles:
    def test_attachment_role(self, store):
        a = store.store_attachment("e1", jpeg_bytes(100, 100), filename="ph.jpg")
        assert a.role == ImageRole.ATTACHMENT
        assert a.original_filename == "ph.jpg"
        assert a.source_file == "ph.jpg"

    def test_rendered_page_role(self, store):
        a = store.store_rendered_page_png("e1", png_bytes(200, 200),
                                          source_file="doc.pdf", page=2)
        assert a.role == ImageRole.RENDERED_PAGE
        assert a.page == 2
        assert a.source_file == "doc.pdf"
        assert a.stored_path.endswith(".png")

    def test_embedded_role(self, store):
        a = store.store_embedded("e1", png_bytes(150, 150),
                                 source_pdf="report.pdf", page=1, xref=7,
                                 bbox=[0.0, 0.0, 100.0, 100.0],
                                 original_format="png")
        assert a.role == ImageRole.PDF_EMBEDDED
        assert a.xref == 7
        assert a.page == 1
        assert a.bbox == [0.0, 0.0, 100.0, 100.0]
        assert a.source_file == "report.pdf"


# --- HEIC normalization ----------------------------------------------------


class TestHeicNormalization:
    def test_heic_converted_to_jpeg(self, store):
        a = store.store_attachment("e1", heic_bytes(120, 120), filename="p.heic")
        assert a.stored_path.endswith(".jpg")
        # file is a real JPEG
        stored = (store.base_dir / "e1" / a.stored_path.split("/")[-1]).read_bytes()
        assert stored[:3] == b"\xff\xd8\xff"
        assert a.width == 120 and a.height == 120


# --- manifest --------------------------------------------------------------


class TestManifest:
    def test_manifest_schema(self, store):
        a1 = store.store_attachment("e1", png_bytes(100, 100), filename="a.png")
        a2 = store.store_rendered_page_png("e1", png_bytes(200, 200),
                                           source_file="d.pdf", page=1)
        path = store.write_manifest("e1", [a1, a2])
        assert path.exists()
        m = store.read_manifest("e1")
        assert m["email_id"] == "e1"
        assert isinstance(m["images"], list)
        assert len(m["images"]) == 2
        for img in m["images"]:
            assert "hash" in img and "role" in img and "stored_path" in img
            assert "width" in img and "height" in img

    def test_manifest_sorted_for_stability(self, store):
        # store in non-sorted order, manifest should sort by (role, hash)
        a1 = store.store_attachment("e1", png_bytes(100, 100, (1, 1, 1)), filename="z.png")
        a2 = store.store_attachment("e1", png_bytes(100, 100, (2, 2, 2)), filename="a.png")
        m = store.read_manifest("e1") if store.write_manifest("e1", [a1, a2]) else {}
        hashes = [i["hash"] for i in m["images"]]
        assert hashes == sorted(hashes)

    def test_manifest_byte_stable(self, store):
        assets = [
            store.store_attachment("e1", png_bytes(100, 100, (1, 1, 1)), filename="a.png"),
            store.store_attachment("e1", png_bytes(100, 100, (2, 2, 2)), filename="b.png"),
        ]
        store.write_manifest("e1", assets)
        b1 = store.manifest_path("e1").read_bytes()
        store.write_manifest("e1", assets)
        b2 = store.manifest_path("e1").read_bytes()
        assert b1 == b2  # byte-identical on rewrite (SC-7)


# --- delete-before-write idempotency (SC-7) --------------------------------


class TestIdempotency:
    def test_reset_removes_old_files(self, store):
        store.store_attachment("e1", png_bytes(100, 100, (1, 1, 1)), filename="a.png")
        store.write_manifest("e1", [])
        assert store.email_dir("e1").exists()
        # reset deletes everything
        store.reset("e1")
        # dir recreated empty
        assert store.email_dir("e1").exists()
        assert list(store.email_dir("e1").iterdir()) == []

    def test_reprocess_no_orphans(self, store):
        # first run: store 3 images
        raws = [
            png_bytes(100, 100, (i, i, i)) for i in range(3)
        ]
        assets1 = [store.store_attachment("e1", r, filename=f"{i}.png")
                   for i, r in enumerate(raws)]
        store.write_manifest("e1", assets1)
        files1 = sorted(p.name for p in store.email_dir("e1").iterdir())
        # second run: reset and store only 2 (different) images
        store.reset("e1")
        assets2 = [
            store.store_attachment("e1", png_bytes(100, 100, (200, 200, 200)), filename="x.png"),
            store.store_attachment("e1", png_bytes(100, 100, (201, 201, 201)), filename="y.png"),
        ]
        store.write_manifest("e1", assets2)
        files2 = sorted(p.name for p in store.email_dir("e1").iterdir())
        # no orphans from first run
        assert "manifest.json" in files2
        img_files = [f for f in files2 if f != "manifest.json"]
        assert len(img_files) == 2
        # none of the first-run image hashes remain
        first_hashes = {a.hash + ".png" for a in assets1}
        assert not (set(img_files) & first_hashes)

    def test_reprocess_same_content_byte_identical(self, store):
        raw = png_bytes(100, 100, (5, 5, 5))
        a1 = store.store_attachment("e1", raw, filename="a.png")
        store.write_manifest("e1", [a1])
        m1 = store.manifest_path("e1").read_bytes()
        f1 = (store.base_dir / "e1" / a1.stored_path.split("/")[-1]).read_bytes()
        # second run
        store.reset("e1")
        a2 = store.store_attachment("e1", raw, filename="a.png")
        store.write_manifest("e1", [a2])
        m2 = store.manifest_path("e1").read_bytes()
        f2 = (store.base_dir / "e1" / a2.stored_path.split("/")[-1]).read_bytes()
        assert a1.hash == a2.hash
        assert f1 == f2
        assert m1 == m2
