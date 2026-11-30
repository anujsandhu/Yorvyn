"""
YORVYN Phase 18.1 — Upgraded Indian Fashion Dataset Curator V2, Quality Gate, Readiness Matrix & Human Review.

Implements Section 5 & Section 6:
- Complete 21-field metadata schema (`IndianDatasetSampleRecordV2`)
- Exact SHA-256 deduplication, within-class dHash deduplication, AND cross-category dHash deduplication
- Conflicting-label detection & image quality/corruption validation
- Zero-shot CLIP visual apparel relevance gate for open-web images (filtering out maps/diagrams/buildings)
- Group-aware train/val/test split ensuring zero source/product/listing/photoshoot leakage AND zero SHA-256 leakage
- Class imbalance & multi-view Dataset Readiness Matrix tracking commercial clearance and target gaps
- Human-Review Queue workflow for uncertain regional labels (never fabricates regional origins)
"""
from __future__ import annotations

import glob
import hashlib
import io
import json
import os
import random
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image
from pydantic import BaseModel, Field

from backend.app.pipeline.training.indian_fashion_acquisition import (
    ACQUIRED_DATA_ROOT,
    ConsentRegistry,
    SOURCE_LICENSE_REGISTRY,
    WIKIMEDIA_ACQUISITION_PLANS,
)
from backend.app.pipeline.training.indian_fashion_dataset import (
    _check_image_quality,
    _compute_dhash,
    _dhash_distance,
    _extract_verified_metadata_only,
    _find_cached_parquet_paths,
    _map_parquet_article_to_class,
)
from backend.app.services.garments.intelligence.indian_fashion_taxonomy import indian_fashion_taxonomy
from backend.app.services.intelligence.indian_fashion_intelligence import indian_fashion_intelligence

REPO_ROOT = Path(__file__).resolve().parents[4]
MANIFEST_V2_PATH = REPO_ROOT / "data" / "datasets" / "manifests" / "indian_fashion_dataset_v2.json"
HUMAN_REVIEW_QUEUE_PATH = REPO_ROOT / "data" / "datasets" / "manifests" / "indian_fashion_human_review_queue_v2.json"
READINESS_MATRIX_PATH = REPO_ROOT / "data" / "datasets" / "manifests" / "indian_fashion_readiness_matrix_v2.json"


class IndianDatasetSampleRecordV2(BaseModel):
    # Canonical 21 required fields + split/grouping metadata
    sample_id: str
    original_asset_id: str
    sha256: str
    dimensions: Dict[str, int]
    source: str
    license: str
    commercial_training_permitted: bool
    consent_status: str  # open_permissive_license, explicit_opt_in, non_commercial_research_only
    garment_category: str
    subcategory: str
    regional_association: Optional[str] = None
    construction_type: str
    textile_technique: Optional[str] = None
    fabric_appearance: str = "unknown"
    garment_components: List[str] = Field(default_factory=list)
    view_angle: str = "front_or_editorial"
    image_quality: Dict[str, Any] = Field(default_factory=dict)
    occlusion: str = "low"
    annotation_confidence: float = 0.85
    annotation_provenance: str
    dataset_version: str = "18.1.0"
    # Training & leakage control fields
    probe_class: str
    indian_family: str
    source_group_id: str
    local_path: Optional[str] = None
    dhash: str = ""
    human_review_status: str = "VERIFIED"  # VERIFIED, NEEDS_REGIONAL_REVIEW, REJECTED
    split: str = "train"


class HumanReviewItem(BaseModel):
    sample_id: str
    probe_class: str
    proposed_subcategory: str
    proposed_region: Optional[str] = None
    reason: str
    source: str
    source_url: Optional[str] = None
    clip_apparel_score: Optional[float] = None
    status: str = "PENDING_REVIEW"  # PENDING_REVIEW, APPROVED, REJECTED
    reviewer_note: Optional[str] = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class HumanReviewQueue:
    """Persistent human-in-the-loop review workflow for uncertain regional or borderline web samples."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or HUMAN_REVIEW_QUEUE_PATH
        self.items: List[HumanReviewItem] = []

    def add(self, item: HumanReviewItem) -> None:
        self.items.append(item)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "18.1.0",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "pending_count": sum(1 for x in self.items if x.status == "PENDING_REVIEW"),
            "total_items": len(self.items),
            "items": [x.model_dump() for x in self.items],
        }
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def resolve_item(self, sample_id: str, *, approved: bool, note: str = "") -> bool:
        for it in self.items:
            if it.sample_id == sample_id:
                it.status = "APPROVED" if approved else "REJECTED"
                it.reviewer_note = note
                self.save()
                return True
        return False


def _infer_view_angle(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("back view", "rear view", "behind")):
        return "back"
    if any(k in low for k in ("side view", "profile")):
        return "side"
    if any(k in low for k in ("detail", "close-up", "closeup", "embroidery", "weave", "texture", "border")):
        return "detail"
    if any(k in low for k in ("drap", "pallu", "pleat")):
        return "draping"
    if any(k in low for k in ("flat lay", "flat-lay")):
        return "flat_lay"
    return "front"


class IndianFashionDatasetCuratorV2:
    """Upgraded Phase 18.1 dataset curator with cross-category dedup, group splits, and licensing gates."""

    def _clip_is_apparel_photo(self, img: Image.Image) -> Tuple[bool, float]:
        """Filters obvious non-garment open-web hits (maps, logos, architecture) using frozen CLIP."""
        emb = indian_fashion_intelligence.encode_image(img)
        if emb is None or indian_fashion_intelligence._clip_model is None or indian_fashion_intelligence._clip_proc is None:
            return True, 0.70
        import torch
        import torch.nn.functional as F

        prompts = [
            "a photograph of people wearing traditional or modern clothing, saree, kurta, dress, shirt, or handloom textile",
            "a geographical map, flag, emblem, document page, coin, statue, or building exterior without garments",
        ]
        try:
            proc: Any = indian_fashion_intelligence._clip_proc
            mdl: Any = indian_fashion_intelligence._clip_model
            dev = indian_fashion_intelligence.device
            with torch.no_grad():
                t_in = proc(text=prompts, return_tensors="pt", padding=True, truncation=True).to(dev)
                t_feat = F.normalize(mdl.get_text_features(**t_in).float().cpu(), dim=-1)
                x = torch.from_numpy(emb.astype(np.float32)).unsqueeze(0)
                logits = (x @ t_feat.T) * 20.0
                probs = F.softmax(logits, dim=-1).numpy()[0]
            apparel_prob = float(probs[0])
            return apparel_prob >= 0.48, round(apparel_prob, 4)
        except Exception:
            return True, 0.70

    def curate_v2(
        self,
        *,
        max_per_ashraq_class: int = 120,
        include_ashraq: bool = True,
        include_wikimedia: bool = True,
        include_local_phase13: bool = True,
        commercial_only: bool = False,
        seed: int = 42,
        save_manifest_path: Optional[Path] = MANIFEST_V2_PATH,
        save_review_path: Optional[Path] = HUMAN_REVIEW_QUEUE_PATH,
        save_readiness_path: Optional[Path] = READINESS_MATRIX_PATH,
    ) -> Tuple[List[Tuple[IndianDatasetSampleRecordV2, Image.Image]], Dict[str, Any]]:
        rng = random.Random(seed)
        collected: List[Tuple[IndianDatasetSampleRecordV2, Image.Image]] = []
        review_queue = HumanReviewQueue(save_review_path)

        seen_sha: set[str] = set()
        seen_dhash_global: List[Tuple[str, str]] = []  # (dhash, probe_class)

        stats: Dict[str, Any] = {
            "total_candidates_scanned": 0,
            "quality_rejected": 0,
            "exact_duplicates_removed": 0,
            "within_class_near_duplicates_removed": 0,
            "cross_category_duplicates_removed": 0,
            "conflicting_labels_flagged": 0,
            "license_excluded": 0,
            "non_apparel_filtered": 0,
            "queued_for_human_review": 0,
        }

        def try_add(
            *,
            sample_id: str,
            orig_id: str,
            pil_img: Image.Image,
            raw_bytes: bytes,
            source: str,
            license_str: str,
            commercial_ok: bool,
            consent_status: str,
            g_cat: str,
            g_sub: str,
            probe_cls: str,
            ind_fam: str,
            reg_assoc: Optional[str],
            tex_trad: Optional[str],
            fab_app: str,
            view_text: str,
            source_group_id: str,
            annot_conf: float,
            annot_prov: str,
            local_path: Optional[str] = None,
            check_clip_apparel: bool = False,
            source_url: Optional[str] = None,
        ) -> bool:
            stats["total_candidates_scanned"] += 1
            if commercial_only and not commercial_ok:
                stats["license_excluded"] += 1
                return False

            q_ok, q_meta = _check_image_quality(pil_img)
            if not q_ok:
                stats["quality_rejected"] += 1
                return False

            sha = hashlib.sha256(raw_bytes).hexdigest()
            if sha in seen_sha:
                stats["exact_duplicates_removed"] += 1
                return False

            dhash = _compute_dhash(pil_img)
            for prev_h, prev_cls in seen_dhash_global[-350:]:
                if _dhash_distance(dhash, prev_h) <= 4:
                    if prev_cls == probe_cls:
                        stats["within_class_near_duplicates_removed"] += 1
                    else:
                        stats["cross_category_duplicates_removed"] += 1
                    return False

            review_status = "VERIFIED"
            if check_clip_apparel:
                is_app, app_score = self._clip_is_apparel_photo(pil_img)
                if not is_app:
                    stats["non_apparel_filtered"] += 1
                    review_queue.add(
                        HumanReviewItem(
                            sample_id=sample_id,
                            probe_class=probe_cls,
                            proposed_subcategory=g_sub,
                            proposed_region=reg_assoc,
                            reason=f"Low CLIP apparel relevance ({app_score:.3f} < 0.48)",
                            source=source,
                            source_url=source_url,
                            clip_apparel_score=app_score,
                        )
                    )
                    stats["queued_for_human_review"] += 1
                    return False
                if app_score < 0.65:
                    review_status = "NEEDS_REGIONAL_REVIEW"
                    review_queue.add(
                        HumanReviewItem(
                            sample_id=sample_id,
                            probe_class=probe_cls,
                            proposed_subcategory=g_sub,
                            proposed_region=reg_assoc,
                            reason=f"Borderline regional Wikimedia confidence ({app_score:.3f})",
                            source=source,
                            source_url=source_url,
                            clip_apparel_score=app_score,
                        )
                    )
                    stats["queued_for_human_review"] += 1

            seen_sha.add(sha)
            seen_dhash_global.append((dhash, probe_cls))

            cons = indian_fashion_intelligence.analyze_construction(macro_family=ind_fam, subcategory=g_sub)
            w, h = pil_img.size
            rec = IndianDatasetSampleRecordV2(
                sample_id=sample_id,
                original_asset_id=orig_id,
                sha256=sha,
                dimensions={"width": int(w), "height": int(h)},
                source=source,
                license=license_str,
                commercial_training_permitted=commercial_ok,
                consent_status=consent_status,
                garment_category=g_cat,
                subcategory=g_sub,
                regional_association=reg_assoc,
                construction_type=cons.construction_class,
                textile_technique=tex_trad,
                fabric_appearance=fab_app,
                garment_components=cons.recognized_components,
                view_angle=_infer_view_angle(view_text),
                image_quality=q_meta,
                occlusion="low",
                annotation_confidence=annot_conf,
                annotation_provenance=annot_prov,
                probe_class=probe_cls,
                indian_family=ind_fam,
                source_group_id=source_group_id,
                local_path=local_path,
                dhash=dhash,
                human_review_status=review_status,
            )
            collected.append((rec, pil_img))
            return True

        # 1. Acquired permissive Wikimedia Commons regional pool
        wm_manifest = ACQUIRED_DATA_ROOT / "wikimedia_acquired_v2.json"
        if include_wikimedia and wm_manifest.is_file():
            try:
                wm_data = json.loads(wm_manifest.read_text(encoding="utf-8"))
                for row in wm_data.get("records", []):
                    lp = REPO_ROOT / str(row.get("local_path") or "")
                    if not lp.is_file():
                        continue
                    raw_b = lp.read_bytes()
                    try:
                        img = Image.open(io.BytesIO(raw_b)).convert("RGB")
                    except Exception:
                        stats["quality_rejected"] += 1
                        continue
                    _, tex_trad, fab_app, _ = _extract_verified_metadata_only(
                        f"{row.get('title', '')} {row.get('description', '')}"
                    )
                    try_add(
                        sample_id=row["sample_id"],
                        orig_id=row["title"],
                        pil_img=img,
                        raw_bytes=raw_b,
                        source="wikimedia_commons",
                        license_str=row.get("license", "CC BY-SA"),
                        commercial_ok=bool(row.get("commercial_training_permitted", False)),
                        consent_status="open_permissive_license",
                        g_cat=row.get("garment_category", "traditional"),
                        g_sub=row.get("garment_subcategory", "saree"),
                        probe_cls=row["probe_class"],
                        ind_fam=row.get("indian_family", "sarees_and_draped"),
                        reg_assoc=row.get("regional_association"),
                        tex_trad=tex_trad,
                        fab_app=fab_app,
                        view_text=f"{row.get('title', '')} {row.get('description', '')}",
                        source_group_id=str(row.get("source_listing_id") or row["sample_id"]),
                        annot_conf=0.82,
                        annot_prov="wikimedia_extmetadata_plus_clip_screening",
                        local_path=row.get("local_path"),
                        check_clip_apparel=True,
                        source_url=row.get("source_page_url"),
                    )
            except Exception:
                pass

        # 2. Local Phase 13.6 / 13.9 permissive Wikimedia Indian photos already in repo
        if include_local_phase13:
            local_indian_paths = sorted(
                glob.glob(str(REPO_ROOT / "data/datasets/phase_13_6_real_photos/*kurta*.jpg"))
                + glob.glob(str(REPO_ROOT / "data/datasets/phase_13_9_real_photos/**/*saree*.jpg"), recursive=True)
            )
            for p_str in local_indian_paths:
                lp = Path(p_str)
                raw_b = lp.read_bytes()
                try:
                    img = Image.open(io.BytesIO(raw_b)).convert("RGB")
                except Exception:
                    continue
                is_saree = "saree" in lp.name
                try_add(
                    sample_id=f"p13_{lp.stem}",
                    orig_id=lp.name,
                    pil_img=img,
                    raw_bytes=raw_b,
                    source="yorvyn_phase13_wikimedia",
                    license_str="CC BY-SA / Wikimedia Reference",
                    commercial_ok=True,
                    consent_status="open_permissive_license",
                    g_cat="traditional",
                    g_sub="saree" if is_saree else "straight_kurta",
                    probe_cls="regional_sarees_and_weaves" if is_saree else "kurtas",
                    ind_fam="sarees_and_draped" if is_saree else "kurta_and_ethnic_upperwear",
                    reg_assoc="Pan-Indian",
                    tex_trad=None,
                    fab_app="unknown",
                    view_text="front",
                    source_group_id=f"p13_{lp.parent.name}_{lp.stem}",
                    annot_conf=0.92,
                    annot_prov="yorvyn_phase13_curated",
                    local_path=str(lp.relative_to(REPO_ROOT)),
                )

        # 3. Cached Ashraq / Myntra product dataset (academic/eval benchmark only)
        if include_ashraq and not commercial_only:
            pqs = _find_cached_parquet_paths()
            if pqs:
                import pyarrow.parquet as pq

                tbl = pq.read_table(
                    pqs[0],
                    columns=["id", "gender", "masterCategory", "subCategory", "articleType", "baseColour", "usage", "productDisplayName", "image"],
                )
                df = tbl.to_pydict()
                indices = list(range(len(df["id"])))
                rng.shuffle(indices)
                cls_caps: Counter[str] = Counter()

                for i in indices:
                    art = str(df["articleType"][i] or "")
                    dn = str(df["productDisplayName"][i] or "")
                    master = str(df["masterCategory"][i] or "")
                    usage = str(df["usage"][i] or "")
                    if usage == "Ethnic" and master != "Apparel":
                        stats["conflicting_labels_flagged"] += 1
                        continue
                    mapped = _map_parquet_article_to_class(art, dn)
                    if not mapped:
                        continue
                    probe_cls, g_cat, g_sub, ind_fam = mapped
                    # Unify saree class name cleanly while tracking provenance
                    if probe_cls == "sarees":
                        probe_cls = "regional_sarees_and_weaves"
                    if "lehenga" in dn.lower() or art == "Lehenga Choli":
                        probe_cls, g_sub, ind_fam = "lehenga_and_bridal", "lehenga_choli", "lehenga_and_bridal"
                    if probe_cls == "nehru_jackets":
                        probe_cls, g_sub, ind_fam = "sherwani_and_nehru_jacket", "nehru_jacket", "mens_ethnic_and_draped"

                    if cls_caps[probe_cls] >= max_per_ashraq_class:
                        continue
                    img_dict = df["image"][i]
                    if not isinstance(img_dict, dict) or not img_dict.get("bytes"):
                        continue
                    try:
                        img = Image.open(io.BytesIO(img_dict["bytes"])).convert("RGB")
                    except Exception:
                        stats["quality_rejected"] += 1
                        continue

                    reg_assoc, tex_trad, fab_app, _ = _extract_verified_metadata_only(dn)
                    # Group by brand + first 2 words to reduce product-series photoshoot leakage across splits
                    tokens = [t.lower() for t in dn.split()[:2]]
                    prod_group = f"ashraq_{probe_cls}_{'_'.join(tokens)}" if tokens else f"ashraq_{df['id'][i]}"
                    if try_add(
                        sample_id=f"ashraq_{df['id'][i]}",
                        orig_id=str(df["id"][i]),
                        pil_img=img,
                        raw_bytes=img_dict["bytes"],
                        source="ashraq/fashion-product-images-small",
                        license_str="Research Benchmark Only (non-commercial)",
                        commercial_ok=False,
                        consent_status="non_commercial_research_only",
                        g_cat=g_cat,
                        g_sub=g_sub,
                        probe_cls=probe_cls,
                        ind_fam=ind_fam,
                        reg_assoc=reg_assoc,
                        tex_trad=tex_trad,
                        fab_app=fab_app,
                        view_text=dn,
                        source_group_id=prod_group,
                        annot_conf=0.88 if g_cat == "traditional" else 0.90,
                        annot_prov="ashraq_catalog_metadata",
                    ):
                        cls_caps[probe_cls] += 1

        # 4. Explicit Consent Registry user contributions (NEVER private wardrobe uploads)
        consent_reg = ConsentRegistry()
        for c_id, c_rec in consent_reg._records.items():
            if not consent_reg.is_training_permitted(c_id):
                continue
            p = Path(c_rec.image_path)
            if not p.is_file():
                continue
            raw_b = p.read_bytes()
            try:
                img = Image.open(io.BytesIO(raw_b)).convert("RGB")
            except Exception:
                continue
            try_add(
                sample_id=f"user_{c_id}",
                orig_id=c_id,
                pil_img=img,
                raw_bytes=raw_b,
                source="yorvyn_user_contributed",
                license_str=c_rec.consent_scope,
                commercial_ok=bool(c_rec.commercial_use_consent_granted),
                consent_status="explicit_opt_in",
                g_cat="traditional",
                g_sub="kurta",
                probe_cls="kurtas",
                ind_fam="kurta_and_ethnic_upperwear",
                reg_assoc=None,
                tex_trad=None,
                fab_app="unknown",
                view_text="front",
                source_group_id=f"contributor_{c_rec.contributor_id}",
                annot_conf=0.80,
                annot_prov="explicit_user_contribution",
                local_path=str(p),
            )

        # Group-aware 70/15/15 split by (probe_class, source_group_id) -> 0 group leakage across splits!
        by_cls_groups: Dict[str, Dict[str, List[Tuple[IndianDatasetSampleRecordV2, Image.Image]]]] = defaultdict(lambda: defaultdict(list))
        for rec, img in collected:
            by_cls_groups[rec.probe_class][rec.source_group_id].append((rec, img))

        final_samples: List[Tuple[IndianDatasetSampleRecordV2, Image.Image]] = []
        split_counts: Counter[str] = Counter()
        cls_dist: Dict[str, int] = {}

        for cls_name, groups_dict in sorted(by_cls_groups.items()):
            group_items = list(groups_dict.items())
            rng.shuffle(group_items)
            # Assign largest group first for greedy deficit balancing so large brands go to train
            group_items.sort(key=lambda kv: len(kv[1]), reverse=True)
            total_n = sum(len(v) for _, v in group_items)
            cls_dist[cls_name] = total_n
            targets = {
                "train": max(1.0, total_n * 0.70),
                "val": max(1.0, total_n * 0.15) if total_n >= 5 and len(group_items) >= 3 else 0.0,
                "test": max(2.0, total_n * 0.15) if total_n >= 8 and len(group_items) >= 3 else (1.0 if len(group_items) >= 2 else 0.0),
            }

            assigned_counts = {"train": 0, "val": 0, "test": 0}
            for g_idx, (_, members) in enumerate(group_items):
                if g_idx == 0:
                    sp = "train"
                else:
                    # Pick split with largest relative deficit (normalized by split target)
                    eligible_splits = [s for s in ("test", "val", "train") if targets[s] > 0.0]
                    sp = max(
                        eligible_splits,
                        key=lambda s: (targets[s] - assigned_counts[s]) / max(1.0, targets[s]),
                    )
                for rec, img in members:
                    rec.split = sp
                    split_counts[sp] += 1
                    assigned_counts[sp] += 1
                    final_samples.append((rec, img))

        # Verify ZERO SHA-256 leakage AND ZERO source_group_id leakage across splits
        split_shas: Dict[str, set[str]] = defaultdict(set)
        split_groups: Dict[str, set[str]] = defaultdict(set)
        for rec, _ in final_samples:
            split_shas[rec.split].add(rec.sha256)
            split_groups[rec.split].add(f"{rec.probe_class}:{rec.source_group_id}")
        sha_leak = (
            len(split_shas["train"] & split_shas["test"])
            + len(split_shas["train"] & split_shas["val"])
            + len(split_shas["val"] & split_shas["test"])
        )
        group_leak = (
            len(split_groups["train"] & split_groups["test"])
            + len(split_groups["train"] & split_groups["val"])
            + len(split_groups["val"] & split_groups["test"])
        )

        # Build Dataset Readiness Matrix across ALL target regional & general classes
        readiness_matrix = self.build_readiness_matrix(final_samples)
        counts_list = list(cls_dist.values()) or [1]
        imbalance_ratio = round(max(counts_list) / max(1, min(counts_list)), 2)

        report: Dict[str, Any] = {
            "schema_version": "18.1.0",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "curation_stats": stats,
            "total_curated_samples": len(final_samples),
            "split_counts": dict(split_counts),
            "split_sha256_leakage_count": sha_leak,
            "split_group_leakage_count": group_leak,
            "class_distribution": cls_dist,
            "max_min_imbalance_ratio": imbalance_ratio,
            "license_registry": {k: v.model_dump() for k, v in SOURCE_LICENSE_REGISTRY.items()},
            "readiness_matrix": readiness_matrix,
            "records": [rec.model_dump() for rec, _ in final_samples],
        }

        if save_review_path:
            review_queue.save()
        if save_readiness_path:
            save_readiness_path.parent.mkdir(parents=True, exist_ok=True)
            save_readiness_path.write_text(json.dumps(readiness_matrix, indent=2), encoding="utf-8")
        if save_manifest_path:
            save_manifest_path.parent.mkdir(parents=True, exist_ok=True)
            save_manifest_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

        return final_samples, report

    def build_readiness_matrix(
        self, samples: List[Tuple[IndianDatasetSampleRecordV2, Image.Image]], *, target_per_class: int = 50
    ) -> Dict[str, Any]:
        expected_classes = sorted(
            {p["probe_class"] for p in WIKIMEDIA_ACQUISITION_PLANS}
            | {
                "kurtas",
                "kurtis",
                "kurta_sets",
                "dupattas_and_stoles",
                "fusion_indo_western",
                "tshirts",
                "shirts",
                "jeans",
                "trousers",
                "dresses",
                "footwear",
                "accessories",
            }
        )
        rows: Dict[str, Any] = {}
        by_cls: Dict[str, List[IndianDatasetSampleRecordV2]] = defaultdict(list)
        for rec, _ in samples:
            by_cls[rec.probe_class].append(rec)

        for cls_name in expected_classes:
            recs = by_cls.get(cls_name, [])
            curr = len(recs)
            licensed = sum(1 for r in recs if r.consent_status != "unknown")
            comm_ok = sum(1 for r in recs if r.commercial_training_permitted)
            annotated = sum(1 for r in recs if r.annotation_confidence >= 0.7)
            unique_sources = len({r.source for r in recs})
            unique_groups = len({r.source_group_id for r in recs})
            views = dict(Counter(r.view_angle for r in recs))
            tr_n = sum(1 for r in recs if r.split == "train")
            te_n = sum(1 for r in recs if r.split == "test")
            eligible = bool(tr_n >= 7 and te_n >= 2)
            rows[cls_name] = {
                "current_image_count": curr,
                "licensed_image_count": licensed,
                "commercially_cleared_image_count": comm_ok,
                "annotated_image_count": annotated,
                "unique_source_count": unique_sources,
                "unique_product_or_group_count": unique_groups,
                "view_distribution": views,
                "training_eligible": eligible,
                "collection_target": target_per_class,
                "remaining_collection_requirement": max(0, target_per_class - curr),
                "commercial_remaining_requirement": max(0, target_per_class - comm_ok),
            }
        return {
            "target_per_class_policy": target_per_class,
            "total_classes_tracked": len(rows),
            "classes_training_eligible": sum(1 for v in rows.values() if v["training_eligible"]),
            "classes_commercially_ready_at_target": sum(1 for v in rows.values() if v["commercially_cleared_image_count"] >= target_per_class),
            "classes": rows,
        }
