"""
YORVYN Phase 18.1 — Legally Compliant Indian Fashion Dataset Acquisition & Consent Engine.

Provides:
1. Audited Source & License Registry (`SOURCE_LICENSE_REGISTRY`) distinguishing open permissive
   datasets (Wikimedia Commons CC0 / CC BY / CC BY-SA, Museum Open Access) from research-only
   non-commercial datasets (`ashraq/fashion-product-images-small`, `Fashionpedia`).
2. `WikimediaCommonsAcquirer` using the documented Wikimedia Commons MediaWiki API with polite
   rate limiting, strict license filtering (rejects NC/ND/All-Rights-Reserved/unknown from
   commercial pools), attribution metadata capture, and SHA-256 verification.
3. Consent & Governance Store (`ConsentRegistry`) for future user-contributed photography:
   explicit upload consent, separate model-training opt-in, purpose restrictions, revocation,
   and deletion workflows. Private wardrobe images are never automatically enrolled.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[4]
ACQUIRED_DATA_ROOT = REPO_ROOT / "data" / "datasets" / "indian_fashion_v2"
CONSENT_REGISTRY_PATH = ACQUIRED_DATA_ROOT / "consent_registry.json"

WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
WIKIMEDIA_USER_AGENT = "YorvynFashionIntelligence/18.1 (https://yorvyn.local; research@yorvyn.local)"

PERMISSIVE_LICENSE_PATTERNS = (
    "cc0",
    "public domain",
    "cc by 4.0",
    "cc by 3.0",
    "cc by 2.5",
    "cc by 2.0",
    "cc-by-4.0",
    "cc-by-3.0",
    "cc-by-2.0",
    "cc by-sa 4.0",
    "cc by-sa 3.0",
    "cc by-sa 2.5",
    "cc by-sa 2.0",
    "cc-by-sa-4.0",
    "cc-by-sa-3.0",
    "gfdl",
)


class DatasetSourceSpec(BaseModel):
    source_id: str
    display_name: str
    source_type: str  # public_commons, academic_dataset, museum_archive, partner_catalog, user_consent
    license_summary: str
    commercial_training_permitted: bool
    requires_attribution: bool
    share_alike: bool
    access_method: str
    usage_restrictions: str


SOURCE_LICENSE_REGISTRY: Dict[str, DatasetSourceSpec] = {
    "wikimedia_commons": DatasetSourceSpec(
        source_id="wikimedia_commons",
        display_name="Wikimedia Commons Official MediaWiki API",
        source_type="public_commons",
        license_summary="CC0 / Public Domain / CC BY / CC BY-SA (per-file verified extmetadata)",
        commercial_training_permitted=True,
        requires_attribution=True,
        share_alike=True,
        access_method="Official MediaWiki API (action=query, prop=imageinfo)",
        usage_restrictions="Exclude NC/ND/Fair-Use files; store attribution, artist, and license URL per file.",
    ),
    "yorvyn_phase13_wikimedia": DatasetSourceSpec(
        source_id="yorvyn_phase13_wikimedia",
        display_name="Yorvyn Phase 13.6/13.9 Local Wikimedia Subset",
        source_type="public_commons",
        license_summary="CC0 / CC BY / CC BY-SA reference garment photos",
        commercial_training_permitted=True,
        requires_attribution=True,
        share_alike=True,
        access_method="Local validated files under data/datasets/phase_13_*",
        usage_restrictions="Maintain attribution provenance manifest.",
    ),
    "ashraq/fashion-product-images-small": DatasetSourceSpec(
        source_id="ashraq/fashion-product-images-small",
        display_name="Myntra / Ashraq Fashion Product Images Small (HF Cache)",
        source_type="academic_dataset",
        license_summary="Research & Internal Evaluation Benchmark (commercial rights unverified)",
        commercial_training_permitted=False,
        requires_attribution=True,
        share_alike=False,
        access_method="Local HuggingFace Hub cached parquet",
        usage_restrictions="STRICTLY NON-COMMERCIAL. Never include in commercial production weights or redistributions.",
    ),
    "detection-datasets/fashionpedia": DatasetSourceSpec(
        source_id="detection-datasets/fashionpedia",
        display_name="Fashionpedia Component Segmentation Dataset (HF Cache)",
        source_type="academic_dataset",
        license_summary="CC BY-NC-SA 4.0",
        commercial_training_permitted=False,
        requires_attribution=True,
        share_alike=True,
        access_method="Local HuggingFace Hub cached parquet",
        usage_restrictions="STRICTLY NON-COMMERCIAL (NC clause). Component taxonomy & academic evaluation only.",
    ),
    "yorvyn_user_contributed": DatasetSourceSpec(
        source_id="yorvyn_user_contributed",
        display_name="Yorvyn Explicit Consent Contributors",
        source_type="user_consent",
        license_summary="Contributor-granted research/model-training consent with revocation right",
        commercial_training_permitted=False,  # Opt-in verified per contributor record
        requires_attribution=False,
        share_alike=False,
        access_method="ConsentRegistry explicit opt-in API",
        usage_restrictions="Requires explicit upload_consent AND separate training_consent; private wardrobe uploads excluded.",
    ),
}


class UserContributionConsentRecord(BaseModel):
    contribution_id: str
    contributor_id: str
    asset_sha256: str
    image_path: str
    upload_consent_granted: bool = False
    model_training_consent_granted: bool = False
    commercial_use_consent_granted: bool = False
    consent_scope: str = "evaluation_only"
    revoked: bool = False
    revoked_at: Optional[str] = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ConsentRegistry:
    """Manages user-contributed dataset consent, training eligibility, and revocation/deletion."""

    def __init__(self, registry_path: Optional[Path] = None) -> None:
        self.registry_path = registry_path or CONSENT_REGISTRY_PATH
        self._records: Dict[str, UserContributionConsentRecord] = {}
        self._load()

    def _load(self) -> None:
        if self.registry_path.is_file():
            try:
                raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
                for rec in raw.get("contributions", []):
                    obj = UserContributionConsentRecord(**rec)
                    self._records[obj.contribution_id] = obj
            except Exception as exc:
                logger.warning(f"Could not read consent registry {self.registry_path}: {exc}")

    def _save(self) -> None:
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "18.1.0",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "contributions": [r.model_dump() for r in self._records.values()],
        }
        self.registry_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def register_contribution(self, record: UserContributionConsentRecord) -> UserContributionConsentRecord:
        self._records[record.contribution_id] = record
        self._save()
        return record

    def is_training_permitted(self, contribution_id: str) -> bool:
        rec = self._records.get(contribution_id)
        if not rec or rec.revoked:
            return False
        return bool(rec.upload_consent_granted and rec.model_training_consent_granted)

    def revoke_and_delete(self, contribution_id: str) -> Dict[str, Any]:
        rec = self._records.get(contribution_id)
        if not rec:
            return {"found": False, "deleted_file": False, "revoked": False}
        rec.revoked = True
        rec.model_training_consent_granted = False
        rec.commercial_use_consent_granted = False
        rec.revoked_at = datetime.now(timezone.utc).isoformat()
        deleted = False
        if rec.image_path:
            p = Path(rec.image_path)
            if p.is_file():
                try:
                    p.unlink()
                    deleted = True
                except Exception as exc:
                    logger.warning(f"Failed deleting revoked image {p}: {exc}")
        self._save()
        return {"found": True, "revoked": True, "deleted_file": deleted}


def evaluate_wikimedia_license(license_short_name: str, license_url: str = "") -> Dict[str, Any]:
    """Determines whether a Wikimedia Commons file license allows derivative model training."""
    raw = (license_short_name or "").strip()
    low = raw.lower()
    if not raw or "all rights reserved" in low or "fair use" in low or "non-free" in low:
        return {"permitted": False, "commercial_training_permitted": False, "normalized": raw or "unknown"}
    if re.search(r"\bnc\b|-nc\b|\bnd\b|-nd\b", low):
        return {"permitted": False, "commercial_training_permitted": False, "normalized": raw}
    if any(pat in low for pat in PERMISSIVE_LICENSE_PATTERNS):
        return {
            "permitted": True,
            "commercial_training_permitted": True,
            "normalized": raw,
            "requires_attribution": ("cc0" not in low and "public domain" not in low),
            "share_alike": ("sa" in low),
            "license_url": license_url,
        }
    return {"permitted": False, "commercial_training_permitted": False, "normalized": raw}


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "").strip()


# Regional & textile Wikimedia Commons search/category plans (Phase 18.1 Section 4A-4F)
WIKIMEDIA_ACQUISITION_PLANS: List[Dict[str, Any]] = [
    # 4A. Northeast Indian clothing
    {
        "probe_class": "mekhela_chador",
        "garment_category": "traditional",
        "garment_subcategory": "assamese_mekhela_chador",
        "indian_family": "northeast_indian",
        "regional_association": "Northeast India (Assam)",
        "queries": ["Mekhela chador", "Assamese Muga silk sador"],
        "categories": ["Category:Mekhela_chador"],
        "exclude_terms": ["logo", "map", "flag", "stamp", "coin", "building", "temple"],
        "target_count": 20,
    },
    {
        "probe_class": "northeast_tribal_attire",
        "garment_category": "traditional",
        "garment_subcategory": "naga_shawl_and_wrap",
        "indian_family": "northeast_indian",
        "regional_association": "Northeast India (Manipur, Nagaland, Meghalaya, Mizoram, Tripura, Sikkim)",
        "queries": ["Phanek Manipur", "Naga traditional dress", "Jainsem Khasi", "Puanchei Mizoram", "Bhutia Bakhu"],
        "categories": ["Category:Traditional_clothing_of_Northeast_India", "Category:Phanek"],
        "exclude_terms": ["map", "flag", "stamp", "coin", "text", "monument"],
        "target_count": 22,
    },
    # 4B. Himalayan & North Indian clothing
    {
        "probe_class": "pheran_and_himalayan",
        "garment_category": "traditional",
        "garment_subcategory": "kashmiri_pheran",
        "indian_family": "himalayan_and_north",
        "regional_association": "Himalayan Region (Kashmir, Ladakh, Himachal)",
        "queries": ["Kashmiri Pheran", "Ladakhi Goncha dress", "Himachali traditional dress Kullu shawl"],
        "categories": ["Category:Pheran"],
        "exclude_terms": ["map", "flag", "building", "mountain"],
        "target_count": 22,
    },
    # 4C. Men's traditional and draped garments
    {
        "probe_class": "dhoti_and_veshti",
        "garment_category": "traditional",
        "garment_subcategory": "dhoti",
        "indian_family": "mens_ethnic_and_draped",
        "regional_association": "Pan-Indian / South & East India",
        "queries": ["Dhoti traditional India", "Veshti Tamil", "Kerala Mundu kasavu", "Lungi traditional garment"],
        "categories": ["Category:Dhotis", "Category:Mundu", "Category:Lungi"],
        "exclude_terms": ["statue", "painting", "sculpture", "relief", "coin", "map"],
        "target_count": 30,
    },
    {
        "probe_class": "sherwani_and_nehru_jacket",
        "garment_category": "traditional",
        "garment_subcategory": "sherwani",
        "indian_family": "mens_ethnic_and_draped",
        "regional_association": "North & Pan-Indian Formal Ethnic",
        "queries": ["Sherwani India men", "Nehru jacket coat", "Bandhgala suit India"],
        "categories": ["Category:Sherwani", "Category:Nehru_jackets"],
        "exclude_terms": ["flag", "building", "logo"],
        "target_count": 22,
    },
    # 4D. Bridal, Lehenga & Anarkali
    {
        "probe_class": "lehenga_and_bridal",
        "garment_category": "traditional",
        "garment_subcategory": "lehenga_choli",
        "indian_family": "lehenga_and_bridal",
        "regional_association": "North & West India (Gujarat, Rajasthan, Pan-Indian)",
        "queries": ["Lehenga choli", "Chaniya choli", "Ghagra choli India", "Anarkali suit India"],
        "categories": ["Category:Lehenga", "Category:Ghagra_choli", "Category:Anarkali_salwar_suit"],
        "exclude_terms": ["logo", "map", "poster"],
        "target_count": 28,
    },
    # 4E. Regional Sarees & Handloom weaves
    {
        "probe_class": "regional_sarees_and_weaves",
        "garment_category": "traditional",
        "garment_subcategory": "kanjivaram_saree",
        "indian_family": "sarees_and_draped",
        "regional_association": "South, East, West & Central India",
        "queries": ["Kanjeevaram silk saree", "Banarasi silk saree", "Paithani saree", "Patola saree Gujarat", "Tant Jamdani saree", "Kasavu saree Kerala", "Sambalpuri ikat saree"],
        "categories": ["Category:Saris", "Category:Banarasi_sari", "Category:Kanchipuram_silk_sari"],
        "exclude_terms": ["map", "coin", "logo", "book"],
        "target_count": 35,
    },
    # 4F. Salwar Kameez & Dupatta / Fusion
    {
        "probe_class": "salwar_and_punjabi",
        "garment_category": "traditional",
        "garment_subcategory": "punjabi_salwar_suit",
        "indian_family": "salwar_and_punjabi",
        "regional_association": "North India (Punjab & Pan-Indian)",
        "queries": ["Salwar kameez India", "Patiala salwar suit", "Phulkari dupatta Punjab"],
        "categories": ["Category:Shalwar_kameez"],
        "exclude_terms": ["map", "flag", "diagram"],
        "target_count": 20,
    },
    {
        "probe_class": "regional_textile_swatches",
        "garment_category": "traditional",
        "garment_subcategory": "bandhani_garment",
        "indian_family": "western_and_central",
        "regional_association": "West, Central & East India Craft Textiles",
        "queries": ["Bandhani tie dye textile", "Ajrakh block print fabric", "Chikankari embroidery Lucknow", "Kalamkari textile India", "Kantha embroidery textile"],
        "categories": ["Category:Bandhani", "Category:Chikankari", "Category:Ajrakh", "Category:Kalamkari"],
        "exclude_terms": ["map", "logo", "diagram"],
        "target_count": 24,
    },
]


class WikimediaCommonsAcquirer:
    """Official Wikimedia Commons API acquirer with strict license, MIME & image validation."""

    def __init__(self, output_dir: Optional[Path] = None, sleep_s: float = 0.12) -> None:
        self.output_dir = output_dir or (ACQUIRED_DATA_ROOT / "wikimedia")
        self.sleep_s = sleep_s
        self.manifest_path = ACQUIRED_DATA_ROOT / "wikimedia_acquired_v2.json"

    def _api_get(self, params: Dict[str, Any]) -> Dict[str, Any]:
        qs = urllib.parse.urlencode({**params, "format": "json"})
        url = f"{WIKIMEDIA_API_URL}?{qs}"
        req = urllib.request.Request(url, headers={"User-Agent": WIKIMEDIA_USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def search_candidates(self, query: str, *, limit: int = 20, category: Optional[str] = None) -> List[Dict[str, Any]]:
        if category:
            params: Dict[str, Any] = {
                "action": "query",
                "generator": "categorymembers",
                "gcmtitle": category,
                "gcmnamespace": 6,
                "gcmtype": "file",
                "gcmlimit": min(limit, 50),
                "prop": "imageinfo",
                "iiprop": "url|size|mime|sha1|extmetadata",
                "iiurlwidth": 512,
            }
        else:
            params = {
                "action": "query",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrsearch": f"{query} filetype:bitmap",
                "gsrlimit": min(limit, 50),
                "prop": "imageinfo",
                "iiprop": "url|size|mime|sha1|extmetadata",
                "iiurlwidth": 512,
            }
        data = self._api_get(params)
        pages = (data.get("query") or {}).get("pages") or {}
        results: List[Dict[str, Any]] = []
        for page in pages.values():
            ii = (page.get("imageinfo") or [{}])[0]
            if not ii:
                continue
            mime = str(ii.get("mime") or "").lower()
            if mime not in {"image/jpeg", "image/png", "image/webp"}:
                continue
            ext = ii.get("extmetadata") or {}
            lic_short = _strip_html((ext.get("LicenseShortName") or {}).get("value", ""))
            lic_url = _strip_html((ext.get("LicenseUrl") or {}).get("value", ""))
            lic_eval = evaluate_wikimedia_license(lic_short, lic_url)
            if not lic_eval.get("permitted"):
                continue
            artist = _strip_html((ext.get("Artist") or {}).get("value", "")) or "Wikimedia Commons Contributor"
            desc = _strip_html((ext.get("ImageDescription") or {}).get("value", ""))
            title = str(page.get("title") or "")
            thumb_url = str(ii.get("thumburl") or ii.get("url") or "")
            orig_url = str(ii.get("url") or "")
            if not thumb_url:
                continue
            results.append(
                {
                    "title": title,
                    "description": desc[:400],
                    "thumb_url": thumb_url,
                    "orig_url": orig_url,
                    "description_url": str(ii.get("descriptionurl") or ""),
                    "orig_width": int(ii.get("width") or 0),
                    "orig_height": int(ii.get("height") or 0),
                    "license_short": lic_eval["normalized"],
                    "license_url": lic_url,
                    "commercial_training_permitted": bool(lic_eval["commercial_training_permitted"]),
                    "requires_attribution": bool(lic_eval.get("requires_attribution", True)),
                    "artist": artist[:120],
                    "commons_sha1": str(ii.get("sha1") or ""),
                }
            )
        return results

    def acquire_pool(
        self,
        *,
        plans: Optional[List[Dict[str, Any]]] = None,
        max_total: int = 240,
        overwrite_manifest: bool = True,
    ) -> Dict[str, Any]:
        """Acquires permissive Wikimedia Commons images for underrepresented Indian fashion classes."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        active_plans = plans or WIKIMEDIA_ACQUISITION_PLANS

        existing_records: List[Dict[str, Any]] = []
        seen_titles: set[str] = set()
        seen_shas: set[str] = set()

        if self.manifest_path.is_file() and not overwrite_manifest:
            try:
                old = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                existing_records = list(old.get("records", []))
                seen_titles = {r.get("title", "") for r in existing_records}
                seen_shas = {r.get("sha256", "") for r in existing_records}
            except Exception:
                pass

        acquired: List[Dict[str, Any]] = list(existing_records)
        per_class_counts: Dict[str, int] = {}
        for r in acquired:
            pc = r.get("probe_class", "")
            per_class_counts[pc] = per_class_counts.get(pc, 0) + 1

        failures = 0
        for plan in active_plans:
            if len(acquired) >= max_total:
                break
            pcls = str(plan["probe_class"])
            cls_dir = self.output_dir / pcls
            cls_dir.mkdir(parents=True, exist_ok=True)
            target_n = int(plan.get("target_count", 20))
            exclude_terms = [t.lower() for t in plan.get("exclude_terms", [])]

            candidate_pool: List[Dict[str, Any]] = []
            for cat in plan.get("categories", []):
                try:
                    candidate_pool.extend(self.search_candidates("", limit=18, category=cat))
                    time.sleep(self.sleep_s)
                except Exception as exc:
                    logger.warning(f"Wikimedia category fetch failed ({cat}): {exc}")
            for q in plan.get("queries", []):
                try:
                    candidate_pool.extend(self.search_candidates(q, limit=18))
                    time.sleep(self.sleep_s)
                except Exception as exc:
                    logger.warning(f"Wikimedia query failed ({q}): {exc}")

            for cand in candidate_pool:
                if per_class_counts.get(pcls, 0) >= target_n or len(acquired) >= max_total:
                    break
                title = cand["title"]
                if title in seen_titles:
                    continue
                low_meta = f"{title} {cand['description']}".lower()
                if any(term in low_meta for term in exclude_terms):
                    continue
                if cand["orig_width"] < 200 or cand["orig_height"] < 200:
                    continue

                seen_titles.add(title)
                try:
                    req = urllib.request.Request(cand["thumb_url"], headers={"User-Agent": WIKIMEDIA_USER_AGENT})
                    with urllib.request.urlopen(req, timeout=15) as r:
                        raw_bytes = r.read()
                    sha = hashlib.sha256(raw_bytes).hexdigest()
                    if sha in seen_shas:
                        continue
                    img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
                    w, h = img.size
                    if w < 120 or h < 120:
                        continue
                    safe_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", title.replace("File:", ""))[:64]
                    out_file = cls_dir / f"{sha[:10]}_{safe_slug}.jpg"
                    img.save(out_file, format="JPEG", quality=92)
                    seen_shas.add(sha)

                    rec = {
                        "sample_id": f"wm_{sha[:12]}",
                        "title": title,
                        "description": cand["description"],
                        "local_path": str(out_file.relative_to(REPO_ROOT)),
                        "probe_class": pcls,
                        "garment_category": plan["garment_category"],
                        "garment_subcategory": plan["garment_subcategory"],
                        "indian_family": plan["indian_family"],
                        "regional_association": plan.get("regional_association"),
                        "license": cand["license_short"],
                        "license_url": cand["license_url"],
                        "commercial_training_permitted": cand["commercial_training_permitted"],
                        "artist": cand["artist"],
                        "source": "wikimedia_commons",
                        "source_listing_id": f"wm_artist_{hashlib.md5(cand['artist'].encode('utf-8')).hexdigest()[:8]}",  # nosec B324
                        "source_page_url": cand["description_url"] or cand["orig_url"],
                        "width": w,
                        "height": h,
                        "sha256": sha,
                        "acquired_at": datetime.now(timezone.utc).isoformat(),
                    }
                    acquired.append(rec)
                    per_class_counts[pcls] = per_class_counts.get(pcls, 0) + 1
                    time.sleep(self.sleep_s)
                except Exception as exc:
                    failures += 1
                    logger.debug(f"Failed downloading {title}: {exc}")

        payload = {
            "schema_version": "18.1.0",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "wikimedia_commons",
            "total_acquired": len(acquired),
            "per_class_counts": per_class_counts,
            "download_failures": failures,
            "records": acquired,
        }
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return {k: v for k, v in payload.items() if k != "records"}
