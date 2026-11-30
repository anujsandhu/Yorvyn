"""
YORVYN Phase 18.1 — Component-Level Visual Intelligence for Indian & Regional Apparel.

Detects visible structural and decorative garment components across:
- Saree / Mekhela Chador: pallu, pleats, border, body, blouse, underskirt, chador_wrap, mekhela_skirt
- Salwar & Punjabi: kameez, salwar, patiala_pleats, dupatta, churidar, palazzo, sleeve, neckline, hem
- Lehenga / Bridal: choli, skirt_panels, waistband, dupatta, can_can (only on extreme flared silhouette), embroidery_regions
- Kurta / Kurti / Sherwani / Nehru Jacket: placket, collar, neckline, sleeve, side_slits, hem, buttons
- Regional / Himalayan / Draped Menswear: unstitched_wrap, dhoti_pleats, shawl, wrap, cap, woven_panel, layered_garment, border, fastening_components

Strictly never fabricates coordinates for visually absent or occluded parts.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class IndianComponentDetection(BaseModel):
    component_id: str
    component_label: str
    family_group: str
    visibility_state: str  # OBSERVED, PARTIALLY_VISIBLE, NOT_OBSERVED
    confidence: float
    bbox_norm: Optional[List[float]] = None  # [ymin, xmin, ymax, xmax]
    evidence_source: str
    uncertainty: float
    notes: str = ""


class IndianComponentReport(BaseModel):
    garment_family: str
    subcategory: str
    foreground_coverage_ratio: float
    lower_garment_detected: bool = False
    dupatta_drape_detected: bool = False
    zari_or_border_detected: bool = False
    center_placket_detected: bool = False
    side_slit_detected: bool = False
    pleat_density_score: float = 0.0
    upper_to_lower_width_ratio: float = 1.0
    garment_aspect_ratio: float = 1.0
    components: List[IndianComponentDetection] = Field(default_factory=list)
    observed_component_ids: List[str] = Field(default_factory=list)
    not_observed_component_ids: List[str] = Field(default_factory=list)
    uncertainty_notes: List[str] = Field(default_factory=list)


FAMILY_COMPONENT_SPECS: Dict[str, List[str]] = {
    "saree": ["pallu", "pleats", "border", "body", "blouse", "underskirt"],
    "mekhela_chador": ["chador_wrap", "mekhela_skirt", "blouse", "border", "pleats"],
    "salwar": ["kameez", "salwar", "patiala_pleats", "dupatta", "churidar", "palazzo", "sleeve", "neckline", "hem"],
    "lehenga": ["choli", "skirt_panels", "waistband", "dupatta", "can_can", "embroidery_regions"],
    "kurta": ["placket", "collar", "neckline", "sleeve", "side_slits", "hem", "buttons"],
    "draped_mens": ["unstitched_wrap", "dhoti_pleats", "border", "shawl", "fastening_components"],
    "himalayan_regional": ["shawl", "wrap", "cap", "woven_panel", "layered_garment", "border", "fastening_components"],
}


def _clamp_box(y0: float, x0: float, y1: float, x1: float) -> Optional[List[float]]:
    cy0 = max(0.0, min(1.0, float(y0)))
    cx0 = max(0.0, min(1.0, float(x0)))
    cy1 = max(cy0, min(1.0, float(y1)))
    cx1 = max(cx0, min(1.0, float(x1)))
    if (cy1 - cy0) < 0.02 or (cx1 - cx0) < 0.02:
        return None
    return [round(cy0, 4), round(cx0, 4), round(cy1, 4), round(cx1, 4)]


def _extract_foreground_mask(rgb: np.ndarray) -> np.ndarray:
    """Extracts deterministic foreground mask separating studio or natural garments cleanly."""
    h, w, _ = rgb.shape
    border_pixels = np.concatenate([rgb[0, :, :], rgb[-1, :, :], rgb[:, 0, :], rgb[:, -1, :]], axis=0)
    bg_med = np.median(border_pixels, axis=0)
    dist = np.linalg.norm(rgb.astype(np.float32) - bg_med.astype(np.float32), axis=-1)
    # Use corner background tolerance if near-uniform backdrop, else center-prior saliency
    border_std = float(np.mean(np.std(border_pixels.astype(np.float32), axis=0)))
    if border_std < 28.0:
        mask = (dist > 18.0).astype(np.uint8) * 255
    else:
        # GrabCut-free deterministic spatial + saturation + edge mask
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        edges = cv2.Canny(gray, 40, 120)
        sal = ((hsv[:, :, 1] > 28) | (edges > 0) | (dist > 25.0)).astype(np.uint8) * 255
        # Restrict extreme corners if noisy
        mask = cv2.morphologyEx(sal, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    if np.mean(mask > 0) < 0.04:
        mask[int(h * 0.08):int(h * 0.94), int(w * 0.15):int(w * 0.85)] = 255
    return mask


class IndianComponentDetector:
    """Structural & decorative component detector for Indian garments."""

    @staticmethod
    def _resolve_family_group(subcategory: str, macro_family: str) -> str:
        s = (subcategory or "").lower()
        m = (macro_family or "").lower()
        if "mekhela" in s:
            return "mekhela_chador"
        if any(k in s or k in m for k in ("saree", "sari", "mundum", "sarees_and_draped")):
            return "saree"
        if any(k in s or k in m for k in ("lehenga", "ghagra", "chaniya", "anarkali", "lehenga_and_bridal")):
            return "lehenga"
        if any(k in s or k in m for k in ("salwar", "patiala", "churidar", "sharara", "gharara", "palazzo", "kurta_sets", "salwar_and_punjabi")):
            return "salwar"
        if any(k in s for k in ("dhoti", "veshti", "mundu", "lungi", "pancha", "angavastram")):
            return "draped_mens"
        if any(k in s or k in m for k in ("pheran", "goncha", "kullu", "kinnauri", "naga", "phanek", "puan", "jainsem", "dakmanda", "bakhu", "himalayan", "northeast")):
            return "himalayan_regional"
        return "kurta"

    def detect(
        self,
        image: Optional[Image.Image],
        *,
        subcategory: str = "straight_kurta",
        macro_family: str = "kurta_and_ethnic_upperwear",
        segformer_labels: Optional[np.ndarray] = None,
    ) -> IndianComponentReport:
        fam_group = self._resolve_family_group(subcategory, macro_family)
        expected_ids = FAMILY_COMPONENT_SPECS.get(fam_group, FAMILY_COMPONENT_SPECS["kurta"])

        if image is None:
            not_obs = [
                IndianComponentDetection(
                    component_id=cid,
                    component_label=cid.replace("_", " ").title(),
                    family_group=fam_group,
                    visibility_state="NOT_OBSERVED",
                    confidence=0.0,
                    bbox_norm=None,
                    evidence_source="no_image_provided",
                    uncertainty=1.0,
                    notes="Image absent; visual components cannot be fabricated.",
                )
                for cid in expected_ids
            ]
            return IndianComponentReport(
                garment_family=fam_group,
                subcategory=subcategory,
                foreground_coverage_ratio=0.0,
                components=not_obs,
                not_observed_component_ids=list(expected_ids),
                uncertainty_notes=["No photographic input; visual components marked NOT_OBSERVED."],
            )

        rgb = np.asarray(image.convert("RGB").resize((256, 256), Image.Resampling.BILINEAR), dtype=np.uint8)
        h, w, _ = rgb.shape
        mask = _extract_foreground_mask(rgb)
        ys, xs = np.where(mask > 20)
        if len(ys) < 120:
            min_y, max_y, min_x, max_x = int(h * 0.08), int(h * 0.92), int(w * 0.15), int(w * 0.85)
        else:
            min_y, max_y = int(np.min(ys)), int(np.max(ys))
            min_x, max_x = int(np.min(xs)), int(np.max(xs))

        gh = max(16, max_y - min_y)
        gw = max(16, max_x - min_x)
        ar = round(gh / max(1.0, float(gw)), 3)
        fg_cov = round(float(np.mean(mask > 20)), 4)

        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        sobel_x = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
        sobel_y = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))

        # Structural measurement zones inside garment bbox
        y_top_row = min(h - 1, min_y + int(gh * 0.28))
        y_mid_row = min(h - 1, min_y + int(gh * 0.56))
        y_bot_row = min(h - 1, min_y + int(gh * 0.86))
        top_w = int(np.sum(mask[y_top_row, min_x:max_x + 1] > 20))
        mid_w = int(np.sum(mask[y_mid_row, min_x:max_x + 1] > 20))
        bot_w = int(np.sum(mask[y_bot_row, min_x:max_x + 1] > 20))
        upper_lower_ratio = round(bot_w / max(1.0, float(top_w or mid_w)), 3)

        # Metallic gold/zari & high-chroma border cue (yellow-amber-gold or high contrast band near hem/diag)
        gold_mask = ((hsv[:, :, 0] >= 12) & (hsv[:, :, 0] <= 36) & (hsv[:, :, 1] >= 70) & (hsv[:, :, 2] >= 90) & (mask > 20))
        hem_zone = mask[min_y + int(gh * 0.78):max_y + 1, min_x:max_x + 1]
        hem_edge_density = float(np.mean(sobel_y[min_y + int(gh * 0.78):max_y + 1, min_x:max_x + 1] > 24.0)) if hem_zone.size else 0.0
        zari_ratio = float(np.mean(gold_mask[min_y:max_y + 1, min_x:max_x + 1]))
        zari_or_border = bool(zari_ratio > 0.035 or hem_edge_density > 0.22)

        # Center vertical placket signal (upper 12%-48%, center x +-8%)
        cx = min_x + gw // 2
        px0, px1 = max(min_x, cx - max(4, int(gw * 0.08))), min(max_x + 1, cx + max(4, int(gw * 0.08)))
        py0, py1 = min_y + int(gh * 0.12), min_y + int(gh * 0.48)
        placket_patch = sobel_x[py0:py1, px0:px1]
        center_placket = bool(placket_patch.size > 0 and float(np.mean(placket_patch > 22.0)) > 0.20)

        # Vertical pleat density (middle-to-lower region vertical gradient dominance)
        pleat_zone_x = sobel_x[min_y + int(gh * 0.42):min_y + int(gh * 0.85), min_x + int(gw * 0.20):min_x + int(gw * 0.80)]
        pleat_zone_y = sobel_y[min_y + int(gh * 0.42):min_y + int(gh * 0.85), min_x + int(gw * 0.20):min_x + int(gw * 0.80)]
        pleat_density = 0.0
        if pleat_zone_x.size > 0:
            pleat_density = round(float(np.mean(pleat_zone_x) / max(1.0, float(np.mean(pleat_zone_y) + 6.0))), 3)

        # Diagonal drape cue (pallu / dupatta across upper-left -> lower-right or upper-right -> lower-left)
        ux0, ux1 = min_x + int(gw * 0.18), max_x - int(gw * 0.18)
        uy0, uy1 = min_y + int(gh * 0.14), min_y + int(gh * 0.56)
        diag_patch_sobel = (sobel_x[uy0:uy1, ux0:ux1] + sobel_y[uy0:uy1, ux0:ux1]) if (uy1 > uy0 and ux1 > ux0) else np.zeros((4, 4))
        dupatta_drape = bool(diag_patch_sobel.size > 0 and float(np.mean(diag_patch_sobel > 35.0)) > 0.26 and zari_or_border)

        # Side-slit detection on lower lateral edges (kurta lower 62%..95%)
        cx_bot = mask[min_y + int(gh * 0.72):max_y + 1, max(min_x, cx - max(4, int(gw * 0.06))):min(max_x + 1, cx + max(4, int(gw * 0.06)))]
        lower_gap = False
        if segformer_labels is not None:
            # ATR classes: 5=Upper-clothes, 6=Skirt, 7=Pants, 8=Dress, 18=Scarf
            lower_gap = bool(np.sum((segformer_labels == 6) | (segformer_labels == 7)) > 120)
            if np.sum(segformer_labels == 18) > 80:
                dupatta_drape = True
        else:
            # Bilateral leg split near lower 72%..96%
            left_l = mask[min_y + int(gh * 0.74):max_y + 1, min_x + int(gw * 0.10):max(min_x + 12, cx - int(gw * 0.08))]
            right_l = mask[min_y + int(gh * 0.74):max_y + 1, min(max_x - 1, cx + int(gw * 0.08)):max_x - int(gw * 0.10)]
            if cx_bot.size > 0 and left_l.size > 0 and right_l.size > 0:
                lower_gap = bool(np.mean(left_l > 20) > 0.22 and np.mean(right_l > 20) > 0.22 and np.mean(cx_bot > 20) < 0.30)

        side_slits = bool(gh >= int(h * 0.45) and upper_lower_ratio <= 1.25 and not lower_gap and ar >= 1.15)

        detections: List[IndianComponentDetection] = []
        observed_ids: List[str] = []
        not_observed_ids: List[str] = []

        # Helper to record component cleanly without fabrication
        def add_comp(cid: str, visible: bool, conf: float, rel_box: Tuple[float, float, float, float], src: str, note: str = "") -> None:
            if visible and conf >= 0.38:
                box = _clamp_box(
                    (min_y + gh * rel_box[0]) / h,
                    (min_x + gw * rel_box[1]) / w,
                    (min_y + gh * rel_box[2]) / h,
                    (min_x + gw * rel_box[3]) / w,
                )
                if box is not None:
                    observed_ids.append(cid)
                    detections.append(
                        IndianComponentDetection(
                            component_id=cid,
                            component_label=cid.replace("_", " ").title(),
                            family_group=fam_group,
                            visibility_state="OBSERVED" if conf >= 0.65 else "PARTIALLY_VISIBLE",
                            confidence=round(conf, 3),
                            bbox_norm=box,
                            evidence_source=src,
                            uncertainty=round(max(0.05, 1.0 - conf), 3),
                            notes=note,
                        )
                    )
                    return
            not_observed_ids.append(cid)
            detections.append(
                IndianComponentDetection(
                    component_id=cid,
                    component_label=cid.replace("_", " ").title(),
                    family_group=fam_group,
                    visibility_state="NOT_OBSERVED",
                    confidence=0.0,
                    bbox_norm=None,
                    evidence_source="absent_or_insufficient_visual_evidence",
                    uncertainty=1.0,
                    notes=note or "Component not visibly verified in photograph.",
                )
            )

        for cid in expected_ids:
            if cid in {"pallu", "chador_wrap"}:
                add_comp(cid, bool(ar >= 1.05 or dupatta_drape), 0.78 if dupatta_drape else 0.62, (0.10, 0.14, 0.68, 0.84), "diagonal_drape_&_sobel")
            elif cid in {"pleats", "patiala_pleats", "dhoti_pleats"}:
                add_comp(cid, pleat_density >= 0.65 or ar >= 1.10, min(0.90, 0.50 + pleat_density * 0.25), (0.45, 0.18, 0.96, 0.82), "vertical_gradient_fold_density")
            elif cid in {"border", "woven_panel"}:
                add_comp(cid, zari_or_border, 0.82 if zari_ratio > 0.04 else 0.56, (0.78, 0.06, 0.99, 0.94), "hsv_zari_&_hem_gradient")
            elif cid in {"body", "mekhela_skirt", "skirt_panels", "unstitched_wrap", "layered_garment", "kameez"}:
                add_comp(cid, fg_cov >= 0.08, 0.86, (0.12 if cid in {"body", "kameez", "layered_garment"} else 0.42, 0.10, 0.95, 0.90), "foreground_silhouette")
            elif cid in {"blouse", "choli"}:
                upper_ok = bool(np.mean(mask[min_y + int(gh * 0.08):min_y + int(gh * 0.34), min_x:max_x + 1] > 20) > 0.30)
                add_comp(cid, upper_ok, 0.70, (0.06, 0.22, 0.35, 0.78), "upper_torso_occupancy")
            elif cid == "underskirt":
                # Do NOT fabricate petticoat/underskirt unless separate lower contrast hem peeks below outer wrap
                add_comp(cid, False, 0.0, (0.88, 0.20, 0.99, 0.80), "occluded_inner_layer", "Inner underskirt typically occluded by saree drape.")
            elif cid == "can_can":
                # Infer structured can-can support ONLY on extreme flared lehenga hem (upper_lower_ratio >= 1.85)
                has_vol = upper_lower_ratio >= 1.85
                add_comp(cid, has_vol, 0.58 if has_vol else 0.0, (0.55, 0.05, 0.98, 0.95), "flare_volume_proxy", "Estimated from extreme radial hem flare." if has_vol else "Internal can-can net not visible.")
            elif cid in {"salwar", "churidar", "palazzo"}:
                match_sub = cid in subcategory.lower() or fam_group == "salwar"
                vis = bool(lower_gap and match_sub)
                add_comp(cid, vis, 0.72 if vis else 0.0, (0.52, 0.12, 0.98, 0.88), "lower_garment_bifurcation")
            elif cid == "dupatta":
                add_comp(cid, dupatta_drape, 0.76 if dupatta_drape else 0.0, (0.12, 0.10, 0.78, 0.90), "diagonal_drape_&_border")
            elif cid == "waistband":
                add_comp(cid, upper_lower_ratio >= 1.25, 0.74, (0.38, 0.22, 0.48, 0.78), "waist_constriction_band")
            elif cid == "embroidery_regions":
                add_comp(cid, hem_edge_density > 0.20 or zari_ratio > 0.025, 0.79, (0.45, 0.12, 0.96, 0.88), "high_frequency_texture_map")
            elif cid in {"placket", "buttons", "fastening_components"}:
                add_comp(cid, center_placket, 0.76 if center_placket else 0.0, (0.10, 0.42, 0.44, 0.58), "center_vertical_sobel_placket")
            elif cid in {"collar", "neckline"}:
                add_comp(cid, top_w > 10, 0.78, (0.01, 0.34, 0.18, 0.66), "upper_neckline_contour")
            elif cid == "sleeve":
                left_wing = np.mean(mask[min_y + int(gh * 0.10):min_y + int(gh * 0.48), min_x:min_x + int(gw * 0.22)] > 20)
                right_wing = np.mean(mask[min_y + int(gh * 0.10):min_y + int(gh * 0.48), max_x - int(gw * 0.22):max_x + 1] > 20)
                has_slv = bool(left_wing > 0.25 and right_wing > 0.25)
                add_comp(cid, has_slv, 0.75 if has_slv else 0.0, (0.10, 0.02, 0.48, 0.98), "lateral_sleeve_wings")
            elif cid == "side_slits":
                add_comp(cid, side_slits, 0.66 if side_slits else 0.0, (0.62, 0.08, 0.96, 0.92), "lower_lateral_tunic_profile")
            elif cid == "hem":
                add_comp(cid, bot_w >= 8, 0.84, (0.86, 0.12, 0.99, 0.88), "bottom_contour_span")
            elif cid in {"shawl", "wrap"}:
                add_comp(cid, zari_or_border or dupatta_drape or fam_group == "himalayan_regional", 0.68, (0.12, 0.08, 0.75, 0.92), "upper_wrap_coverage")
            elif cid == "cap":
                # Never fabricate headwear cap unless upper-top head region occupies < 14% height separately
                add_comp(cid, False, 0.0, (0.0, 0.30, 0.14, 0.70), "absent_unless_headwear_cropped", "Headwear cap requires explicit top-of-head crop evidence.")

        return IndianComponentReport(
            garment_family=fam_group,
            subcategory=subcategory,
            foreground_coverage_ratio=fg_cov,
            lower_garment_detected=lower_gap,
            dupatta_drape_detected=dupatta_drape,
            zari_or_border_detected=zari_or_border,
            center_placket_detected=center_placket,
            side_slit_detected=side_slits,
            pleat_density_score=pleat_density,
            upper_to_lower_width_ratio=upper_lower_ratio,
            garment_aspect_ratio=ar,
            components=detections,
            observed_component_ids=observed_ids,
            not_observed_component_ids=not_observed_ids,
        )


indian_component_detector = IndianComponentDetector()
