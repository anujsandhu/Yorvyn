# YORVYN — PHASE 18.1: INDIAN FASHION DATASET EXPANSION, FINE-GRAINED RECOGNITION & CULTURAL VISUAL INTELLIGENCE

**Date:** 2026-11-30  
**Branch:** `release/stabilize-17.4`  
**Previous Phase:** [YORVYN_PHASE_18_0_INDIAN_FASHION_INTELLIGENCE.md](file:///Users/anujsandhu/Projects/yorvyn/docs/engineering/YORVYN_PHASE_18_0_INDIAN_FASHION_INTELLIGENCE.md)  
**Benchmark Artifact:** [YORVYN_INDIAN_FASHION_BENCHMARK_V2.json](file:///Users/anujsandhu/Projects/yorvyn/docs/reports/YORVYN_INDIAN_FASHION_BENCHMARK_V2.json)  
**Model Card:** [YORVYN_INDIAN_FASHION_V2_MODEL_CARD.json](file:///Users/anujsandhu/Projects/yorvyn/docs/reports/YORVYN_INDIAN_FASHION_V2_MODEL_CARD.json)

---

## 1. Phase 18.0 Audit & Executive Verdict

**Final Certification Status:** `PHASE_18_1_PARTIAL`

Phase 18.1 closes all architectural, component-intelligence, multi-view, calibration, and Wikimedia Commons dataset-expansion gaps from Phase 18.0 while preserving full Western regression safety (`759` backend tests passing, `0` failed, `0` Pyrefly errors).

The acceptance state is recorded strictly as **`PHASE_18_1_PARTIAL`** rather than `PHASE_18_1_ACCEPTED` for two explicit, transparent governance reasons:
1. Per the 50-verified-images-per-class commercial collection threshold (`target_per_class_policy = 50`), **`0 / 21` classes** currently meet the commercial-cleared minimum (`197` permissive Wikimedia/Phase-13 samples acquired so far across 10 Indian classes, max class `regional_sarees_and_weaves = 38`, `fusion_indo_western = 0`).
2. While `20 / 21` classes are training-eligible in the combined benchmark split (`878 train / 193 val / 210 test`), the combined `indian_western_v2_calibrated.pt` benchmark checkpoint mixes open Wikimedia assets (`commercial_training_permitted: true`) with `ashraq/fashion-product-images-small` (`commercial_training_permitted: false`), restricting this checkpoint to internal evaluation until commercially cleared assets replace Ashraq.

---

## 2. Resolved Phase 18.0 Discrepancies

Verified directly against `data/datasets/manifests/indian_fashion_dataset_v1.json` and `YORVYN_INDIAN_FASHION_BENCHMARK_V1.json`:
- **Full V1 Curated Manifest (`14` classes):** `1,184` samples split **`825 train / 175 val / 184 test`** (Phase 18.0 Report Section 5).
- **V1 Eligible Probe Split (`13` classes):** **`823 train / 175 val / 183 test`** (`1,181` samples, Phase 18.0 Report Section 1).
- **Exact Root Delta:** Class `nehru_jackets` had `3` curated samples (`2 train, 0 val, 1 test`) below `min_samples_per_class = 12` and was excluded from supervised probe training/testing (`825 - 2 = 823`, `184 - 1 = 183`). Both artifacts are preserved immutably.

---

## 3. Dataset Source Registry & Acquisition Engine

Implemented in [indian_fashion_acquisition.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/pipeline/training/indian_fashion_acquisition.py):
- **`WikimediaCommonsAcquirer`:** Uses official Wikimedia Commons MediaWiki API (`action=query`, `categorymembers` & `search`) with polite User-Agent & rate limiting, inspecting `extmetadata.LicenseShortName` via `evaluate_wikimedia_license()`. Rejects `NC`, `ND`, `All rights reserved`, `Fair use`, and SVG/PDF/maps/buildings.
- **Consent & Governance (`ConsentRegistry`):** Implements `UserContributionConsentRecord` enforcing separate upload consent vs model training opt-in (`is_training_permitted`) plus hard revocation and file deletion (`revoke_and_delete()`). Private wardrobe uploads are strictly excluded from training pools.

---

## 4. Licensing Matrix (`SOURCE_LICENSE_REGISTRY`)

| Source ID | License Summary | Commercial Training | Attribution |
| :--- | :--- | :--- | :--- |
| `wikimedia_commons` | `CC0` / `Public Domain` / `CC BY` / `CC BY-SA` | **Yes** (per-file verified) | Yes |
| `yorvyn_phase13_wikimedia` | `CC BY` / `CC BY-SA` reference archive | **Yes** | Yes |
| `ashraq/fashion-product-images-small` | Research / unverified catalog rights | **No** (eval benchmark only) | Yes |
| `detection-datasets/fashionpedia` | `CC BY-NC-SA 4.0` | **No** (`NC` clause) | Yes |
| `yorvyn_user_contributed` | Explicit contributor opt-in (`ConsentRegistry`) | Opt-in & revocable | No |

---

## 5. Dataset Coverage & Wikimedia Commons Expansion

`WikimediaCommonsAcquirer().acquire_pool()` legally acquired **`218`** real permissive photographs (`11` network failures skipped) across 9 underrepresented regional & craft groups into `data/datasets/indian_fashion_v2/wikimedia/` (gitignored under `data/datasets/`):
- `regional_sarees_and_weaves`: `33` | `dhoti_and_veshti`: `30` | `lehenga_and_bridal`: `28` | `regional_textile_swatches`: `24`
- `northeast_tribal_attire`: `22` | `sherwani_and_nehru_jacket`: `22` | `mekhela_chador`: `20` | `salwar_and_punjabi`: `20` | `pheran_and_himalayan`: `19`

---

## 6. Annotation Quality, Deduplication & Zero-Leakage Splits

Implemented in [indian_fashion_dataset_v2.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/pipeline/training/indian_fashion_dataset_v2.py) (`IndianFashionDatasetCuratorV2`):
- **Schema:** 21+ required provenance/annotation fields (`IndianDatasetSampleRecordV2`), version `18.1.0`.
- **Curation Telemetry (`curation_stats`):** `2,720` candidates scanned -> `17` exact SHA-256 duplicates removed, `819` within-class `dHash <= 4` near-duplicates removed, **`574` cross-category `dHash <= 4` duplicates removed**, `117` conflicting non-apparel Ethnic labels flagged, `29` non-apparel Wikimedia files filtered via CLIP relevance screening, and `74` low/borderline items queued in `HumanReviewQueue`.
- **Zero-Leakage Group Splits:** Normalized group-deficit assignment grouped by `source_group_id` -> **`1,281` curated samples** (`878 train / 193 val / 210 test`), **`split_sha256_leakage_count = 0`**, **`split_group_leakage_count = 0`**, imbalance ratio reduced from `40.0` (V1) to **`11.27`** (V2).

---

## 7. Class Distribution & Readiness Matrix

Across **21 tracked classes** (`DatasetReadinessMatrix`), **`20 / 21`** classes are training-eligible (`kurtas=124`, `regional_sarees_and_weaves=89`, `kurtis=71`, `salwar_and_patiala=36`, `lehenga_and_bridal=27`, `dhoti_and_veshti=26`, `dupattas_and_stoles=21`, `regional_textile_swatches=20`, `sherwani_and_nehru_jacket=19`, `mekhela_chador=18`, `pheran_and_himalayan=17`, `salwar_and_punjabi=17`, `kurta_sets=12`, `northeast_tribal_attire=11`, plus 7 Western holdout classes `89–120` each). `fusion_indo_western` remains at `0` real samples. Commercial-cleared pool totals `197` deduplicated samples.

---

## 8. Model Architecture & Hierarchical Intelligence

Implemented in [indian_fashion_intelligence.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/intelligence/indian_fashion_intelligence.py):
- **Dual-Backbone Frozen Feature Fusion (`896-d`):** L2-normalized `openai/clip-vit-base-patch32` (`512-d`) + `facebook/dinov2-small` CLS (`384-d`) feeding calibrated `CLIPProbeMLP` (`indian_western_v2_calibrated.pt`, SHA-256 `243e4553...1b7cb`).
- **7-Stage Hierarchical Classification & Abstention:** Outputs stages `1` through `7` (`hierarchical_stages`), explicit abstention (`UNKNOWN`, `AMBIGUOUS`, `INSUFFICIENT_EVIDENCE`, `MULTIPLE_VALID_CATEGORIES`), and validation-fitted temperature scaling (`ConfidenceCalibrator`, `T = 0.775`).
- **Priority Disambiguators:** `_disambiguate_kurta_family()` combines SegFormer/mask lower-garment bifurcation, dupatta diagonal cues, placket, side slits, aspect ratio, and visual probabilities; draped menswear/womenswear separation enforces `construction_class="unstitched"` for `dhoti`/`veshti`/`mundu`/`lungi`.

---

## 9. Training Experiments & Validation Calibration

Implemented in [indian_fashion_training_v2.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/pipeline/training/indian_fashion_training_v2.py):
- Deterministic seed (`42`), inverse-sqrt class weights with label smoothing (`0.04`), validation-only temperature grid optimization minimizing NLL (`0.55..2.50`) without touching the test split.
- Calibration metrics on `210`-sample V2 test split:
  - Zero-shot CLIP ECE: **`0.4610`** (`NLL=2.2354`, `Brier=0.8290`)
  - V2 Calibrated CLIP-Only (512-d): Pre-cal ECE `0.1017` -> Calibrated ECE **`0.0341`** (`NLL=0.5258`, `Brier=0.2549`, `T=0.70`)
  - V2 Calibrated CLIP + DINOv2 (896-d): Pre-cal ECE `0.0971` -> Calibrated ECE **`0.0485`** (`NLL=0.4660`, `Brier=0.2143`, `T=0.775`)
  - Selective Risk-vs-Coverage (`896-d` at `threshold >= 0.85`): **`67.62%`** coverage -> **`97.89%`** accuracy (`2.11%` risk).

---

## 10. Held-Out Classification Comparison (Same 21-Class 210-Sample Test Set)

| Model Variant | Top-1 Acc | Macro F1 | Indian Subset | Western Subset | ECE |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1. Zero-Shot OpenAI CLIP ViT-B/32 | `59.52%` | `0.4345` | `21.11%` | `90.60%` | `0.4610` |
| 2. Phase 18.0 V1 Probe on V2 Test Set | `77.62%` (`88.59%` V1-shared) | — | — | — | — |
| 3. V2 Calibrated CLIP-Only (`512-d`) | `82.38%` | `0.7182` | `68.89%` | `94.02%` | **`0.0341`** |
| 4. V2 Calibrated CLIP+DINOv2 (`896-d`) | **`86.19%`** | **`0.7586`** | **`74.44%`** | **`96.58%`** | `0.0485` |
| 5. V2 Component-Assisted Hierarchical | **`86.19%`** | **`0.7586`** | **`74.44%`** | **`96.58%`** | `0.0497` |

**Priority Kurta / Kurti / Kurta-Set F1:** `kurtas = 0.7907` (`n=22`), `kurtis = 0.6316` (`n=11`), `kurta_sets = 1.0000` (`n=3`), `salwar_and_patiala = 1.0000` (`n=13`).  
**Newly Trained Regional F1:** `pheran_and_himalayan = 1.0000`, `lehenga_and_bridal = 0.8571`, `mekhela_chador = 0.7500`, `regional_sarees_and_weaves = 0.7273`, `dhoti_and_veshti = 0.5714`, `sherwani_and_nehru_jacket = 0.5000`, `regional_textile_swatches = 0.3333`, `northeast_tribal_attire = 0.0000` (`n=2` weak class).

---

## 11. Component-Level Visual Intelligence

Implemented in [indian_component_detector.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/garments/intelligence/indian_component_detector.py) (`IndianComponentDetector`):
- Localizes visible family-specific parts (`pallu`, `pleats`, `border`, `body`, `blouse`, `underskirt`, `chador_wrap`, `mekhela_skirt`, `kameez`, `salwar`, `churidar`, `dupatta`, `choli`, `skirt_panels`, `waistband`, `can_can`, `placket`, `collar`, `sleeve`, `side_slits`, `hem`, `unstitched_wrap`, `dhoti_pleats`, `shawl`, `cap`) using foreground/HSV-zari/Sobel/SegFormer cues.
- Average `5.47` verified components detected per test image with `zero_fabrication_verified: true` (`NOT_OBSERVED` returned when image or occluded inner parts like `underskirt`/`cap` are absent).

---

## 12. Textile & Surface-Technique Intelligence

Extended `analyze_textile()` covers all 19 surface decorations/craft techniques (`zari`, `zardozi`, `gota_patti`, `phulkari`, `chikankari`, `kantha`, `kasuti`, `mirror_work`, `bandhani`, `lehariya`, `ajrakh`, `bagru`, `kalamkari`, `ikat`, `jamdani`, `aari`, `resham`, `sequin_work`, `beadwork`) and all 9 visual fabric appearances (`cotton`, `silk`, `wool`, `linen`, `velvet`, `chiffon`, `georgette`, `organza`, `denim`), strictly enforcing `is_laboratory_composition = False`.

---

## 13. Multi-View Understanding & Similarity Retrieval

Implemented in [indian_multiview_analyzer.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/intelligence/indian_multiview_analyzer.py) (`IndianMultiViewAnalyzer`):
- **Benchmark V2 Multi-View Checks:** Dual-view (`front` + `back`) confirms `multi_view_validated` with `posterior_surface_status = OBSERVED`; unlabeled 88% center-crop test rejects `crop_duplicate_rejected_count = 1` (`independent_views_used = 1`), preventing crop leakage. Cross-domain mismatch triggers `CONTRADICTED`.
- **Owner-Isolated Retrieval:** `retrieve_similar_garments()` supports image-to-image, text-to-image (`encode_text()`), attribute filters, and strict `owner_id` isolation -> `mean_precision_at_3 = 0.8611` (`60` test queries over `878`-sample train gallery).

---

## 14. 3D Reconstruction & Authenticated API Extensions

- Wired `EvidenceDriven3DPlan` into [traditional_engine.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/garments/reconstruction/traditional_engine.py) & [indian_draped_engine.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/garments/reconstruction/indian_draped_engine.py) (`provenance_tier` separated cleanly across `pattern_constructed`, `image_derived`, and `multi_view_validated`), verified with `penetration_count == 0` and valid GLB export.
- Extended `POST /api/intelligence/indian-fashion/analyze` in [intelligence_routes.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/api/intelligence_routes.py) backward-compatibly with optional `rear_image`/`side_image`, returning `multiview_fusion` and `dataset_provenance_policy`.

---

## 15. Regression & Verification Gates

- **Phase 18.1 Test Suite (`test_phase18_1_indian_fashion_visual_intelligence.py`):** `7 passed, 0 failed` (`11.05s`)
- **Phase 18.0 Test Suite (`test_phase18_0_indian_fashion_intelligence.py`):** `16 passed, 0 failed` (`12.91s`)
- **Full Backend Pytest Suite:** **`759 passed, 0 failed, 4 skipped`** (`216.02s`) — `0` Western or Phase 14–18.0 regressions.
- **Static Type & Compile Checks:** `pyrefly check backend/app` (`0` errors), `pyrefly check backend/tests` (`0` errors), `python -m compileall -q backend/app backend/tests` (exit `0`).
- **Frontend:** `npx tsc --noEmit` (exit `0`), Vitest **`33` files / `393` tests passed**, Vite build `✓ built in 5.24s`.

---

## 16. Known Limitations, Commercial Readiness & Next Priorities

1. **Known Weak / Zero-Sample Visual Classes:** `northeast_tribal_attire` (`test_support=2`, `F1=0.00`), `regional_textile_swatches` (`F1=0.33`, `n=3`), and `fusion_indo_western` (`0` labeled real photos) require larger curated regional corpora before autonomous classification claims.
2. **Commercial Readiness:** Only `wikimedia_commons`, `yorvyn_phase13_wikimedia`, and explicit opt-in `ConsentRegistry` pools (`197` images) are commercially cleared. Commercial deployment requires collecting `>= 50` commercially cleared images per class (`500–1,000+` multi-view partner/museum/consented samples) and retraining purely on the commercial-cleared split (`commercial_only=True`).
3. **Next Priorities:** Acquire Indo-Western fusion and multi-view garment pairs, enrich SegFormer-level pixel masks for saree pallu/blouse boundaries, and deploy partner consent ingestion via `ConsentRegistry`.
