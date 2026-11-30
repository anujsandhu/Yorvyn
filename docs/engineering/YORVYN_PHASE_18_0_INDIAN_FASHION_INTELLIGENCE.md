# YORVYN — PHASE 18.0: INDIAN FASHION INTELLIGENCE, CULTURAL TAXONOMY & MULTI-REGIONAL 3D UNDERSTANDING

**Date:** 2026-11-30  
**Branch:** `release/stabilize-17.4`  
**Previous Phase:** `YORVYN_PHASE_17_9_REGRESSION_REMEDIATION_AND_RELEASE_CERTIFICATION.md`  
**Benchmark Artifact:** `docs/reports/YORVYN_INDIAN_FASHION_BENCHMARK_V1.json`

---

## 1. Executive Certification Verdict

**Final Certification Status:** `PHASE_18_0_PARTIAL`

YORVYN Phase 18.0 establishes full-stack backend intelligence, cultural taxonomy, textile/construction/occasion reasoning, OpenAI CLIP multimodal analysis + calibrated probe classification, parametric 3D draped/layered garment reconstruction, and regression-free API endpoints for Indian traditional, regional, modern, and fusion fashion alongside Western garments.

The verdict is recorded strictly as **`PHASE_18_0_PARTIAL`** rather than `PHASE_18_0_ACCEPTED` because full supervised regional photographic coverage cannot be claimed from locally cached offline datasets alone:
1. Locally available cached imagery (`ashraq/fashion-product-images-small`) provides real supervised photographic samples across **6 Indian classes** (`kurtas`, `kurtis`, `sarees`, `salwar_and_patiala`, `kurta_sets`, `dupattas_and_stoles`, plus 3 `nehru_jackets` below the minimum training threshold) balanced with **7 Western classes**, yielding **13 supervised classes** (`823` train / `175` val / `183` test).
2. Six regional and draped groups currently have **0 or insufficient labeled real photographic training images locally** (`northeast_indian`, `himalayan_and_north`, `mens_ethnic_and_draped` unstitched wraps, `lehenga_and_bridal`, `western_and_central_regional_weaves`, and `indian_modern_and_fusion`), and therefore operate via hierarchical taxonomy, zero-shot OpenAI CLIP + metadata fusion, 12-dimension construction analysis, and parametric 3D reconstruction (`TAXONOMY_TEXT_MULTIMODAL_AND_3D_ONLY_NO_REAL_TRAIN_CORPUS`).
3. Furthermore, `ashraq/fashion-product-images-small` carries `commercial_training_permitted: false`, confining its `CLIPProbeMLP` checkpoint (`models/checkpoints/indian_western_clip_probe_v1.pt`) to internal/academic evaluation until permissively licensed / consented photographic data replaces or augments it.

---

## 2. Audit of Pre-Existing System & Phase 18.0 Integration Surface

Prior to Phase 18.0:
- `data/taxonomy/universal_garment_taxonomy.json` contained only 6 coarse subcategories under `traditional`.
- `data/datasets/YORVYN_PHASE_14_0_DATASET_MANIFEST.json` contained 5,714 items with only 12 `traditional` samples.
- No distinction existed between unstitched draped garments (`saree`, `dhoti`, `veshti`, `mekhela_chador`) and Western trouser/skirt bifurcations, nor between visual fiber appearance and laboratory composition.
- `backend/tests/` held `736` passing Phase 14–17.9 tests (`0` failed, `4` skipped), which had to remain regression-free across all Western garments.

---

## 3. Hierarchical Indian & Global Fashion Taxonomy

Implemented in:
- [indian_fashion_taxonomy.json](file:///Users/anujsandhu/Projects/yorvyn/data/taxonomy/indian_fashion_taxonomy.json) (version `18.0.0-indian-fashion`)
- [indian_fashion_taxonomy.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/garments/intelligence/indian_fashion_taxonomy.py) (`IndianFashionTaxonomyRegistry`, `indian_fashion_taxonomy`)
- [recommendation_taxonomy.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/intelligence/recommendation_taxonomy.py) (`normalize_category_and_subcategory`)

Coverage summary verified directly from `indian_fashion_taxonomy.json`:
- **10 Macro Families (`macro_families`):**
  1. `sarees_and_draped`
  2. `salwar_and_punjabi`
  3. `lehenga_and_bridal`
  4. `kurta_and_ethnic_upperwear`
  5. `mens_ethnic_and_draped`
  6. `northeast_indian` (Assam, Manipur, Tripura, Meghalaya, Mizoram, Garo, Nagaland, Arunachal, Sikkim/Darjeeling traditions)
  7. `himalayan_and_north`
  8. `western_and_central`
  9. `eastern_and_southern`
  10. `indian_modern_and_fusion`
- **140 Subcategories:** Covering regional sarees, drapes, stitched sets, Northeast wraps (`assamese_mekhela_chador`, `phanek`, `innaphi`, `rignai`, `jainsem`, `puan`, `dakmanda`, `bakhu`, `rigwnai`), Himalayan attire (`kashmiri_pheran`, `kinnauri_shawl`, `kullu_pattu`, `goncha`), Southern/Eastern attire (`veshti`, `mundu`, `lungi`, `pancha`, `tant_saree`, `sambalpuri_saree`, `kasavu_saree`), and Indo-Western fusion (`fusion_saree_gown`, `dhoti_pants`, `cape_kurta`, etc.).
- **Controlled Attribute Registries:** `3` fabric families, `10` weaving techniques, `14` surface decorations, `12` print patterns, and `10` decoupled occasion/cultural contexts.
- **Cultural Pluralism & Non-Essentialism:** Multi-region non-exclusive associations (`RegionalAssociationCandidate`), keeping Western categories (`tops`, `bottoms`, `outerwear`, `dresses_and_skirts`, `footwear`, `accessories`) intact.

---

## 4. Visual Textile, Construction & Decoupled Occasion Intelligence

Implemented in [indian_fashion_intelligence.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/intelligence/indian_fashion_intelligence.py) (`IndianFashionIntelligenceEngine`):

1. **Strict Visual-Only Fiber & Textile Separation (`TextileIntelligenceAnalysis`, `analyze_textile`):**
   - Explicitly separates visual fabric family cues, weave technique (`banarasi_brocade`, `kanjivaram_korvai`, `ikkat`, `chanderi_sheer`, etc.), surface decoration (`zari`, `zardozi`, `chikankari`, `phulkari`, `mirror_work`, etc.), and print pattern (`bandhani`, `lehariya`, `ajrakh`, `kalamkari`, `bagru`, etc.).
   - Always enforces `is_laboratory_fiber_claim = False` and reports unverified fiber confidence honestly so synthetic silk-finish fabrics are never falsely certified as lab-tested pure mulberry silk.
2. **12-Dimension Garment Construction Analysis (`IndianConstructionAnalysis`, `analyze_construction`):**
   - Distinguishes `unstitched`, `draped`, `stitched`, and `layered` silhouettes, pleating, drape path, hem silhouette, and collar/neckline structure.
   - Explicitly prevents `dhoti`, `veshti`, `mundu`, and `lungi` from ever being collapsed into Western `trousers`.
3. **Decoupled Occasion & Cultural Context (`CulturalContextAnalysis`, `analyze_cultural_context`):**
   - Multi-label occasion inference decouples base garment class from fixed ceremonial assumptions (e.g., plain `saree` != automatically bridal; plain `kurta` or `kurta_pajama` != automatically religious or wedding-only).

---

## 5. Dataset Curation, Deduplication, Leakage Control & Licensing Governance

Implemented in [indian_fashion_dataset.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/pipeline/training/indian_fashion_dataset.py) (`IndianFashionDatasetCurator`, `run_indian_fashion_benchmark_v1`), writing:
- Manifest (gitignored under `data/datasets/`): `data/datasets/manifests/indian_fashion_dataset_v1.json`
- Tracked Benchmark Report: [YORVYN_INDIAN_FASHION_BENCHMARK_V1.json](file:///Users/anujsandhu/Projects/yorvyn/docs/reports/YORVYN_INDIAN_FASHION_BENCHMARK_V1.json)

Verified curation telemetry (`curation_stats`):
- **Source Scanned:** Cached Myntra/Indian e-commerce Parquet (`ashraq/fashion-product-images-small`), `2,160` candidate rows scanned.
- **Data Cleaning:**
  - `exact_duplicates_removed`: **`11`** (SHA-256 content hash)
  - `near_duplicates_removed`: **`965`** (perceptual `dHash <= 4` within class)
  - `conflicting_labels_flagged`: **`117`** (e.g., non-apparel items tagged under `Ethnic` usage)
  - `quality_rejected`: **`0`**
- **Curated Leak-Free Splits:** **`1,184` total samples** (`train=825`, `val=175`, `test=184`), **`split_sha256_leakage_count = 0`**, across 14 mapped raw classes (`13` meeting minimum training threshold + `3` `nehru_jackets` withheld from supervised split).
- **Licensing Provenance:** `ashraq/fashion-product-images-small` flagged `commercial_training_permitted: false` (restricted to internal/academic evaluation & prototype probing), whereas `Yorvyn-Phase-13.9-Wikimedia` carries `commercial_training_permitted: true`.

---

## 6. Multimodal Model Evaluation (`YORVYN_INDIAN_FASHION_BENCHMARK_V1`)

OpenAI CLIP ViT-B/32 (`openai/clip-vit-base-patch32`, `512-d` normalized embeddings) loaded offline (`local_files_only=True`) and evaluated with a calibrated 2-layer `CLIPProbeMLP` trained for `18` epochs on `823` train / `175` val / `183` test samples across `13` eligible classes:

| Metric | Value |
| :--- | :--- |
| Zero-Shot CLIP Top-1 Test Accuracy (`13` classes) | **`0.4918`** (`49.18%`) |
| Trained `CLIPProbeMLP` Top-1 Test Accuracy | **`0.8689`** (`86.89%`) |
| Macro F1 (`13` classes) | **`0.8405`** |
| Expected Calibration Error (ECE) | **`0.1438`** |
| Indian Garment Subset Test Accuracy | **`0.6897`** (`68.97%`) |
| Western Garment Subset Test Accuracy | **`0.9520`** (`95.20%`) |

Per-class test F1 highlights from `YORVYN_INDIAN_FASHION_BENCHMARK_V1.json`:
- Strong Indian classes: `sarees` (`F1=0.9091`, support `11`), `salwar_and_patiala` (`F1=0.9231`, support `6`), `dupattas_and_stoles` (`F1=0.6667`, support `5`).
- High visual confusion pair (known silhouette overlap): `kurtas` (`F1=0.5263`, support `18`), `kurtis` (`F1=0.5926`, support `15`), `kurta_sets` (`F1=0.5714`, support `3`).
- Western holdout classes preserved cleanly: `accessories` (`1.0000`), `footwear` (`1.0000`), `shirts` (`1.0000`), `tshirts` (`1.0000`), `jeans` (`0.9143`), `trousers` (`0.9143`), `dresses` (`0.9091`).

---

## 7. Parametric 3D Indian Garment Reconstruction, Fitting & GLB Export

Implemented in:
- [indian_draped_engine.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/garments/reconstruction/indian_draped_engine.py) (`IndianDrapedGarmentBuilder`: `build_saree_ensemble`, `build_dhoti_or_veshti`, `build_lehenga_ensemble`, `build_ethnic_vest_or_coat`)
- [traditional_engine.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/garments/reconstruction/traditional_engine.py)
- [engine_registry.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/garments/reconstruction/engine_registry.py)
- [universal_garment_fitting_engine.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/services/garments/fitting/universal_garment_fitting_engine.py)

All **9** multi-regional Indian archetypes were verified end-to-end through `TraditionalWearReconstructionEngine.reconstruct()`, `universal_garment_fitting_engine.fit_garment()`, collision/animation checks, and `glb_exporter.export()`:
- `kanjivaram_saree` (`draped_saree`, 5 panels, `diagonal_pallu_drape`) — manifold, `penetration_count=0`, `normal_inversion_count=0`, 20-bone compliant, valid GLB.
- `assamese_mekhela_chador` (`mekhela_chador`, 5 panels, `chador_diagonal_drape`) — manifold, `penetration_count=0`, `normal_inversion_count=0`, 20-bone compliant, valid GLB.
- `dhoti` (`draped_dhoti`, 3 panels, `left_dhoti_drape`) — manifold, `penetration_count=0`, `normal_inversion_count=0`, 20-bone compliant, valid GLB.
- `veshti` (`draped_veshti`, 1 panel, `unstitched_veshti_wrap`) — manifold, `penetration_count=0`, `normal_inversion_count=0`, 20-bone compliant, valid GLB.
- `bridal_lehenga` & `anarkali_suit` (`lehenga_flared`, 5 panels, `lehenga_kalidar_flared_skirt`) — manifold, `penetration_count=0`, `normal_inversion_count=0`, 20-bone compliant, valid GLB.
- `kashmiri_pheran` (`pheran_robe`, 3 panels, `pheran_wool_body`) — manifold, `penetration_count=0`, `normal_inversion_count=0`, 20-bone compliant, valid GLB.
- `nehru_jacket` (jacket/vest torso with mandarin band collar, `nehru_vest_body`) — manifold, `penetration_count=0`, `normal_inversion_count=0`, 20-bone compliant, valid GLB.
- `kurta` (`kurta_upper_torso`) — manifold, `penetration_count=0`, `normal_inversion_count=0`, 20-bone compliant, valid GLB.

---

## 8. Authenticated API Endpoints & Multimodal Similarity Retrieval

Added to [intelligence_routes.py](file:///Users/anujsandhu/Projects/yorvyn/backend/app/api/intelligence_routes.py):
- `GET /api/intelligence/indian-fashion/taxonomy` (`get_indian_fashion_taxonomy_summary`): returns taxonomy summary & `cultural_pluralism_policy`, gated by `get_current_user`.
- `POST /api/intelligence/indian-fashion/analyze` (`analyze_indian_fashion_garment`): accepts multipart image upload (`read_and_validate_image_upload`) and/or `description`, `category_hint`, `subcategory_hint`, returning full structured textile, construction, occasion, and regional intelligence (`get_current_user` enforced).
- Gallery retrieval: `IndianFashionIntelligenceEngine.retrieve_similar_garments()` ranks indexed items using normalized OpenAI CLIP visual cosine similarity.

---

## 9. Complete Verification & Regression Certification Results

| Verification Check | Result |
| :--- | :--- |
| Phase 18.0 Test Suite ([test_phase18_0_indian_fashion_intelligence.py](file:///Users/anujsandhu/Projects/yorvyn/backend/tests/test_phase18_0_indian_fashion_intelligence.py)) | **`16 passed, 0 failed`** in `12.05s` |
| Full Backend Pytest Suite (`ENVIRONMENT=test ./backend/venv/bin/pytest backend/tests/ -q --tb=short`) | **`752 passed, 0 failed, 4 skipped`** in `209.22s` (0 regressions vs Phase 17.9 `736` passing) |
| `pyrefly check backend/app` | **`0` errors** |
| `pyrefly check backend/tests` | **`0` errors** (`71` warnings) |
| `./backend/venv/bin/python -m compileall -q backend/app backend/tests` | Exit **`0`** |
| Frontend (`npx tsc --noEmit`, `vitest run`, `vite build`) | **`33` files / `393` tests passed**, TypeScript & production build passed (`✓ built in 5.54s`) |
| Tracked Report Hygiene (`git status --short docs/reports/`) | Pre-existing tracked reports untouched (`?? docs/reports/YORVYN_INDIAN_FASHION_BENCHMARK_V1.json` only) |

---

## 10. Honest Limitations & Next Data Acquisition Roadmap

1. **Zero/Low-Sample Regional Classes (`6` groups):** Acquire permissively licensed / partner-consented multi-view photographs (`>= 50` verified images per class) for Northeast Indian ensembles (`mekhela_chador`, `phanek`, `innaphi`, `rignai`, `jainsem`, `puan`, `dakmanda`, `bakhu`), Himalayan attire (`pheran`, `goncha`, `kinnauri`, `kullu_pattu`), men's unstitched drapes (`dhoti`, `veshti`, `mundu`, `lungi`), `lehenga_choli`, handloom regional weaves, and Indo-Western fusion garments.
2. **Commercial Model Weight Provenance:** Replace the non-commercial `ashraq/fashion-product-images-small` probe subset before shipping commercial production classifier weights, retraining `CLIPProbeMLP` / full backbone fine-tuning solely on commercial-cleared sources (`Yorvyn` consented uploads + verified permissive CC datasets).
3. **Kurta vs Kurti vs Kurta-Set Fine-Grained Separation:** Address visual ambiguity (`F1` `0.53–0.59`) via lower-hem / bottom-pair human-parsing crop features alongside upper-torso CLIP features.
