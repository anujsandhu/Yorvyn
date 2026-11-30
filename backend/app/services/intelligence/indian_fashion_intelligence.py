"""
YORVYN Phase 18.0 — Indian Fashion Intelligence, Textile Separation, Construction & Cultural Context Engine.

Implements:
1. Hierarchical multi-region & contemporary Indian garment identification (plus Western baseline).
2. Strict epistemic separation between fiber appearance, weave technique, surface decoration, print pattern,
   garment construction, and non-exclusive regional heritage association.
3. Full 12-dimension Indian garment construction analysis (distinguishing stitched vs unstitched vs draped vs layered).
4. Decoupled multi-label occasion & cultural context prediction (never equates saree -> bridal or kurta -> religious).
5. Multimodal CLIP ViT-B/32 visual + text + geometry fusion and similarity retrieval.
"""
from __future__ import annotations

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image
from pydantic import BaseModel, Field

from backend.app.services.ai.evaluation.calibration import ConfidenceCalibrator
from backend.app.services.garments.intelligence.indian_component_detector import (
    IndianComponentReport,
    indian_component_detector,
)
from backend.app.services.garments.intelligence.indian_fashion_taxonomy import (
    IndianFashionTaxonomyRegistry,
    indian_fashion_taxonomy,
)
from backend.app.services.ml.dinov2_feature_extractor import Dinov2FeatureExtractor

logger = logging.getLogger(__name__)

PROBE_CHECKPOINT_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../../../models/checkpoints/indian_western_clip_probe_v1.pt")
)
V2_PROBE_CHECKPOINT_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../../../models/checkpoints/indian_western_v2_calibrated.pt")
)


class TextileIntelligenceAnalysis(BaseModel):
    """Strictly separates physical material uncertainty from weave, decoration, print, and origin."""

    fabric_appearance: str
    fabric_confidence: float = Field(..., ge=0.0, le=1.0)
    material_evidence_state: str = "INFERRED"  # OBSERVED | INFERRED | AMBIGUOUS | UNSUPPORTED
    is_laboratory_composition: bool = False
    fiber_claim_disclosure: str = (
        "Visual inspection estimates surface appearance only; physical fiber composition (cotton/silk/wool/blend) cannot be confirmed without textile testing or verified label."
    )
    weaving_technique: Optional[str] = None
    weaving_confidence: float = 0.0
    surface_decorations: List[str] = Field(default_factory=list)
    print_patterns: List[str] = Field(default_factory=list)
    metallic_zari_score: float = Field(0.0, ge=0.0, le=1.0)
    embroidery_density_score: float = Field(0.0, ge=0.0, le=1.0)


class IndianConstructionAnalysis(BaseModel):
    """12-dimension garment construction breakdown supporting stitched, unstitched, draped, and layered wear."""

    construction_class: str  # stitched | unstitched | draped | layered | semi_stitched | hybrid_draped_stitched
    is_stitched: bool
    is_draped: bool
    silhouette: str
    garment_length: str
    shoulder_construction: str
    sleeve_construction: str
    neckline: str
    waist_construction: str
    hemline: str
    panel_arrangement: str
    pleat_arrangement: str
    draping_configuration: str
    decorative_construction: str
    layer_relationships: List[str] = Field(default_factory=list)
    recognized_components: List[str] = Field(default_factory=list)
    target_3d_archetype: str = "kurta_tunic"


class CulturalContextAnalysis(BaseModel):
    """Decoupled multi-label occasion & cultural context layer."""

    occasions: List[str] = Field(default_factory=list)
    occasion_scores: Dict[str, float] = Field(default_factory=dict)
    is_bridal_indicator: bool = False
    is_ceremonial_indicator: bool = False
    decoupling_note: str = (
        "Occasion and cultural context labels are inferred independently of garment identity and allow multiple co-valid contexts."
    )


class RegionalAssociationCandidate(BaseModel):
    region: str
    confidence: float = Field(..., ge=0.0, le=1.0)
    evidence_basis: str


class IndianFashionIntelligenceResult(BaseModel):
    """Complete Phase 18.0 multimodal garment understanding payload."""

    macro_family: str
    canonical_category: str
    subcategory: str
    display_name: str
    confidence: float = Field(..., ge=0.0, le=1.0)
    uncertainty_status: str = "CONFIDENT"  # CONFIDENT | AMBIGUOUS | LOW_CONFIDENCE | UNKNOWN | INSUFFICIENT_EVIDENCE | MULTIPLE_VALID_CATEGORIES
    requires_confirmation: bool = False
    inference_mode: str = "multimodal_clip_hybrid"  # trained_clip_v2_calibrated | trained_clip_probe | zero_shot_clip_hybrid | geometric_knowledge_fallback
    hierarchical_stages: Dict[str, Any] = Field(default_factory=dict)
    component_report: Optional[IndianComponentReport] = None
    calibration_status: Dict[str, Any] = Field(default_factory=dict)
    model_provenance: Dict[str, Any] = Field(default_factory=dict)
    regional_candidates: List[RegionalAssociationCandidate] = Field(default_factory=list)
    non_exclusive_disclaimer: str = (
        "Regional and textile associations represent curated stylistic traditions and do not assign fixed community, religious, or geographic exclusivity."
    )
    textile: TextileIntelligenceAnalysis
    construction: IndianConstructionAnalysis
    cultural_context: CulturalContextAnalysis
    evidence_verified: List[str] = Field(default_factory=list)
    evidence_uncertain: List[str] = Field(default_factory=list)
    embedding_512d: List[float] = Field(default_factory=list)
    latency_ms: float = 0.0


class CLIPProbeMLP(nn.Module):
    """Lightweight calibrated probe trained on frozen 512-d OpenAI CLIP ViT-B/32 features."""

    def __init__(self, in_dim: int, num_classes: int) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, 256),
            nn.LayerNorm(256),
            nn.GELU(),
            nn.Dropout(0.15),
            nn.Linear(256, num_classes),
        )
        self.temperature = nn.Parameter(torch.ones(1) * 1.15)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        logits = self.net(x)
        return logits / torch.clamp(self.temperature, min=0.5, max=4.0)


MACRO_CLIP_PROMPTS: Dict[str, str] = {
    "sarees_and_draped": "a photograph of an Indian woman wearing a draped saree with pallu over shoulder and pleated skirt wrap",
    "salwar_and_punjabi": "a photograph of a salwar kameez suit, Patiala suit, anarkali suit, churidar or palazzo kurta with dupatta",
    "lehenga_and_bridal": "a photograph of a traditional Indian lehenga choli ghagra with flared skirt, fitted choli blouse and dupatta",
    "kurta_and_ethnic_upperwear": "a photograph of an Indian kurta, kurti tunic, bandhgala, sherwani or Nehru jacket with mandarin collar",
    "mens_ethnic_and_draped": "a photograph of men's South Asian traditional dhoti, veshti, mundu, kurta pajama or unstitched waist wrap",
    "northeast_indian": "a photograph of Northeast Indian traditional woven attire like Assamese mekhela chador, Manipuri phanek or handloom wrap",
    "himalayan_and_north": "a photograph of Himalayan Indian wool traditional clothing such as Kashmiri pheran, Kullu pattu shawl or Ladakhi goncha",
    "western_and_central": "a photograph of Western or Central Indian traditional attire with bandhani tie-dye, ajrakh print or Kutchi mirror work",
    "eastern_and_southern": "a photograph of Eastern or Southern Indian handloom attire like Tant cotton saree, kasavu gold border mundu or ikat weave",
    "indian_modern_and_fusion": "a photograph of contemporary Indo-Western fusion fashion like a saree gown, dhoti pants, cape kurta or crop top lehenga",
    "tops": "a photograph of a modern Western t-shirt, shirt, hoodie, blouse or knit sweater",
    "bottoms": "a photograph of modern Western jeans, trousers, chinos or shorts",
    "outerwear": "a photograph of a modern Western denim jacket, blazer, leather jacket or coat",
    "dresses_and_skirts": "a photograph of a modern Western one-piece dress, gown or skirt",
    "footwear": "a photograph of shoes, sneakers, sandals, loafers or boots",
    "accessories": "a photograph of fashion accessories such as bags, caps, scarves or belts",
}


class IndianFashionIntelligenceEngine:
    """Unified Phase 18.0 multimodal intelligence engine for Indian & global fashion."""

    def __init__(self, registry: Optional[IndianFashionTaxonomyRegistry] = None) -> None:
        self.registry = registry or indian_fashion_taxonomy
        self.device = "mps" if torch.backends.mps.is_available() else "cpu"
        self._clip_model: Any = None
        self._clip_proc: Any = None
        self._clip_available: Optional[bool] = None
        self._macro_text_features: Optional[torch.Tensor] = None
        self._macro_keys: List[str] = list(MACRO_CLIP_PROMPTS.keys())

        # Optional trained CLIP linear/MLP probe & DINOv2 extractor
        self._probe_model: Optional[nn.Module] = None
        self._probe_classes: List[str] = []
        self._probe_metadata: Dict[str, Any] = {}
        self._calibration_temperature: float = 1.15
        self._calibrator = ConfidenceCalibrator(temperature=1.15)
        self._dinov2: Optional[Dinov2FeatureExtractor] = None
        self._load_probe_checkpoint()

    def _load_probe_checkpoint(self, prefer_v2: bool = True) -> None:
        ckpt_path = V2_PROBE_CHECKPOINT_PATH if (prefer_v2 and os.path.exists(V2_PROBE_CHECKPOINT_PATH)) else PROBE_CHECKPOINT_PATH
        if not os.path.exists(ckpt_path):
            return
        try:
            ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=False)
            classes = list(ckpt.get("classes", []))
            in_dim = int(ckpt.get("in_dim", 512))
            if classes and "state_dict" in ckpt:
                mdl = CLIPProbeMLP(in_dim=in_dim, num_classes=len(classes))
                mdl.load_state_dict(ckpt["state_dict"])
                mdl.eval()
                self._probe_model = mdl
                self._probe_classes = classes
                self._calibration_temperature = float(ckpt.get("calibrated_temperature", 1.15))
                self._calibrator = ConfidenceCalibrator(temperature=self._calibration_temperature)
                self._probe_metadata = {
                    "checkpoint_path": ckpt_path,
                    **{k: v for k, v in ckpt.items() if k not in {"state_dict"}},
                }
        except Exception as exc:
            logger.warning(f"Failed loading CLIP probe checkpoint {ckpt_path}: {exc}")

    def encode_text(self, text: str) -> Optional[np.ndarray]:
        """Extracts L2-normalized 512-d OpenAI CLIP ViT-B/32 text embedding."""
        if not text or not self._ensure_clip() or self._clip_model is None or self._clip_proc is None:
            return None
        proc: Any = self._clip_proc
        mdl: Any = self._clip_model
        with torch.no_grad():
            t_in = proc(text=[text], return_tensors="pt", padding=True, truncation=True).to(self.device)
            t_feat = mdl.get_text_features(**t_in)
            t_feat = F.normalize(t_feat.float().cpu(), dim=-1)
            return t_feat.numpy()[0]

    def encode_multimodal_features(self, image: Image.Image) -> Optional[np.ndarray]:
        """Returns 896-d concatenated (512-d CLIP + 384-d DINOv2) vector if both cached backbones are available."""
        clip_vec = self.encode_image(image)
        if clip_vec is None:
            return None
        if self._dinov2 is None:
            ext = Dinov2FeatureExtractor()
            if ext.cached_weights_available:
                self._dinov2 = ext
        if self._dinov2 is not None and self._dinov2.cached_weights_available:
            dino_out = self._dinov2.extract_features(image)
            dino_vec = dino_out.get("cls_embedding")
            if isinstance(dino_vec, np.ndarray) and dino_vec.shape[0] == 384:
                return np.concatenate([clip_vec.astype(np.float32), dino_vec.astype(np.float32)], axis=0)
        return clip_vec.astype(np.float32)

    def _ensure_clip(self) -> bool:
        if self._clip_available is not None:
            return self._clip_available
        try:
            from transformers import CLIPModel, CLIPProcessor

            clip_proc: Any = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32", local_files_only=True)  # nosec B615
            clip_model: Any = CLIPModel.from_pretrained("openai/clip-vit-base-patch32", local_files_only=True).to(self.device)  # nosec B615
            self._clip_proc = clip_proc
            self._clip_model = clip_model
            clip_model.eval()
            # Precompute prompt embeddings
            prompts = [MACRO_CLIP_PROMPTS[k] for k in self._macro_keys]
            with torch.no_grad():
                t_in = clip_proc(text=prompts, return_tensors="pt", padding=True, truncation=True).to(self.device)
                t_feat = clip_model.get_text_features(**t_in)
                self._macro_text_features = F.normalize(t_feat.float().cpu(), dim=-1)
            self._clip_available = True
        except Exception as exc:
            logger.warning(f"Cached OpenAI CLIP unavailable for Phase 18.0 multimodal inference: {exc}")
            self._clip_available = False
        return bool(self._clip_available)

    def encode_image(self, image: Image.Image) -> Optional[np.ndarray]:
        """Extracts L2-normalized 512-d OpenAI CLIP ViT-B/32 visual embedding."""
        if not self._ensure_clip() or self._clip_model is None or self._clip_proc is None:
            return None
        with torch.no_grad():
            inputs = self._clip_proc(images=image.convert("RGB"), return_tensors="pt").to(self.device)
            feat = self._clip_model.get_image_features(**inputs)
            feat = F.normalize(feat.float().cpu(), dim=-1)
            return feat.numpy()[0]

    def _predict_probe(self, img_feat: Optional[np.ndarray], *, full_image: Optional[Image.Image] = None) -> Dict[str, float]:
        if self._probe_model is None or not self._probe_classes:
            return {}
        expected_dim = int(self._probe_metadata.get("in_dim", 512))
        vec = img_feat
        if expected_dim == 896 and full_image is not None:
            vec = self.encode_multimodal_features(full_image)
        if vec is None or vec.shape[0] != expected_dim:
            return {}
        with torch.no_grad():
            x = torch.from_numpy(vec.astype(np.float32)).unsqueeze(0)
            logits = self._probe_model(x)
            probs = F.softmax(logits, dim=-1).numpy()[0]
        return {cls: float(p) for cls, p in zip(self._probe_classes, probs)}

    def _zero_shot_macro_scores(self, img_feat: Optional[np.ndarray]) -> Dict[str, float]:
        if img_feat is None or self._macro_text_features is None:
            return {}
        img_t = torch.from_numpy(img_feat.astype(np.float32)).unsqueeze(0)
        sims = (img_t @ self._macro_text_features.T).squeeze(0) * 18.0
        probs = F.softmax(sims, dim=-1).numpy()
        return {k: float(p) for k, p in zip(self._macro_keys, probs)}

    def analyze_textile(
        self,
        image: Image.Image,
        *,
        description: Optional[str] = None,
        subcategory: Optional[str] = None,
    ) -> TextileIntelligenceAnalysis:
        """
        Extracts strictly separated textile cues:
        - Visual appearance cues (specular highlight, metallic gold/zari HSV band, edge embroidery density)
        - Weave technique, surface decoration, print pattern separated from physical fiber composition.
        """
        rgb = np.array(image.convert("RGB"))
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)

        h_ch, s_ch, v_ch = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        # Metallic warm gold/zari specular cluster + high-frequency embroidery density
        gold_mask = (h_ch >= 14) & (h_ch <= 34) & (s_ch >= 70) & (v_ch >= 150)
        bright_specular = float(np.mean((v_ch > 215) & (s_ch < 55)))
        metallic_zari_score = float(np.clip(np.mean(gold_mask) * 6.5 + bright_specular * 1.4, 0.0, 1.0))

        lap_std = float(np.std(cv2.Laplacian(gray, cv2.CV_32F)))
        embroidery_density = float(np.clip((lap_std - 14.0) / 42.0, 0.0, 1.0))

        text_l = f"{description or ''} {subcategory or ''}".lower()

        # Separation 1: Weaving technique (textile structure)
        weave: Optional[str] = None
        weave_conf = 0.0
        weave_kws = {
            "ikat": "ikat_weaving",
            "pochampally": "ikat_weaving",
            "sambalpuri": "ikat_weaving",
            "patola": "patola_double_ikat",
            "jamdani": "jamdani_weaving",
            "banarasi": "banarasi_brocade",
            "brocade": "banarasi_brocade",
            "kanjivaram": "korvai_temple_border",
            "kanchipuram": "korvai_temple_border",
            "kota": "khat_open_weave",
            "kani": "kani_weave",
            "denim": "twill_weave",
            "twill": "twill_weave",
            "handloom": "handloom_plain_weave",
            "khadi": "handloom_plain_weave",
        }
        for kw, w_val in weave_kws.items():
            if kw in text_l:
                weave = w_val
                weave_conf = 0.88 if description and kw in description.lower() else 0.72
                break

        # Separation 2: Surface decoration (all 19 Indian techniques, never confused with fiber!)
        decorations: List[str] = []
        dec_kws = [
            "zari", "zardozi", "gota_patti", "gota patti", "phulkari", "chikankari",
            "kantha", "kasuti", "mirror", "kutch", "aari", "resham", "sozni", "sequin", "bead",
        ]
        for kw in dec_kws:
            if kw in text_l:
                decorations.append(kw.replace(" ", "_"))
        norm_dec_map = {
            "mirror": "mirror_work",
            "kutch": "kutch_embroidery",
            "aari": "aari_work",
            "resham": "resham_embroidery",
            "sozni": "sozni_embroidery",
            "sequin": "sequin_work",
            "bead": "beadwork",
        }
        decorations = sorted({norm_dec_map.get(d, d) for d in decorations})
        if metallic_zari_score >= 0.42 and "zari" not in decorations:
            decorations.append("zari_metallic_trim_visual_cue")

        # Separation 3: Print pattern & craft motifs (distinct from weave & fiber)
        prints: List[str] = []
        print_kws = {
            "bandhani": "bandhani",
            "leheriya": "leheriya",
            "ajrakh": "ajrakh",
            "bagru": "bagru_printing",
            "kalamkari": "kalamkari",
            "ikat": "ikat",
            "jamdani": "jamdani",
            "block print": "block_printing",
            "block_print": "block_printing",
            "gond": "gond_motif_print",
            "floral": "floral",
            "stripe": "striped",
            "check": "checkered",
        }
        for kw, p_val in print_kws.items():
            if kw in text_l and p_val not in prints:
                prints.append(p_val)
        if not prints:
            prints.append("solid" if lap_std < 18.0 else "textured_or_patterned_visual_cue")

        # Separation 4: Visual fabric appearance across all 9 surface categories (explicitly NOT laboratory composition)
        material_appearance = "matte_cotton_like_appearance"
        mat_conf = 0.52
        evidence_state = "AMBIGUOUS"
        if any(k in text_l for k in ("velvet",)):
            material_appearance = "velvet_like_appearance"
            mat_conf = 0.68
            evidence_state = "INFERRED"
        elif any(k in text_l for k in ("chiffon",)):
            material_appearance = "chiffon_like_appearance"
            mat_conf = 0.64
            evidence_state = "INFERRED"
        elif any(k in text_l for k in ("georgette",)):
            material_appearance = "georgette_like_appearance"
            mat_conf = 0.64
            evidence_state = "INFERRED"
        elif any(k in text_l for k in ("organza", "tissue")):
            material_appearance = "organza_like_appearance"
            mat_conf = 0.63
            evidence_state = "INFERRED"
        elif any(k in text_l for k in ("denim",)):
            material_appearance = "denim_like_appearance"
            mat_conf = 0.72
            evidence_state = "INFERRED"
        elif any(k in text_l for k in ("linen",)):
            material_appearance = "linen_like_appearance"
            mat_conf = 0.64
            evidence_state = "INFERRED"
        elif any(k in text_l for k in ("wool", "pashmina", "pheran", "goncha", "kullu")):
            material_appearance = "wool_like_appearance"
            mat_conf = 0.66
            evidence_state = "INFERRED"
        elif bright_specular > 0.08 or metallic_zari_score > 0.45 or any(k in text_l for k in ("silk", "satin", "banarasi", "kanjivaram", "muga", "tussar")):
            material_appearance = "silk_like_appearance"
            mat_conf = 0.62
            evidence_state = "INFERRED"
        elif any(k in text_l for k in ("khadi", "cotton", "tant", "jute")):
            material_appearance = "cotton_like_appearance"
            mat_conf = 0.64
            evidence_state = "INFERRED"

        return TextileIntelligenceAnalysis(
            fabric_appearance=material_appearance,
            fabric_confidence=round(mat_conf, 3),
            material_evidence_state=evidence_state,
            is_laboratory_composition=False,
            weaving_technique=weave,
            weaving_confidence=round(weave_conf, 3),
            surface_decorations=decorations,
            print_patterns=prints,
            metallic_zari_score=round(metallic_zari_score, 3),
            embroidery_density_score=round(embroidery_density, 3),
        )

    def analyze_construction(
        self,
        *,
        macro_family: str,
        subcategory: str,
        components: Optional[List[str]] = None,
    ) -> IndianConstructionAnalysis:
        """Computes all 12 required construction fields cleanly from taxonomy + visual component signals."""
        sub_l = (subcategory or "straight_kurta").lower().strip()
        archetype = self.registry.get_3d_archetype(sub_l)
        hit = self.registry.lookup_subcategory(sub_l)
        meta = hit[2] if hit else {}
        fam_meta = self.registry.macro_families.get(hit[0] if hit else macro_family, {})
        stitching = str(meta.get("stitching") or fam_meta.get("default_construction") or "stitched")

        is_unstitched = "unstitched" in stitching
        is_draped = ("draped" in stitching) or archetype in {"draped_saree", "draped_dhoti", "draped_veshti", "dupatta_drape", "mekhela_chador"}
        if "layered" in stitching and is_draped:
            c_class = "hybrid_draped_stitched"
        elif "layered" in stitching:
            c_class = "layered"
        elif is_unstitched:
            c_class = "unstitched"
        elif is_draped:
            c_class = "draped"
        else:
            c_class = "stitched"

        obs_comps = list(components or meta.get("components") or fam_meta.get("components") or [])

        if archetype in {"draped_saree", "mekhela_chador"}:
            return IndianConstructionAnalysis(
                construction_class=c_class,
                is_stitched=not is_unstitched,
                is_draped=True,
                silhouette="bifurcated_nauvari_drape" if "nauvari" in sub_l else ("two_piece_mekhela_chador" if "mekhela" in sub_l else "asymmetric_pallu_draped_wrap"),
                garment_length="ankle_floor",
                shoulder_construction="left_shoulder_pallu_pin" if "seedha" not in str(meta.get("drapes", "")) else "right_shoulder_seedha_pallu",
                sleeve_construction="fitted_choli_short_sleeve",
                neckline="blouse_sweetheart_or_boat",
                waist_construction="tucked_waist_wrap_with_petticoat",
                hemline="bordered_floor_drape_hem",
                panel_arrangement="continuous_yardage_and_blouse" if "mekhela" not in sub_l else "cylindrical_lower_mekhela_and_upper_chador",
                pleat_arrangement="kuchcha_nauvari_bifurcated" if "nauvari" in sub_l else "front_nivi_box_pleats",
                draping_configuration=str((meta.get("drapes") or ["nivi"])[0]),
                decorative_construction="continuous_zari_or_woven_pallu_and_border",
                layer_relationships=["petticoat_underskirt", "fitted_choli_blouse", "draped_saree_wrap_and_pallu"],
                recognized_components=obs_comps or ["pallu", "pleats", "border", "body", "blouse"],
                target_3d_archetype=archetype,
            )

        if archetype in {"draped_dhoti", "draped_veshti"}:
            is_veshti = archetype == "draped_veshti"
            return IndianConstructionAnalysis(
                construction_class="stitched" if sub_l == "dhoti_pants" else "unstitched",
                is_stitched=(sub_l == "dhoti_pants"),
                is_draped=True,
                silhouette="cylindrical_lower_wrap" if is_veshti else "dhoti_cowled_bifurcated_drape",
                garment_length="ankle_floor",
                shoulder_construction="none_lower_garment",
                sleeve_construction="none_lower_garment",
                neckline="none_lower_garment",
                waist_construction="unstitched_folded_waist_tuck" if sub_l != "dhoti_pants" else "elasticated_or_banded_waist",
                hemline="bordered_veshti_hem" if is_veshti else "tapered_ankle_kachcha_drape",
                panel_arrangement="single_unstitched_rectangular_cloth" if is_veshti else "bifurcated_dhoti_cowl_folds",
                pleat_arrangement="center_front_tuck_fold" if is_veshti else "cascading_diagonal_thigh_cowls",
                draping_configuration="unstitched_cylindrical_veshti" if is_veshti else "unstitched_bifurcated_dhoti",
                decorative_construction="temple_or_kasavu_border_band",
                layer_relationships=["lower_draped_wrap", "optional_angavastram_shoulder_stole"],
                recognized_components=obs_comps or ["waist_wrap", "pleated_kachcha", "decorative_border"],
                target_3d_archetype=archetype,
            )

        if archetype == "lehenga_flared":
            return IndianConstructionAnalysis(
                construction_class="layered",
                is_stitched=True,
                is_draped=True,
                silhouette="voluminous_flared_gored_kalidar",
                garment_length="ankle_floor",
                shoulder_construction="fitted_choli_or_corset_straps",
                sleeve_construction="choli_short_or_sleeveless",
                neckline="choli_sweetheart_or_deep_round",
                waist_construction="fitted_embroidered_waistband_drawstring",
                hemline="wide_circular_bordered_flare_with_cancan",
                panel_arrangement="multi_gore_kalidar_panels_plus_choli_plus_dupatta",
                pleat_arrangement="waistband_knife_and_box_gathers",
                draping_configuration="dupatta_over_shoulder_or_diagonal",
                decorative_construction="heavy_hem_border_zari_kalis_choli_trim",
                layer_relationships=["can_can_underskirt", "flared_lehenga_skirt", "fitted_choli", "draped_dupatta"],
                recognized_components=obs_comps or ["flared_skirt", "choli", "dupatta", "waistband", "border"],
                target_3d_archetype="lehenga_flared",
            )

        if archetype in {"salwar_suit", "anarkali_flared", "sharara_suit"}:
            return IndianConstructionAnalysis(
                construction_class=c_class,
                is_stitched=True,
                is_draped="dupatta" in " ".join(obs_comps) or "suit" in sub_l,
                silhouette="kalidar_flared_anarkali" if "anarkali" in sub_l else ("flared_sharara" if archetype == "sharara_suit" else "straight_tunic_over_pleated_salwar"),
                garment_length="knee_tunic" if "suit" in sub_l else "ankle_floor",
                shoulder_construction="natural_set_in_shoulder",
                sleeve_construction="churidar_long_ruched" if "churidar" in sub_l else "three_quarter_or_full_sleeve",
                neckline="mandarin_band" if "pathani" in sub_l else "keyhole_or_angrakha_or_round",
                waist_construction="empire_anarkali_seam" if "anarkali" in sub_l else "drawstring_patiala_pleated_waist",
                hemline="circular_flare_hem" if "anarkali" in sub_l else "slit_kameez_above_salwar",
                panel_arrangement="kameez_plus_lower_plus_dupatta",
                pleat_arrangement="patiala_dense_side_pleats" if "patiala" in sub_l else "kalidar_gores_or_gathers",
                draping_configuration="dupatta_over_shoulder",
                decorative_construction="neckline_yoke_and_damman_hem_embroidery",
                layer_relationships=["kameez_tunic", "pleated_salwar_or_churidar", "dupatta_drape"],
                recognized_components=obs_comps or ["kameez", "salwar", "dupatta", "neckline"],
                target_3d_archetype=archetype,
            )

        if archetype in {"pheran_robe", "sherwani_coat", "nehru_jacket", "layered_ethnic_jacket", "kurta_tunic"}:
            is_vest = archetype == "nehru_jacket"
            is_robe = archetype == "pheran_robe"
            return IndianConstructionAnalysis(
                construction_class=c_class,
                is_stitched=True,
                is_draped=False,
                silhouette="voluminous_cold_weather_robe" if is_robe else ("sleeveless_band_collar_vest" if is_vest else ("structured_bandhgala_royal_coat" if archetype == "sherwani_coat" else "straight_tunic_with_side_slits")),
                garment_length="waist_hip" if is_vest else ("calf_midi" if is_robe or archetype == "sherwani_coat" else "knee_tunic"),
                shoulder_construction="padded_tailored" if archetype == "sherwani_coat" else "natural_straight_shoulder",
                sleeve_construction="sleeveless" if is_vest else ("wide_cold_weather_sleeve" if is_robe else "straight_full_sleeve"),
                neckline="bandhgala_stand_collar" if is_vest or archetype == "sherwani_coat" else "mandarin_slit_placket",
                waist_construction="belted_wrap" if "goncha" in sub_l or "bakhu" in sub_l else "unrestricted_straight_cut",
                hemline="side_slits_chak" if archetype == "kurta_tunic" else "straight_structured_hem",
                panel_arrangement="front_back_slit_flaps" if archetype == "kurta_tunic" else "tailored_structured_panels",
                pleat_arrangement="no_pleats",
                draping_configuration="none_stitched",
                decorative_construction="button_placket_collar_cuff_embroidery",
                layer_relationships=["kurta_base", "nehru_jacket_or_shawl_overlay"] if is_vest or "jacket" in sub_l else ["primary_tunic_or_coat"],
                recognized_components=obs_comps or (["collar", "placket", "buttons"] if is_vest or archetype == "sherwani_coat" else ["collar", "placket", "side_slits_chak", "hem"]),
                target_3d_archetype=archetype,
            )

        return IndianConstructionAnalysis(
            construction_class=c_class,
            is_stitched=not is_unstitched,
            is_draped=is_draped,
            silhouette="contemporary_fusion_or_western_cut",
            garment_length="knee_or_midi",
            shoulder_construction="natural_tailored",
            sleeve_construction="fitted_or_cape",
            neckline="varied",
            waist_construction="fitted_waistband",
            hemline="asymmetric_or_straight",
            panel_arrangement="multi_panel_hybrid",
            pleat_arrangement="selective_drape_tucks",
            draping_configuration="stitched_pre_draped" if is_draped else "none_stitched",
            decorative_construction="minimal_or_selective_trim",
            layer_relationships=["base_garment"],
            recognized_components=obs_comps or ["bodice", "hem"],
            target_3d_archetype=archetype,
        )

    def analyze_cultural_context(
        self,
        *,
        macro_family: str,
        subcategory: str,
        textile: TextileIntelligenceAnalysis,
        description: Optional[str] = None,
    ) -> CulturalContextAnalysis:
        """
        Independent occasion & cultural context layer.
        Strictly guarantees a plain saree is not defaulted to bridal and a kurta is not defaulted to religious.
        """
        text_l = f"{description or ''} {subcategory}".lower()
        scores: Dict[str, float] = {occ: 0.10 for occ in self.registry.occasions}

        heavy_embellishment = (
            textile.metallic_zari_score >= 0.45
            or textile.embroidery_density_score >= 0.55
            or bool(set(textile.surface_decorations) & {"zardozi", "gota_patti", "sequin_work", "mirror_work"})
        )
        bridal_kws = any(k in text_l for k in ("bridal", "bride", "shaadi", "nikah", "dulhan", "trouss"))
        wedding_kws = bridal_kws or any(k in text_l for k in ("wedding", "sangeet", "mehendi", "haldi", "baraat", "sherwani", "reception"))
        religious_kws = any(k in text_l for k in ("temple", "puja", "ceremonial", "ritual", "prayer", "angavastram"))
        festive_kws = wedding_kws or any(k in text_l for k in ("festive", "diwali", "eid", "onam", "pongal", "bihu", "navratri", "puja"))
        office_kws = any(k in text_l for k in ("office", "work", "formal", "corporate"))

        if macro_family == "indian_modern_and_fusion":
            scores["contemporary_fashion_event"] += 0.65
            scores["festive_wear"] += 0.40 if heavy_embellishment else 0.15
            scores["casual_ethnic_wear"] += 0.35

        if "saree" in subcategory or macro_family == "sarees_and_draped":
            if bridal_kws or ("bridal" in text_l):
                scores["bridal_wear"] += 0.78
                scores["wedding_wear"] += 0.72
            elif wedding_kws or heavy_embellishment:
                scores["wedding_wear"] += 0.62
                scores["festive_wear"] += 0.68
            else:
                # Everyday/office cotton/handloom/printed sarees are NOT bridal!
                scores["everyday_wear"] += 0.65
                scores["office_wear"] += 0.52
                scores["casual_ethnic_wear"] += 0.58
                scores["bridal_wear"] = 0.04
        elif "kurta" in subcategory or "salwar" in subcategory or macro_family == "kurta_and_ethnic_upperwear":
            if wedding_kws or heavy_embellishment or "sherwani" in subcategory or "achkan" in subcategory:
                scores["wedding_wear"] += 0.65
                scores["festive_wear"] += 0.64
            else:
                scores["everyday_wear"] += 0.68
                scores["casual_ethnic_wear"] += 0.72
                scores["office_wear"] += 0.45
                scores["religious_and_ceremonial"] = 0.08
        elif macro_family == "lehenga_and_bridal":
            if bridal_kws or "bridal" in subcategory or "zardozi" in subcategory:
                scores["bridal_wear"] += 0.80
                scores["wedding_wear"] += 0.78
            else:
                scores["festive_wear"] += 0.70
                scores["wedding_wear"] += 0.62
                scores["regional_celebration"] += 0.48
        elif macro_family in {"northeast_indian", "himalayan_and_north", "western_and_central", "eastern_and_southern", "mens_ethnic_and_draped"}:
            scores["regional_celebration"] += 0.60
            scores["everyday_wear"] += 0.48 if not heavy_embellishment else 0.12
            scores["festive_wear"] += 0.52
            if religious_kws:
                scores["religious_and_ceremonial"] += 0.62
            if office_kws:
                scores["office_wear"] += 0.50

        if office_kws:
            scores["office_wear"] += 0.40
        if festive_kws:
            scores["festive_wear"] += 0.35

        clamped = {k: round(float(min(0.98, v)), 3) for k, v in scores.items()}
        active = [k for k, v in sorted(clamped.items(), key=lambda kv: kv[1], reverse=True) if v >= 0.42]
        if not active:
            active = ["everyday_wear"]
        return CulturalContextAnalysis(
            occasions=active,
            occasion_scores=clamped,
            is_bridal_indicator=clamped.get("bridal_wear", 0.0) >= 0.65,
            is_ceremonial_indicator=clamped.get("religious_and_ceremonial", 0.0) >= 0.65,
        )

    def _infer_subcategory_and_regions(
        self,
        *,
        macro_family: str,
        description: Optional[str],
        subcategory_hint: Optional[str],
        textile: TextileIntelligenceAnalysis,
    ) -> Tuple[str, List[RegionalAssociationCandidate]]:
        text_l = f"{subcategory_hint or ''} {description or ''}".lower()
        subcat = ""
        exact_hit = self.registry.lookup_subcategory(subcategory_hint)
        if exact_hit:
            subcat = exact_hit[1]
        else:
            # Match specific regional / garment subcategory names against text description
            candidates = list(self.registry.macro_families.get(macro_family, {}).get("subcategories", {}).keys())
            best_len = 0
            for cand in candidates:
                phrase = cand.replace("_", " ")
                tok_re = r"\b" + re.escape(phrase) + r"\b"
                if re.search(tok_re, text_l) and len(phrase) > best_len:
                    subcat = cand
                    best_len = len(phrase)
            if not subcat:
                # Try across all families for explicit sub-phrase match
                for cand_k in self.registry.subcat_index.keys():
                    phrase = cand_k.replace("_", " ")
                    if re.search(r"\b" + re.escape(phrase) + r"\b", text_l) and len(phrase) > best_len:
                        subcat = cand_k
                        best_len = len(phrase)
            if not subcat:
                defaults = {
                    "sarees_and_draped": "saree",
                    "salwar_and_punjabi": "punjabi_salwar_suit",
                    "lehenga_and_bridal": "lehenga",
                    "kurta_and_ethnic_upperwear": "straight_kurta",
                    "mens_ethnic_and_draped": "dhoti",
                    "northeast_indian": "assamese_mekhela_chador",
                    "himalayan_and_north": "kashmiri_pheran",
                    "western_and_central": "rajasthani_ghagra",
                    "eastern_and_southern": "tant_saree",
                    "indian_modern_and_fusion": "indo_western_dress",
                }
                subcat = defaults.get(macro_family, "tshirt")

        hit = self.registry.lookup_subcategory(subcat)
        regions: List[RegionalAssociationCandidate] = []
        if hit and hit[2].get("regions"):
            reg_list = list(hit[2]["regions"])
            for idx, r_name in enumerate(reg_list[:3]):
                conf = max(0.35, round(0.72 - idx * 0.14, 2))
                basis = "Matched curated textile/garment tradition" if textile.weaving_technique or description else "Taxonomy stylistic prior (non-exclusive; visually ambiguous regional provenance)"
                regions.append(RegionalAssociationCandidate(region=r_name, confidence=conf, evidence_basis=basis))
        else:
            regions.append(
                RegionalAssociationCandidate(
                    region="Pan-Indian / Contemporary",
                    confidence=0.55,
                    evidence_basis="Visual structure lacks unique single-region signature",
                )
            )
        return subcat, regions

    @staticmethod
    def _disambiguate_kurta_family(
        subcat: str,
        *,
        comp_rep: Optional[IndianComponentReport],
        probe_probs: Dict[str, float],
        description: Optional[str],
    ) -> Tuple[str, str]:
        """Separates standalone kurta, short kurti, and coordinated kurta sets using component + visual signals."""
        desc_l = (description or "").lower()
        cur_sub = subcat
        cur_macro = "salwar_and_punjabi" if "set" in cur_sub or "salwar" in cur_sub or "pajama" in cur_sub else "kurta_and_ethnic_upperwear"
        if any(k in desc_l for k in ("kurta set", "kurta with", "with palazzo", "with salwar", "with churidar", "with dupatta")):
            return "punjabi_salwar_suit" if "salwar" in desc_l else "kurta_pajama", "salwar_and_punjabi"
        if "kurti" in desc_l:
            return "short_kurti", "kurta_and_ethnic_upperwear"
        if "kurta" not in cur_sub and "kurti" not in cur_sub:
            return cur_sub, cur_macro

        if comp_rep is not None:
            # Explicit multi-component lower garment or dupatta indicates a coordinated set rather than solo tunic
            if comp_rep.lower_garment_detected or comp_rep.dupatta_drape_detected:
                return "kurta_pajama", "salwar_and_punjabi"
            p_kurti = probe_probs.get("kurtis", 0.0)
            p_kurta = probe_probs.get("kurtas", 0.0)
            p_set = probe_probs.get("kurta_sets", 0.0) + probe_probs.get("salwar_and_patiala", 0.0)
            if p_set > max(p_kurta, p_kurti) * 1.05:
                return "kurta_pajama", "salwar_and_punjabi"
            # Compact upper tunic silhouette without full-length slits favors kurti when supported visually
            if (p_kurti > p_kurta and comp_rep.garment_aspect_ratio < 1.25) or comp_rep.garment_aspect_ratio < 1.02:
                return "short_kurti", "kurta_and_ethnic_upperwear"
        return cur_sub, cur_macro

    def analyze_garment(
        self,
        image: Optional[Image.Image] = None,
        *,
        description: Optional[str] = None,
        alpha_mask: Optional[np.ndarray] = None,
        category_hint: Optional[str] = None,
        subcategory_hint: Optional[str] = None,
    ) -> IndianFashionIntelligenceResult:
        """
        Multimodal Phase 18.1 Indian & global fashion intelligence pass:
        - Dual-backbone (CLIP ViT-B/32 + optional DINOv2-Small) visual embedding + calibrated V2/V1 probe
        - 7-Stage hierarchical taxonomy routing + Kurta/Kurti/Kurta-Set & draped garment disambiguation
        - Component-level Indian garment detection (never fabricating hidden parts)
        - Visual textile/embroidery separation (strictly is_laboratory_composition=False)
        - 12-dimension construction + decoupled cultural occasion analysis + Validation temperature calibration
        """
        t0 = time.perf_counter()
        has_real_image = image is not None
        work_image = image if image is not None else Image.new("RGB", (224, 224), (160, 140, 130))

        img_feat = self.encode_image(work_image) if has_real_image else None
        probe_probs = self._predict_probe(img_feat, full_image=work_image) if has_real_image else {}
        zs_probs = self._zero_shot_macro_scores(img_feat) if has_real_image else {}

        # Combine calibrated probe + zero-shot CLIP + textual evidence
        combined: Dict[str, float] = {k: 0.05 for k in MACRO_CLIP_PROMPTS.keys()}
        for k, p in zs_probs.items():
            combined[k] += p * 4.5
        for k, p in probe_probs.items():
            mapped_k = self._map_probe_label_to_macro(k)
            if mapped_k in combined:
                combined[mapped_k] += p * 5.2

        text_l = f"{subcategory_hint or ''} {category_hint or ''} {description or ''}".lower()
        hint_hit = self.registry.lookup_subcategory(subcategory_hint)
        if hint_hit:
            combined[hint_hit[0]] = combined.get(hint_hit[0], 0.0) + 8.0
        elif category_hint and category_hint in combined:
            combined[category_hint] += 6.5

        keyword_macro_boosts = {
            "sarees_and_draped": ["saree", "sari", "pallu", "banarasi", "kanjivaram", "kanchipuram", "paithani", "chanderi", "maheshwari", "jamdani", "tant", "garad", "baluchari", "kasavu", "patola", "sambalpuri", "bomkai", "nauvari", "settu mundu", "leheriya", "kota doria", "tussar", "pochampally", "gadwal", "ilkal", "mysore silk"],
            "salwar_and_punjabi": ["salwar", "patiala", "churidar", "anarkali", "sharara", "gharara", "phulkari suit", "kameez", "palazzo suit", "pathani suit", "kurta set"],
            "lehenga_and_bridal": ["lehenga", "ghagra", "chaniya", "choli", "bridal lehenga"],
            "kurta_and_ethnic_upperwear": ["kurta", "kurti", "sherwani", "achkan", "bandhgala", "nehru jacket", "jodhpuri", "angrakha", "waistcoat", "sadri"],
            "mens_ethnic_and_draped": ["dhoti", "veshti", "mundu", "lungi", "pancha", "angavastram", "modi jacket"],
            "northeast_indian": ["mekhela", "gamusa", "phanek", "innaphi", "rignai", "risa", "riha", "naga", "puan", "jainsem", "dakmanda", "arunachal", "bakhu"],
            "himalayan_and_north": ["pheran", "goncha", "kullu", "kinnauri", "pashmina", "himachali", "pahari", "uttarakhand", "dogri"],
            "western_and_central": ["bandhani", "ajrakh", "kutchi", "rabari", "malwa", "gond", "rajasthani ghagra"],
            "eastern_and_southern": ["pavadai", "dhavani", "coorg", "kodagu"],
            "indian_modern_and_fusion": ["indo western", "indo-western", "saree gown", "dhoti pants", "dhoti dress", "cape kurta", "co-ord", "coord", "corset lehenga", "crop top lehenga", "palazzo jumpsuit", "kurta dress", "fusion"],
        }
        for fam, kws in keyword_macro_boosts.items():
            if any(kw in text_l for kw in kws):
                combined[fam] = combined.get(fam, 0.0) + 5.5

        max_s = max(combined.values())
        exp_s = {k: float(np.exp(v - max_s)) for k, v in combined.items()}
        tot = sum(exp_s.values()) or 1.0
        probs = {k: v / tot for k, v in exp_s.items()}
        sorted_fams = sorted(probs.items(), key=lambda kv: kv[1], reverse=True)
        best_fam, raw_top_p = sorted_fams[0]
        second_p = sorted_fams[1][1] if len(sorted_fams) > 1 else 0.0

        # Calibrated confidence via validation temperature
        top_p = self._calibrator.calibrate_probability(raw_top_p)

        textile = self.analyze_textile(work_image, description=description, subcategory=subcategory_hint)
        subcat, reg_cands = self._infer_subcategory_and_regions(
            macro_family=best_fam,
            description=description,
            subcategory_hint=subcategory_hint,
            textile=textile,
        )
        exact_after = self.registry.lookup_subcategory(subcat)
        if exact_after and subcategory_hint:
            best_fam = exact_after[0]

        comp_rep = indian_component_detector.detect(
            image if has_real_image else None,
            subcategory=subcat,
            macro_family=best_fam,
        )

        # Priority Kurta vs Kurti vs Kurta-Set refinement when explicit hint wasn't rigid
        if best_fam in {"kurta_and_ethnic_upperwear", "salwar_and_punjabi"} and not subcategory_hint:
            refined_sub, refined_macro = self._disambiguate_kurta_family(
                subcat, comp_rep=comp_rep, probe_probs=probe_probs, description=description
            )
            subcat = refined_sub
            if any(k in (description or "").lower() for k in ("kurta set", "kurta with")):
                best_fam = refined_macro

        construction = self.analyze_construction(
            macro_family=best_fam,
            subcategory=subcat,
            components=comp_rep.observed_component_ids or None,
        )
        context = self.analyze_cultural_context(
            macro_family=best_fam,
            subcategory=subcat,
            textile=textile,
            description=description,
        )

        canonical_cat = best_fam if best_fam in {"tops", "bottoms", "outerwear", "dresses_and_skirts", "footwear", "accessories"} else "traditional"
        exact_final = self.registry.lookup_subcategory(subcat)
        d_name = str(exact_final[2].get("display_name", subcat.replace("_", " ").title())) if exact_final else subcat.replace("_", " ").title()

        margin = raw_top_p - second_p
        no_evidence = (not has_real_image) and (not description) and (not subcategory_hint) and (not category_hint)
        if no_evidence:
            u_status = "INSUFFICIENT_EVIDENCE"
            req_conf = True
        elif top_p < 0.36:
            u_status = "UNKNOWN"
            req_conf = True
        elif margin < 0.08:
            u_status = "MULTIPLE_VALID_CATEGORIES"
            req_conf = True
        elif top_p < 0.45 or margin < 0.14:
            u_status = "AMBIGUOUS"
            req_conf = True
        else:
            u_status = "CONFIDENT"
            req_conf = False

        domain_stage = (
            "fusion"
            if best_fam == "indian_modern_and_fusion"
            else ("western" if canonical_cat != "traditional" else ("uncertain" if u_status in {"UNKNOWN", "INSUFFICIENT_EVIDENCE"} else "indian"))
        )
        hierarchical_stages = {
            "stage_1_global_family": "draped_unstitched" if not construction.is_stitched else ("layered_ensemble" if construction.construction_class == "layered" else "stitched_apparel"),
            "stage_2_cultural_domain": domain_stage,
            "stage_3_macro_family": best_fam,
            "stage_4_garment_category": canonical_cat,
            "stage_5_fine_subcategory": subcat,
            "stage_6_construction_class": construction.construction_class,
            "stage_7_uncertainty_status": u_status,
        }

        evidence_verified = [
            f"construction_class={construction.construction_class}",
            f"silhouette={construction.silhouette}",
            f"zari_visual_score={textile.metallic_zari_score:.2f}",
        ]
        if textile.weaving_technique:
            evidence_verified.append(f"weave={textile.weaving_technique}")
        if comp_rep.observed_component_ids:
            evidence_verified.append(f"observed_components={','.join(comp_rep.observed_component_ids[:6])}")

        evidence_uncertain = [
            "Physical fiber composition unverified without lab/label evidence",
            "Regional origin is a stylistic prior, not a guarantee",
        ]

        inf_mode = (
            str(self._probe_metadata.get("architecture", "trained_clip_probe"))
            if self._probe_model is not None
            else ("zero_shot_clip_hybrid" if img_feat is not None else "geometric_knowledge_fallback")
        )
        dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        return IndianFashionIntelligenceResult(
            macro_family=best_fam,
            canonical_category=canonical_cat,
            subcategory=subcat,
            display_name=d_name,
            confidence=round(float(np.clip(top_p, 0.30, 0.98)), 3),
            uncertainty_status=u_status,
            requires_confirmation=req_conf,
            inference_mode=inf_mode,
            hierarchical_stages=hierarchical_stages,
            component_report=comp_rep,
            calibration_status={
                "temperature": self._calibration_temperature,
                "raw_probability": round(raw_top_p, 4),
                "calibrated_probability": round(top_p, 4),
                "abstention_decision": self._calibrator.evaluate_abstention(top_p).get("decision"),
            },
            model_provenance={
                "clip_backbone": "openai/clip-vit-base-patch32",
                "dinov2_available": bool(self._dinov2 and self._dinov2.cached_weights_available),
                "probe_checkpoint": self._probe_metadata.get("checkpoint_path"),
                "commercial_training_permitted": self._probe_metadata.get("commercial_training_permitted"),
            },
            regional_candidates=reg_cands,
            textile=textile,
            construction=construction,
            cultural_context=context,
            evidence_verified=evidence_verified,
            evidence_uncertain=evidence_uncertain,
            embedding_512d=[round(float(x), 5) for x in img_feat[:64]] if img_feat is not None else [],
            latency_ms=dur_ms,
        )

    @staticmethod
    def _map_probe_label_to_macro(label: str) -> str:
        mapping = {
            "kurtas": "kurta_and_ethnic_upperwear",
            "kurtis": "kurta_and_ethnic_upperwear",
            "sarees": "sarees_and_draped",
            "regional_sarees_and_weaves": "sarees_and_draped",
            "mekhela_chador": "northeast_indian",
            "northeast_tribal_attire": "northeast_indian",
            "pheran_and_himalayan": "himalayan_and_north",
            "dhoti_and_veshti": "mens_ethnic_and_draped",
            "sherwani_and_nehru_jacket": "kurta_and_ethnic_upperwear",
            "lehenga_and_bridal": "lehenga_and_bridal",
            "regional_textile_swatches": "western_and_central",
            "salwar_and_patiala": "salwar_and_punjabi",
            "dupattas_and_stoles": "mens_ethnic_and_draped",
            "kurta_sets": "salwar_and_punjabi",
            "nehru_jackets": "kurta_and_ethnic_upperwear",
            "lehengas": "lehenga_and_bridal",
            "tshirts": "tops",
            "shirts": "tops",
            "jeans": "bottoms",
            "trousers": "bottoms",
            "dresses": "dresses_and_skirts",
            "skirts": "dresses_and_skirts",
            "jackets": "outerwear",
            "footwear": "footwear",
            "accessories": "accessories",
        }
        return mapping.get(label, label)

    def retrieve_similar_garments(
        self,
        query_image: Optional[Image.Image] = None,
        gallery_embeddings: Optional[List[Tuple[str, Dict[str, Any], np.ndarray]]] = None,
        *,
        top_k: int = 5,
        query_text: Optional[str] = None,
        filters: Optional[Dict[str, str]] = None,
        requester_owner_id: Optional[str] = None,
        commercial_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Owner-isolated, license-aware multimodal similarity retrieval supporting:
        - image-to-image, text-to-image, or joint multimodal query
        - regional, category, textile-technique, and construction filtering
        - private user wardrobe protection (never leaks across owner_id)
        """
        if not gallery_embeddings:
            return []
        q_img = self.encode_image(query_image) if query_image is not None else None
        q_txt = self.encode_text(query_text) if query_text else None
        if q_img is not None and q_txt is not None:
            q_emb = q_img * 0.6 + q_txt * 0.4
            q_norm = float(np.linalg.norm(q_emb)) or 1.0
            q_emb = q_emb / q_norm
        else:
            q_emb = q_img if q_img is not None else q_txt
        if q_emb is None:
            return []

        active_filters = {k: str(v).lower() for k, v in (filters or {}).items() if v}
        scored: List[Tuple[float, str, Dict[str, Any]]] = []
        for item_id, meta, emb in gallery_embeddings:
            # Strict privacy & owner isolation guard
            is_private = bool(meta.get("is_private_upload", False))
            item_owner = meta.get("owner_id")
            if is_private or item_owner is not None:
                if not requester_owner_id or str(item_owner) != str(requester_owner_id):
                    continue
            if commercial_only and not bool(meta.get("commercial_training_permitted", False)):
                continue

            # Attribute filters (region, category, macro_family, textile_technique, construction_type)
            skip = False
            for fk, fv in active_filters.items():
                mv = str(meta.get(fk, "")).lower()
                if fv not in mv:
                    skip = True
                    break
            if skip:
                continue

            norm = float(np.linalg.norm(emb)) or 1.0
            sim = float(np.dot(q_emb, emb / norm))
            scored.append((sim, item_id, meta))

        scored.sort(key=lambda t: t[0], reverse=True)
        return [
            {"item_id": iid, "similarity": round(sim, 4), "metadata": meta}
            for sim, iid, meta in scored[:top_k]
        ]


indian_fashion_intelligence = IndianFashionIntelligenceEngine()
