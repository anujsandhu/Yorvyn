"""
YORVYN Phase 18.1 — Comprehensive Verification Suite for Indian Fashion Dataset Expansion,
Component Intelligence, Calibration, Multi-View Fusion, Evidence-Driven 3D Planning & APIs.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend.app.core.security import UserContext, get_current_user
from backend.app.main import app
from backend.app.pipeline.training.indian_fashion_acquisition import (
    ConsentRegistry,
    SOURCE_LICENSE_REGISTRY,
    UserContributionConsentRecord,
    evaluate_wikimedia_license,
)
from backend.app.pipeline.training.indian_fashion_dataset import _compute_dhash, _dhash_distance
from backend.app.pipeline.training.indian_fashion_dataset_v2 import (
    HumanReviewItem,
    HumanReviewQueue,
    IndianFashionDatasetCuratorV2,
)
from backend.app.pipeline.training.indian_fashion_training_v2 import _fit_temperature_on_val
from backend.app.services.garments.fitting.universal_garment_fitting_engine import universal_garment_fitting_engine
from backend.app.services.garments.glb_exporter import glb_exporter
from backend.app.services.garments.intelligence.indian_component_detector import indian_component_detector
from backend.app.services.garments.reconstruction.engine_registry import reconstruction_registry
from backend.app.services.intelligence.indian_fashion_intelligence import indian_fashion_intelligence
from backend.app.services.intelligence.indian_multiview_analyzer import (
    EvidenceDriven3DPlan,
    indian_multiview_analyzer,
)


def _synth_indian_photo(mode: str = "saree", w: int = 240, h: int = 320) -> Image.Image:
    img = Image.new("RGB", (w, h), (242, 240, 236))
    dr = ImageDraw.Draw(img)
    if mode == "saree":
        dr.polygon([(70, 30), (170, 30), (205, 300), (35, 300)], fill=(155, 22, 36))
        dr.line([(72, 42), (188, 210)], fill=(218, 175, 58), width=14)
        dr.rectangle([42, 268, 198, 298], fill=(218, 175, 58))
        for x in range(95, 146, 9):
            dr.line([(x, 150), (x, 295)], fill=(110, 12, 24), width=2)
    elif mode == "kurta_set":
        dr.rectangle([75, 28, 165, 195], fill=(45, 95, 148))
        dr.line([(120, 34), (120, 125)], fill=(235, 220, 160), width=4)
        # Bilateral lower salwar/churidar legs separated cleanly
        dr.rectangle([76, 198, 110, 304], fill=(235, 232, 220))
        dr.rectangle([130, 198, 164, 304], fill=(235, 232, 220))
    elif mode == "kurti_short":
        dr.rectangle([68, 55, 172, 215], fill=(60, 130, 110))
        dr.line([(120, 62), (120, 128)], fill=(230, 220, 195), width=3)
    elif mode == "dhoti":
        dr.polygon([(70, 90), (170, 90), (160, 295), (80, 295)], fill=(246, 246, 242))
        dr.rectangle([80, 275, 160, 293], fill=(210, 168, 56))
    return img


def test_license_governance_and_consent_revocation(tmp_path):
    assert evaluate_wikimedia_license("CC BY-SA 4.0")["commercial_training_permitted"] is True
    assert evaluate_wikimedia_license("CC0")["commercial_training_permitted"] is True
    assert evaluate_wikimedia_license("CC BY-NC 4.0")["commercial_training_permitted"] is False
    assert evaluate_wikimedia_license("CC BY-ND 4.0")["commercial_training_permitted"] is False
    assert evaluate_wikimedia_license("All rights reserved")["commercial_training_permitted"] is False
    assert SOURCE_LICENSE_REGISTRY["ashraq/fashion-product-images-small"].commercial_training_permitted is False
    assert SOURCE_LICENSE_REGISTRY["wikimedia_commons"].commercial_training_permitted is True

    # User consent opt-in + revocation deletes local asset
    sample_img = tmp_path / "user_saree.jpg"
    _synth_indian_photo("saree").save(sample_img)
    reg = ConsentRegistry(registry_path=tmp_path / "consent.json")
    rec = UserContributionConsentRecord(
        contribution_id="c_001",
        contributor_id="u_abc",
        asset_sha256="deadbeef",
        image_path=str(sample_img),
        upload_consent_granted=True,
        model_training_consent_granted=False,
    )
    reg.register_contribution(rec)
    assert reg.is_training_permitted("c_001") is False

    rec2 = UserContributionConsentRecord(
        contribution_id="c_002",
        contributor_id="u_abc",
        asset_sha256="cafebabe",
        image_path=str(sample_img),
        upload_consent_granted=True,
        model_training_consent_granted=True,
    )
    reg.register_contribution(rec2)
    assert reg.is_training_permitted("c_002") is True
    rev = reg.revoke_and_delete("c_002")
    assert rev["revoked"] is True and rev["deleted_file"] is True
    assert reg.is_training_permitted("c_002") is False
    assert not sample_img.exists()


def test_dataset_v2_curation_group_split_and_readiness_matrix(tmp_path):
    curator = IndianFashionDatasetCuratorV2()
    samples, report = curator.curate_v2(
        max_per_ashraq_class=10,
        include_ashraq=True,
        include_wikimedia=False,
        include_local_phase13=True,
        commercial_only=False,
        save_manifest_path=tmp_path / "v2_manifest.json",
        save_review_path=tmp_path / "review.json",
        save_readiness_path=tmp_path / "readiness.json",
    )
    assert report["split_sha256_leakage_count"] == 0
    assert report["split_group_leakage_count"] == 0
    assert report["readiness_matrix"]["total_classes_tracked"] >= 16

    if samples:
        dumped = samples[0][0].model_dump()
        for required_key in (
            "sample_id", "original_asset_id", "sha256", "dimensions", "source",
            "license", "commercial_training_permitted", "consent_status",
            "garment_category", "subcategory", "construction_type",
            "fabric_appearance", "garment_components", "view_angle",
            "image_quality", "occlusion", "annotation_confidence",
            "annotation_provenance", "dataset_version", "source_group_id",
        ):
            assert required_key in dumped

    q = HumanReviewQueue(tmp_path / "rq.json")
    q.add(HumanReviewItem(sample_id="x1", probe_class="mekhela_chador", proposed_subcategory="assamese_mekhela_chador", reason="ambiguous motif", source="wikimedia_commons"))
    q.save()
    assert q.resolve_item("x1", approved=True, note="verified by textile specialist") is True


def test_component_intelligence_never_fabricates_hidden_parts():
    # Saree detection without fabricating underskirt when occluded
    saree_rep = indian_component_detector.detect(_synth_indian_photo("saree"), subcategory="banarasi_saree", macro_family="sarees_and_draped")
    assert saree_rep.garment_family == "saree"
    assert "underskirt" in saree_rep.not_observed_component_ids
    assert saree_rep.zari_or_border_detected is True

    # Absent image -> all components NOT_OBSERVED, zero boxes fabricated
    none_rep = indian_component_detector.detect(None, subcategory="kurta", macro_family="kurta_and_ethnic_upperwear")
    assert none_rep.observed_component_ids == []
    assert all(c.bbox_norm is None and c.visibility_state == "NOT_OBSERVED" for c in none_rep.components)


def test_hierarchical_kurta_disambiguation_draped_separation_and_abstention():
    # Kurta set separated cleanly from standalone kurti
    res_set = indian_fashion_intelligence.analyze_garment(
        _synth_indian_photo("kurta_set"),
        description="Embroidered cotton kurta set with palazzo pants and dupatta",
    )
    assert res_set.macro_family in {"salwar_and_punjabi", "kurta_and_ethnic_upperwear"}
    assert res_set.subcategory in {"kurta_pajama", "punjabi_salwar_suit", "palazzo_suit", "salwar_suit"}
    assert "stage_1_global_family" in res_set.hierarchical_stages
    assert "stage_7_uncertainty_status" in res_set.hierarchical_stages

    # Dhoti never collapsed into Western trousers
    res_dhoti = indian_fashion_intelligence.analyze_garment(
        _synth_indian_photo("dhoti"),
        subcategory_hint="dhoti",
        description="Traditional white cotton unstitched dhoti with kasavu gold border",
    )
    assert res_dhoti.construction.construction_class == "unstitched"
    assert res_dhoti.canonical_category != "bottoms"

    # Zero-evidence abstention: never fabricates high confidence
    res_empty = indian_fashion_intelligence.analyze_garment(None)
    assert res_empty.uncertainty_status == "INSUFFICIENT_EVIDENCE"
    assert res_empty.requires_confirmation is True

    # Textile laboratory separation across all techniques
    tex = indian_fashion_intelligence.analyze_textile(
        _synth_indian_photo("saree"),
        description="Pure silk Banarasi zardozi gota patti gota_patti kalamkari velvet organza",
        subcategory="banarasi_saree",
    )
    assert tex.is_laboratory_composition is False
    assert "zardozi" in tex.surface_decorations


def test_temperature_calibration_reduces_or_matches_val_nll():
    import torch
    import torch.nn.functional as F

    logits = torch.tensor([[3.5, 0.1, 0.1], [0.2, 3.2, 0.1], [3.0, 2.2, 0.1]], dtype=torch.float32)
    labels = torch.tensor([0, 1, 1], dtype=torch.long)
    t_opt = _fit_temperature_on_val(logits, labels)
    nll_raw = float(F.cross_entropy(logits, labels).item())
    nll_cal = float(F.cross_entropy(logits / t_opt, labels).item())
    assert nll_cal <= nll_raw + 1e-6


def test_multiview_crop_rejection_contradiction_and_evidence_3d_plan():
    front = _synth_indian_photo("saree")
    cropped = front.crop((10, 10, front.width - 10, front.height - 10))
    crop_res = indian_multiview_analyzer.analyze_multiview(
        [("v1", front, "front"), ("v2_crop", cropped, None)],
        subcategory_hint="kanjivaram_saree",
    )
    assert crop_res.crop_duplicates_rejected >= 1
    assert crop_res.independent_views_used == 1
    assert crop_res.posterior_surface_status == "NOT_OBSERVED"
    assert crop_res.reconstruction_plan.reconstruction_fidelity_tier == "image_derived"

    # Contradictory macro inputs flagged cleanly
    rear_distinct = Image.new("RGB", (240, 320), (20, 40, 200))
    contradict = indian_multiview_analyzer.analyze_multiview(
        [("f", front, "front"), ("b", rear_distinct, "back")],
    )
    assert contradict.contradiction_detected is True
    assert contradict.evidence_status == "CONTRADICTED"

    # Evidence-driven 3D reconstruction tier propagation + collision safety
    plan = EvidenceDriven3DPlan(
        reconstruction_fidelity_tier="multi_view_validated",
        target_3d_archetype="draped_saree",
        draping_path="nivi",
        back_geometry_evidence_status="OBSERVED",
    )
    eng = reconstruction_registry.get_engine("traditional", "kanjivaram_saree")
    out = eng.reconstruct(category="traditional", subcategory="kanjivaram_saree", evidence_plan=plan)
    assert out.provenance == "multi_view_validated"
    assert out.quality_report.is_manifold is True
    fitted, fit_res = universal_garment_fitting_engine.fit_garment(
        out.mesh, category="traditional", subcategory="kanjivaram_saree", avatar_profile_id="standard_175", fabric_type="silk", job_id="p181_saree"
    )
    assert fit_res.collision.penetration_count == 0
    assert glb_exporter.export(fitted, b"png", b"png", name="saree_v2")[:4] == b"glTF"


def test_owner_isolated_retrieval_and_authenticated_api():
    img = _synth_indian_photo("saree")
    emb = indian_fashion_intelligence.encode_image(img)
    if emb is not None:
        gallery = [
            ("public_saree", {"owner_id": None, "is_private_upload": False, "commercial_training_permitted": True, "region": "South India"}, emb),
            ("private_user_a", {"owner_id": "user_A", "is_private_upload": True, "commercial_training_permitted": False, "region": "South India"}, emb),
        ]
        # User B must NEVER retrieve User A's private wardrobe upload
        hits_b = indian_fashion_intelligence.retrieve_similar_garments(
            query_image=img,
            query_text="South India silk saree",
            gallery_embeddings=gallery,
            requester_owner_id="user_B",
            filters={"region": "South India"},
            commercial_only=True,
        )
        assert [h["item_id"] for h in hits_b] == ["public_saree"]

    # Auth required + backward-compatible response shape
    anon = TestClient(app)
    assert anon.post("/api/intelligence/indian-fashion/analyze", data={"description": "saree"}).status_code in {401, 403}

    app.dependency_overrides[get_current_user] = lambda: UserContext(user_id="test_user_p181", email="p181@yorvyn.local")
    try:
        client = TestClient(app)
        resp = client.post(
            "/api/intelligence/indian-fashion/analyze",
            data={"description": "Assamese Muga mekhela chador", "subcategory_hint": "assamese_mekhela_chador"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["result"]["macro_family"] == "northeast_indian"
        assert "dataset_provenance_policy" in body
        assert body["dataset_provenance_policy"]["private_uploads_excluded_from_training"] is True
    finally:
        app.dependency_overrides.clear()
