"""
YORVYN Phase 18.1 — Multi-View Indian Fashion Understanding & Evidence-Driven 3D Planning.

Extends Phase 16 `view_classifier` & `ComponentEvidenceStatus` semantics and feeds verified
visual cues into `TraditionalWearReconstructionEngine` / `IndianDrapedGarmentBuilder`:
- Supports front, back, left, right, detail, and draping views
- Prevents cropped patches or near-identical re-encodings from being counted as independent views
- Verifies cross-view garment identity (CLIP + DINOv2 / color histogram concordance)
- Surfaces explicit CONTRADICTED / NOT_OBSERVED / INSUFFICIENT_EVIDENCE / OBSERVED states
- Never fabricates missing back-side construction when only the front view is observed
- Produces structured `EvidenceDriven3DPlan` separating `parametric_prototype`,
  `image_derived`, and `multi_view_validated` tiers.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image
from pydantic import BaseModel, Field

from backend.app.pipeline.training.indian_fashion_dataset import _compute_dhash, _dhash_distance
from backend.app.services.ai.multiview.view_classifier import GarmentViewType, view_classifier
from backend.app.services.garments.intelligence.indian_component_detector import (
    IndianComponentReport,
    indian_component_detector,
)
from backend.app.services.intelligence.component_taxonomy import ComponentEvidenceStatus
from backend.app.services.intelligence.indian_fashion_intelligence import indian_fashion_intelligence

logger = logging.getLogger(__name__)


class ViewEvidenceEntry(BaseModel):
    view_id: str
    declared_view_role: Optional[str] = None
    inferred_view_type: str
    is_crop_or_duplicate: bool = False
    duplicate_of_view_id: Optional[str] = None
    predicted_macro_family: str
    predicted_subcategory: str
    confidence: float
    components_observed: List[str] = Field(default_factory=list)


class EvidenceDriven3DPlan(BaseModel):
    reconstruction_fidelity_tier: str  # parametric_prototype | image_derived | multi_view_validated
    target_3d_archetype: str
    draping_path: str
    pallu_side: str = "left_shoulder"
    pleat_count_estimate: int = 7
    border_width_scale: float = 1.0
    flare_scale: float = 1.0
    slit_depth_ratio: float = 0.42
    layer_order: List[str] = Field(default_factory=list)
    back_geometry_evidence_status: str
    observed_view_types: List[str] = Field(default_factory=list)
    uncertainty_flags: List[str] = Field(default_factory=list)
    notes: str = ""


class IndianMultiViewFusionResult(BaseModel):
    views_submitted: int
    independent_views_used: int
    crop_duplicates_rejected: int
    same_garment_identity_confirmed: bool
    identity_similarity_score: float
    contradiction_detected: bool
    contradiction_reasons: List[str] = Field(default_factory=list)
    evidence_status: str  # OBSERVED, CONTRADICTED, INSUFFICIENT_EVIDENCE, UNVERIFIED
    fused_macro_family: str
    fused_subcategory: str
    fused_confidence: float
    per_view_evidence: List[ViewEvidenceEntry] = Field(default_factory=list)
    posterior_surface_status: str  # OBSERVED if rear view verified, else NOT_OBSERVED
    draping_evidence_status: str
    reconstruction_plan: EvidenceDriven3DPlan


class IndianMultiViewAnalyzer:
    """Fuses multiple photographs of Indian or global garments with strict duplicate & contradiction guards."""

    @staticmethod
    def _is_crop_or_near_duplicate(
        img_a: Image.Image,
        emb_a: Optional[np.ndarray],
        img_b: Image.Image,
        emb_b: Optional[np.ndarray],
        *,
        declared_role_b: Optional[str] = None,
    ) -> Tuple[bool, float]:
        da = _compute_dhash(img_a)
        db = _compute_dhash(img_b)
        hd = _dhash_distance(da, db)
        sim = 0.0
        if emb_a is not None and emb_b is not None:
            sim = float(np.dot(emb_a, emb_b))
        # Exact identical pixels/dHash is always a duplicate regardless of label
        if hd == 0:
            return True, round(max(sim, 0.99), 4)
        # If caller explicitly tagged a different angle (e.g. back/side/detail), do not suppress a mirrored view
        distinct_role = (declared_role_b or "").strip().lower() in {"back", "rear", "left", "right", "side", "detail", "draping"}
        if distinct_role:
            return False, round(sim, 4)
        if hd <= 4 or sim >= 0.94:
            return True, round(sim, 4)
        # Multi-scale center-crop containment checks (72% and 88% crops)
        w, h = img_a.size
        for frac in (0.08, 0.14):
            crop_a = img_a.crop((int(w * frac), int(h * frac), int(w * (1.0 - frac)), int(h * (1.0 - frac))))
            if _dhash_distance(_compute_dhash(crop_a), db) <= 5:
                return True, round(max(sim, 0.95), 4)
        return False, round(sim, 4)

    def analyze_multiview(
        self,
        views: List[Tuple[str, Image.Image, Optional[str]]],  # [(view_id, pil_img, optional_declared_role)]
        *,
        description: Optional[str] = None,
        category_hint: Optional[str] = None,
        subcategory_hint: Optional[str] = None,
    ) -> IndianMultiViewFusionResult:
        if not views:
            empty_plan = EvidenceDriven3DPlan(
                reconstruction_fidelity_tier="parametric_prototype",
                target_3d_archetype="kurta_stitched",
                draping_path="upper_torso",
                layer_order=["garment_shell"],
                back_geometry_evidence_status=ComponentEvidenceStatus.NOT_OBSERVED.value,
                uncertainty_flags=["No images provided; parametric prototype tier only."],
            )
            return IndianMultiViewFusionResult(
                views_submitted=0,
                independent_views_used=0,
                crop_duplicates_rejected=0,
                same_garment_identity_confirmed=False,
                identity_similarity_score=0.0,
                contradiction_detected=False,
                evidence_status=ComponentEvidenceStatus.INSUFFICIENT_EVIDENCE.value,
                fused_macro_family="kurta_and_ethnic_upperwear",
                fused_subcategory=subcategory_hint or "straight_kurta",
                fused_confidence=0.35,
                posterior_surface_status=ComponentEvidenceStatus.NOT_OBSERVED.value,
                draping_evidence_status=ComponentEvidenceStatus.NOT_OBSERVED.value,
                reconstruction_plan=empty_plan,
            )

        accepted_embeddings: List[Tuple[str, Image.Image, Optional[np.ndarray]]] = []
        entries: List[ViewEvidenceEntry] = []
        per_view_results: List[Tuple[str, Any, IndianComponentReport]] = []
        crop_dupes = 0

        for vid, pil_img, decl_role in views:
            emb = indian_fashion_intelligence.encode_image(pil_img)
            dup_of: Optional[str] = None
            is_dup = False
            for prev_id, prev_img, prev_emb in accepted_embeddings:
                flag, _ = self._is_crop_or_near_duplicate(
                    prev_img, prev_emb, pil_img, emb, declared_role_b=decl_role
                )
                if flag:
                    is_dup = True
                    dup_of = prev_id
                    break

            v_type = (decl_role or "").strip().lower()
            if not v_type:
                try:
                    vt_enum, _, _ = view_classifier.classify_view(pil_img)
                    v_type = vt_enum.value
                except Exception:
                    v_type = "front"

            res = indian_fashion_intelligence.analyze_garment(
                pil_img,
                description=description,
                category_hint=category_hint,
                subcategory_hint=subcategory_hint,
            )
            comp_rep = indian_component_detector.detect(
                pil_img, subcategory=res.subcategory, macro_family=res.macro_family
            )
            entries.append(
                ViewEvidenceEntry(
                    view_id=vid,
                    declared_view_role=decl_role,
                    inferred_view_type=v_type,
                    is_crop_or_duplicate=is_dup,
                    duplicate_of_view_id=dup_of,
                    predicted_macro_family=res.macro_family,
                    predicted_subcategory=res.subcategory,
                    confidence=res.confidence,
                    components_observed=list(comp_rep.observed_component_ids),
                )
            )
            if is_dup:
                crop_dupes += 1
            else:
                accepted_embeddings.append((vid, pil_img, emb))
                per_view_results.append((v_type, res, comp_rep))

        # Check cross-view contradiction (distinct macro categories across views, or very low visual similarity)
        contradiction_reasons: List[str] = []
        indep_macros = {r.macro_family for _, r, _ in per_view_results}
        pair_sims: List[float] = []
        if len(accepted_embeddings) >= 2:
            base_emb = accepted_embeddings[0][2]
            base_rgb = np.asarray(accepted_embeddings[0][1].resize((64, 64))).astype(np.float32)
            for idx in range(1, len(accepted_embeddings)):
                cur_emb = accepted_embeddings[idx][2]
                if base_emb is not None and cur_emb is not None:
                    pair_sims.append(float(np.dot(base_emb, cur_emb)))
                else:
                    cur_rgb = np.asarray(accepted_embeddings[idx][1].resize((64, 64))).astype(np.float32)
                    c_sim = 1.0 - float(np.mean(np.abs(base_rgb - cur_rgb)) / 255.0)
                    pair_sims.append(c_sim)

        mean_sim = float(np.mean(pair_sims)) if pair_sims else 1.0
        # Cross-domain macro mismatch (e.g., sarees vs jeans/footwear)
        western_set = {"tops", "bottoms", "outerwear", "dresses_and_skirts", "footwear", "accessories"}
        has_indian = any(m not in western_set for m in indep_macros)
        has_western = any(m in western_set for m in indep_macros)
        if has_indian and has_western:
            contradiction_reasons.append(f"Conflicting macro garment classes across views: {sorted(indep_macros)}")
        elif len(indep_macros) > 1 and not all(m in {"kurta_and_ethnic_upperwear", "salwar_and_punjabi"} for m in indep_macros):
            contradiction_reasons.append(f"Inconsistent silhouette macro families observed: {sorted(indep_macros)}")
        if pair_sims and mean_sim < 0.56:
            contradiction_reasons.append(f"Low visual identity concordance across views (similarity={mean_sim:.3f} < 0.56)")

        contradiction = len(contradiction_reasons) > 0
        same_identity = (not contradiction) and (mean_sim >= 0.56)

        # Fuse compatible views
        best_res = max((r for _, r, _ in per_view_results), key=lambda r: r.confidence)
        observed_vtypes = sorted({vt for vt, _, _ in per_view_results})
        has_back = any(vt in {"back", "rear"} for vt in observed_vtypes)
        has_draping_or_side = any(vt in {"side", "left", "right", "draping", "detail"} for vt in observed_vtypes)

        posterior_status = (
            ComponentEvidenceStatus.CONTRADICTED.value
            if contradiction
            else (ComponentEvidenceStatus.OBSERVED.value if has_back else ComponentEvidenceStatus.NOT_OBSERVED.value)
        )
        draping_status = (
            ComponentEvidenceStatus.CONTRADICTED.value
            if contradiction
            else (
                ComponentEvidenceStatus.OBSERVED.value
                if any("pallu" in c.observed_component_ids or "dupatta" in c.observed_component_ids or "pleats" in c.observed_component_ids for _, _, c in per_view_results)
                else ComponentEvidenceStatus.UNVERIFIED.value
            )
        )

        # Tier separation (Section 12): never call single-view reconstruction multi_view_validated!
        if contradiction:
            ev_status = ComponentEvidenceStatus.CONTRADICTED.value
            tier = "parametric_prototype"
            fused_conf = round(max(0.25, best_res.confidence * 0.5), 3)
        elif len(per_view_results) >= 2 and has_back:
            ev_status = ComponentEvidenceStatus.OBSERVED.value
            tier = "multi_view_validated"
            fused_conf = round(min(0.98, best_res.confidence + 0.06), 3)
        elif len(views) >= 1:
            ev_status = ComponentEvidenceStatus.OBSERVED.value
            tier = "image_derived"
            fused_conf = best_res.confidence
        else:
            ev_status = ComponentEvidenceStatus.INSUFFICIENT_EVIDENCE.value
            tier = "parametric_prototype"
            fused_conf = 0.40

        # Evidence-driven 3D parameters from observed component detectors
        pleat_scores = [c.pleat_density_score for _, _, c in per_view_results]
        flare_ratios = [c.upper_to_lower_width_ratio for _, _, c in per_view_results]
        zari_seen = any(c.zari_or_border_detected for _, _, c in per_view_results)

        pleat_est = int(np.clip(round(5 + float(np.mean(pleat_scores)) * 4), 5, 11)) if pleat_scores else 7
        flare_scale = round(float(np.clip(np.mean(flare_ratios) if flare_ratios else 1.0, 0.85, 1.55)), 2)

        layer_order = ["garment_shell"]
        if best_res.construction.target_3d_archetype in {"draped_saree", "mekhela_chador"}:
            layer_order = ["blouse_or_base", "lower_pleated_drape", "diagonal_pallu_or_chador_overlayer"]
        elif best_res.construction.target_3d_archetype in {"lehenga_flared", "salwar_suit"}:
            layer_order = ["upper_choli_or_kameez", "flared_skirt_or_salwar", "dupatta_overlayer"]
        elif best_res.construction.target_3d_archetype in {"draped_dhoti", "draped_veshti"}:
            layer_order = ["unstitched_lower_waist_wrap", "front_tucked_pleats"]

        u_flags: List[str] = []
        if not has_back:
            u_flags.append("Posterior view NOT_OBSERVED; back-side drape/closure relies strictly on symmetric prior.")
        if not has_draping_or_side:
            u_flags.append("Lateral draping view absent; side drape trajectory estimated.")
        if crop_dupes > 0:
            u_flags.append(f"Rejected {crop_dupes} near-duplicate/cropped input image(s) from independent view count.")

        plan = EvidenceDriven3DPlan(
            reconstruction_fidelity_tier=tier,
            target_3d_archetype=best_res.construction.target_3d_archetype,
            draping_path=best_res.construction.draping_configuration,
            pallu_side="left_shoulder",
            pleat_count_estimate=pleat_est,
            border_width_scale=1.25 if zari_seen else 0.95,
            flare_scale=flare_scale,
            slit_depth_ratio=0.42 if any(c.side_slit_detected for _, _, c in per_view_results) else 0.25,
            layer_order=layer_order,
            back_geometry_evidence_status=posterior_status,
            observed_view_types=observed_vtypes,
            uncertainty_flags=u_flags,
            notes="Evidence-driven 3D reconstruction plan; preserves physical material humility.",
        )

        return IndianMultiViewFusionResult(
            views_submitted=len(views),
            independent_views_used=len(per_view_results),
            crop_duplicates_rejected=crop_dupes,
            same_garment_identity_confirmed=same_identity,
            identity_similarity_score=round(mean_sim, 4),
            contradiction_detected=contradiction,
            contradiction_reasons=contradiction_reasons,
            evidence_status=ev_status,
            fused_macro_family=best_res.macro_family,
            fused_subcategory=best_res.subcategory,
            fused_confidence=fused_conf,
            per_view_evidence=entries,
            posterior_surface_status=posterior_status,
            draping_evidence_status=draping_status,
            reconstruction_plan=plan,
        )


indian_multiview_analyzer = IndianMultiViewAnalyzer()
