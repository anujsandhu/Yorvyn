"""
YORVYN — PHASE 18.0: Indian Fashion Intelligence, Cultural Garment Taxonomy,
Textile Separation, Parametric 3D Draped Reconstruction, Dataset Audit & API Tests.
"""
from __future__ import annotations

import os
from typing import Any, Dict

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

from backend.app.main import app
from backend.app.core.security import UserContext, get_current_user
from backend.app.pipeline.training.indian_fashion_dataset import (
    IndianFashionDatasetCurator,
    _check_image_quality,
    _compute_dhash,
    _dhash_distance,
)
from backend.app.services.garments.fitting.universal_garment_fitting_engine import (
    universal_garment_fitting_engine,
)
from backend.app.services.garments.glb_exporter import glb_exporter
from backend.app.services.garments.intelligence.indian_fashion_taxonomy import (
    indian_fashion_taxonomy,
)
from backend.app.services.garments.reconstruction.engine_registry import (
    reconstruction_registry,
)
from backend.app.services.intelligence.indian_fashion_intelligence import (
    indian_fashion_intelligence,
)
from backend.app.services.intelligence.recommendation_taxonomy import (
    normalize_category_and_subcategory,
)


def _make_sample_garment_img(color=(160, 45, 55), zari_band: bool = False) -> Image.Image:
    img = Image.new("RGB", (224, 224), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 20, 184, 204], fill=color, outline=(255, 255, 255), width=2)
    if zari_band:
        draw.rectangle([40, 165, 184, 198], fill=(215, 175, 55))
    return img


def test_indian_taxonomy_covers_all_regional_and_modern_families():
    summary = indian_fashion_taxonomy.get_summary()
    expected_families = {
        "sarees_and_draped",
        "salwar_and_punjabi",
        "lehenga_and_bridal",
        "kurta_and_ethnic_upperwear",
        "mens_ethnic_and_draped",
        "northeast_indian",
        "himalayan_and_north",
        "western_and_central",
        "eastern_and_southern",
        "indian_modern_and_fusion",
    }
    assert expected_families.issubset(set(summary["macro_families"]))
    assert summary["total_indian_subcategories"] >= 110
    assert indian_fashion_taxonomy.data["cultural_pluralism_policy"]["non_essentialism"] is True

    # Spot-check regional, draped & fusion lookups
    for key in (
        "kanjivaram_saree", "patiala_suit", "chaniya_choli", "dhoti", "veshti",
        "assamese_mekhela_chador", "manipuri_phanek", "kashmiri_pheran", "ladakhi_goncha",
        "maharashtrian_nauvari", "pavadai_dhavani", "fusion_saree_gown", "dhoti_pants",
    ):
        assert indian_fashion_taxonomy.lookup_subcategory(key) is not None


def test_recommendation_taxonomy_preserves_western_and_adds_indian():
    assert normalize_category_and_subcategory("tops", "tshirt") == ("tops", "tshirt")
    assert normalize_category_and_subcategory("bottoms", "jeans") == ("bottoms", "jeans")
    assert normalize_category_and_subcategory("traditional", "kanjivaram_saree") == ("traditional", "kanjivaram_saree")
    assert normalize_category_and_subcategory(None, "assamese_mekhela_chador") == ("traditional", "assamese_mekhela_chador")


def test_distinct_indian_archetypes_construction_and_dhoti_not_trousers():
    # Dhoti & Veshti must be unstitched draped wraps, NOT trousers
    for sub, expected_arch in [
        ("patiala_suit", "salwar_suit"),
        ("chaniya_choli", "lehenga_flared"),
        ("kanjivaram_saree", "draped_saree"),
        ("assamese_mekhela_chador", "mekhela_chador"),
        ("kashmiri_pheran", "pheran_robe"),
        ("dhoti", "draped_dhoti"),
        ("veshti", "draped_veshti"),
        ("fusion_saree_gown", "draped_saree"),
    ]:
        res = indian_fashion_intelligence.analyze_garment(
            _make_sample_garment_img(),
            description=f"Detailed {sub.replace('_', ' ')}",
            subcategory_hint=sub,
        )
        assert res.construction.target_3d_archetype == expected_arch
        assert res.subcategory == sub
        assert res.textile.is_laboratory_composition is False

    dhoti_res = indian_fashion_intelligence.analyze_garment(
        _make_sample_garment_img((240, 238, 232)),
        description="Traditional unstitched cotton dhoti wrap with gold border",
        subcategory_hint="dhoti",
    )
    assert dhoti_res.canonical_category == "traditional"
    assert dhoti_res.construction.is_stitched is False
    assert dhoti_res.construction.is_draped is True
    assert dhoti_res.construction.construction_class == "unstitched"


def test_textile_separation_never_fabricates_lab_composition_or_confuses_pattern():
    zari_img = _make_sample_garment_img((140, 20, 30), zari_band=True)
    res = indian_fashion_intelligence.analyze_garment(
        zari_img,
        description="Handloom ikat woven bandhani tie-dye patterned saree with zari border",
        subcategory_hint="pochampally_saree",
    )
    assert res.textile.is_laboratory_composition is False
    assert res.textile.weaving_technique == "ikat_weaving"
    assert "bandhani" in res.textile.print_patterns
    assert res.textile.metallic_zari_score > 0.30
    assert any("zari" in d for d in res.textile.surface_decorations)


def test_occasion_decoupling_plain_saree_not_bridal_and_kurta_not_religious():
    plain_cotton_img = _make_sample_garment_img((110, 145, 165), zari_band=False)
    saree_res = indian_fashion_intelligence.analyze_garment(
        plain_cotton_img,
        description="Simple everyday printed Bengal tant cotton saree for office wear",
        subcategory_hint="tant_saree",
    )
    assert saree_res.cultural_context.is_bridal_indicator is False
    assert "bridal_wear" not in saree_res.cultural_context.occasions
    assert "everyday_wear" in saree_res.cultural_context.occasions

    kurta_res = indian_fashion_intelligence.analyze_garment(
        plain_cotton_img,
        description="Casual straight cotton kurta for daily wear",
        subcategory_hint="straight_kurta",
    )
    assert kurta_res.cultural_context.is_ceremonial_indicator is False
    assert "religious_and_ceremonial" not in kurta_res.cultural_context.occasions

    bridal_img = _make_sample_garment_img((150, 15, 25), zari_band=True)
    lehenga_res = indian_fashion_intelligence.analyze_garment(
        bridal_img,
        description="Heavy zardozi embroidered bridal wedding velvet lehenga",
        subcategory_hint="bridal_lehenga",
    )
    assert lehenga_res.cultural_context.is_bridal_indicator is True
    assert "bridal_wear" in lehenga_res.cultural_context.occasions


@pytest.mark.parametrize(
    "subcategory,expected_panel",
    [
        ("kanjivaram_saree", "diagonal_pallu_drape"),
        ("assamese_mekhela_chador", "chador_diagonal_drape"),
        ("dhoti", "left_dhoti_drape"),
        ("veshti", "unstitched_veshti_wrap"),
        ("bridal_lehenga", "lehenga_kalidar_flared_skirt"),
        ("anarkali_suit", "lehenga_kalidar_flared_skirt"),
        ("kashmiri_pheran", "pheran_wool_body"),
        ("nehru_jacket", "nehru_vest_body"),
        ("kurta", "kurta_upper_torso"),
    ],
)
def test_indian_parametric_3d_reconstruction_fitting_and_glb(subcategory: str, expected_panel: str):
    eng = reconstruction_registry.get_engine("traditional", subcategory)
    rec = eng.reconstruct(category="traditional", subcategory=subcategory)
    assert rec.quality_report.is_manifold is True
    panel_names = {p.name for p in rec.panels}
    assert expected_panel in panel_names

    fitted, fit_res = universal_garment_fitting_engine.fit_garment(
        rec.mesh,
        category="traditional",
        subcategory=subcategory,
        avatar_profile_id="standard_175",
        fabric_type="silk",
        job_id=f"test_p18_{subcategory}",
    )
    assert fit_res.collision.penetration_count == 0
    assert fit_res.animation_deformation.normal_inversion_count == 0
    assert fit_res.animation_deformation.skinning_compliance_20_bones is True
    glb_bytes = glb_exporter.export(fitted, b"png", b"png", name=subcategory)
    assert glb_bytes[:4] == b"glTF"


def test_dataset_curation_quality_dhash_and_zero_leakage(tmp_path):
    img1 = _make_sample_garment_img((40, 90, 140), zari_band=True)
    img2 = _make_sample_garment_img((41, 91, 141), zari_band=True)
    assert _dhash_distance(_compute_dhash(img1), _compute_dhash(img2)) <= 4
    ok, meta = _check_image_quality(img1)
    assert ok is True and meta["passed"] is True

    # Small curator smoke run isolated to tmp_path
    curator = IndianFashionDatasetCurator()
    samples, report = curator.curate_from_local_sources(
        max_per_class=8,
        save_manifest_path=str(tmp_path / "indian_curated_smoke.json"),
    )
    if samples:
        assert report["split_sha256_leakage_count"] == 0
        assert report["total_curated_samples"] == len(samples)
        assert "commercial_training_permitted" in report["licensing_audit"]["ashraq/fashion-product-images-small"]


def test_multimodal_retrieval_and_api_routes():
    # Gallery similarity check
    q_img = _make_sample_garment_img((150, 30, 40), zari_band=True)
    e1 = indian_fashion_intelligence.encode_image(q_img)
    e2 = indian_fashion_intelligence.encode_image(_make_sample_garment_img((20, 120, 210), zari_band=False))
    if e1 is not None and e2 is not None:
        hits = indian_fashion_intelligence.retrieve_similar_garments(
            q_img,
            [("saree_match", {"sub": "kanjivaram_saree"}, e1), ("other", {"sub": "tshirt"}, e2)],
            top_k=2,
        )
        assert hits[0]["item_id"] == "saree_match"

    # Auth required when unauthenticated
    anon_client = TestClient(app)
    r_unauth = anon_client.get("/api/intelligence/indian-fashion/taxonomy")
    assert r_unauth.status_code in {401, 403}

    app.dependency_overrides[get_current_user] = lambda: UserContext(user_id="p18_user", email="p18@yorvyn.ai")
    try:
        client = TestClient(app)
        r_tax = client.get("/api/intelligence/indian-fashion/taxonomy")
        assert r_tax.status_code == 200
        assert r_tax.json()["macro_family_count"] >= 10

        r_ana = client.post(
            "/api/intelligence/indian-fashion/analyze",
            data={"description": "Assamese Muga silk Mekhela Chador two-piece wrap", "subcategory_hint": "assamese_mekhela_chador"},
        )
        assert r_ana.status_code == 200
        payload = r_ana.json()["result"]
        assert payload["macro_family"] == "northeast_indian"
        assert payload["construction"]["target_3d_archetype"] == "mekhela_chador"
        assert payload["textile"]["is_laboratory_composition"] is False
    finally:
        app.dependency_overrides.pop(get_current_user, None)
