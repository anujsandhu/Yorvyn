"""
YORVYN Phase 18.0 — Hierarchical Indian & Global Fashion Taxonomy Registry.

Provides clean typed lookup across all 10 Indian traditional/regional/fusion garment
families alongside canonical Western categories, fabrics, weaves, surface decorations,
prints, and cultural occasion labels.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple


INDIAN_TAXONOMY_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../../../../data/taxonomy/indian_fashion_taxonomy.json")
)


@lru_cache(maxsize=1)
def load_indian_fashion_taxonomy() -> Dict[str, Any]:
    with open(INDIAN_TAXONOMY_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


class IndianFashionTaxonomyRegistry:
    """In-memory index over data/taxonomy/indian_fashion_taxonomy.json."""

    def __init__(self) -> None:
        self.data: Dict[str, Any] = load_indian_fashion_taxonomy()
        self.macro_families: Dict[str, Dict[str, Any]] = self.data.get("macro_families", {})
        self.subcat_index: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        for fam_key, fam_val in self.macro_families.items():
            for sub_key, sub_meta in fam_val.get("subcategories", {}).items():
                self.subcat_index[sub_key] = (fam_key, sub_meta)

        self.fabric_families: Dict[str, List[str]] = self.data.get("fabric_families", {})
        self.all_fabrics: List[str] = [
            item for grp in self.fabric_families.values() for item in grp
        ]
        self.weaving_techniques: List[str] = list(self.data.get("weaving_techniques", []))
        self.surface_decorations: List[str] = list(self.data.get("surface_decorations", []))
        self.print_patterns: List[str] = list(self.data.get("print_patterns", []))
        self.occasions: List[str] = list(self.data.get("occasions_and_contexts", []))

    def lookup_subcategory(self, name: Optional[str]) -> Optional[Tuple[str, str, Dict[str, Any]]]:
        """Returns (macro_family, canonical_subcategory, metadata) if matched cleanly."""
        if not name:
            return None
        key = name.lower().strip().replace(" ", "_").replace("-", "_")
        aliases = {
            "sari": "saree",
            "salwar_kameez": "punjabi_salwar_suit",
            "lehenga_choli": "lehenga",
            "kurta_set": "kurta_pajama",
            "kurtas": "straight_kurta",
            "kurtis": "short_kurti",
            "dupattas": "angavastram",
            "kanchipuram_saree": "kanjivaram_saree",
            "sambalpuri": "sambalpuri_saree",
            "patola": "patola_saree",
            "banarasi": "banarasi_saree",
            "bandhgala_suit": "bandhgala",
            "kurti": "short_kurti",
        }
        key = aliases.get(key, key)
        if key in self.subcat_index:
            fam, meta = self.subcat_index[key]
            return fam, key, meta
        return None

    def get_3d_archetype(self, subcategory: str, category: str = "traditional") -> str:
        """Resolves parametric 3D reconstruction archetype for Indian garments."""
        hit = self.lookup_subcategory(subcategory)
        if hit:
            fam_key, _, meta = hit
            return str(
                meta.get("default_3d_archetype")
                or self.macro_families.get(fam_key, {}).get("default_3d_archetype", "kurta_tunic")
            )
        sub_l = (subcategory or "").lower()
        if "saree" in sub_l or "sari" in sub_l or "mekhela" in sub_l or "nauvari" in sub_l or "settu" in sub_l:
            return "draped_saree"
        if "dhoti" in sub_l or "pancha" in sub_l:
            return "draped_dhoti"
        if "veshti" in sub_l or "mundu" in sub_l or "lungi" in sub_l or "phanek" in sub_l or "rignai" in sub_l or "puan" in sub_l or "dakmanda" in sub_l:
            return "draped_veshti"
        if "lehenga" in sub_l or "ghagra" in sub_l or "chaniya" in sub_l or "pavadai" in sub_l:
            return "lehenga_flared"
        if "anarkali" in sub_l:
            return "anarkali_flared"
        if "patiala" in sub_l:
            return "salwar_suit"
        if "salwar" in sub_l or "sharara" in sub_l or "gharara" in sub_l:
            return "salwar_suit"
        if "pheran" in sub_l or "goncha" in sub_l or "bakhu" in sub_l:
            return "pheran_robe"
        if "nehru" in sub_l or "sadri" in sub_l or "modi" in sub_l or "waistcoat" in sub_l:
            return "nehru_jacket"
        if "sherwani" in sub_l or "achkan" in sub_l or "bandhgala" in sub_l or "jodhpuri" in sub_l:
            return "sherwani_coat"
        if "dupatta" in sub_l or "angavastram" in sub_l or "shawl" in sub_l or "innaphi" in sub_l or "gamusa" in sub_l or "pashmina" in sub_l:
            return "dupatta_drape"
        if "fusion" in sub_l or "indo_western" in sub_l or "cape" in sub_l:
            return "fusion_dress"
        return "kurta_tunic"

    def get_summary(self) -> Dict[str, Any]:
        total_subcats = sum(len(v.get("subcategories", {})) for v in self.macro_families.values())
        return {
            "taxonomy_version": self.data.get("taxonomy_version"),
            "macro_family_count": len(self.macro_families),
            "macro_families": list(self.macro_families.keys()),
            "total_indian_subcategories": total_subcats,
            "fabric_families_count": len(self.all_fabrics),
            "weaving_techniques_count": len(self.weaving_techniques),
            "surface_decorations_count": len(self.surface_decorations),
            "print_patterns_count": len(self.print_patterns),
            "occasions_count": len(self.occasions),
        }


indian_fashion_taxonomy = IndianFashionTaxonomyRegistry()
