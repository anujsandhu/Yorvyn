"""
YORVYN Phase 18.0 — Parametric 3D Reconstruction for Indian Draped, Unstitched, Flared & Layered Garments.

Builds dedicated anatomical multi-panel 3D meshes (20-bone Ara skinning, non-overlapping UVs,
manifold topology, and semantic GarmentComponentGraph nodes) for:
- Sarees (nivi box-pleats + fitted choli blouse + diagonal shoulder pallu drape) & Mekhela Chador
- Dhoti, Veshti, Mundu, Lungi, Pancha (distinct from Western trousers!)
- Lehenga Choli / Ghagra Choli (cropped choli + heavily flared kalidar skirt + dupatta drape)
- Salwar / Patiala Suit & Anarkali Suit (kameez/yoke + voluminous pleated patiala legs + dupatta)
- Pheran / Goncha cold-weather wool robes, Nehru Jacket / Sadri vests, and Sherwani / Bandhgala coats
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from backend.app.models.garment_intelligence_models import GarmentIntelligenceV2Result
from backend.app.services.garments.garment_mesh_builder import (
    CANONICAL_ARM_DIR_LEFT,
    CANONICAL_ARM_DIR_RIGHT,
    CANONICAL_SHOULDER_ORIGIN_LEFT,
    CANONICAL_SHOULDER_ORIGIN_RIGHT,
    GarmentMesh,
)
from .base_reconstruction_engine import (
    GarmentComponentGraph,
    GarmentComponentNode,
    PanelGeometry,
    ReconstructionOutput,
    compute_component_bounds,
)
from .geometry_utils import (
    add_quad_strip,
    assign_vertex_labels,
    calculate_smooth_normals,
    compute_bottoms_skinning,
    compute_torso_skinning,
    identify_observed_surface,
)
from .mesh_validator import GarmentMeshValidator
from .proportions import GarmentProportionsEstimator


def _compute_skirt_wrap_skinning(positions: np.ndarray, *, waist_y: float = 1.02) -> Tuple[np.ndarray, np.ndarray]:
    """
    Smooth zero-inversion skinning for continuous cylindrical/flared wraps (saree skirt, veshti, lehenga, anarkali).
    Follows pelvis/hips at waist and smoothly averages upper legs below crotch so walking/sitting poses
    tilt the drape naturally without scissor-folding vertices across x=0.
    Bones: 0=Hips, 1=Spine, 14=LeftUpLeg, 17=RightUpLeg.
    """
    n = len(positions)
    ji = np.zeros((n, 4), dtype=np.uint16)
    jw = np.zeros((n, 4), dtype=np.float32)
    for i in range(n):
        py = float(positions[i, 1])
        if py >= waist_y - 0.04:
            ji[i] = [0, 1, 14, 17]
            jw[i] = [0.75, 0.25, 0.0, 0.0]
        else:
            t_leg = float(np.clip((waist_y - 0.04 - py) / 0.72, 0.0, 1.0))
            w_leg = 0.50 * t_leg
            w_hips = 1.0 - w_leg
            ji[i] = [0, 14, 17, 1]
            jw[i] = [w_hips, w_leg * 0.5, w_leg * 0.5, 0.0]
    return ji, jw


def _append_sleeve_tubes(
    verts: List[List[float]],
    norms: List[List[float]],
    uvs: List[List[float]],
    tris: List[List[int]],
    panels: List[PanelGeometry],
    *,
    arm_reach: float,
    r_shoulder: float,
    r_cuff: float,
    n_rings: int = 8,
    n_seg: int = 16,
) -> List[Tuple[int, int]]:
    tracking: List[Tuple[int, int]] = []
    configs = [
        ("left_sleeve", 1.0, CANONICAL_SHOULDER_ORIGIN_LEFT, CANONICAL_ARM_DIR_LEFT),
        ("right_sleeve", -1.0, CANONICAL_SHOULDER_ORIGIN_RIGHT, CANONICAL_ARM_DIR_RIGHT),
    ]
    for pname, side, origin, arm_dir in configs:
        v_start = len(verts)
        t_start = len(tris)
        tracking.append((v_start, n_rings * n_seg))
        arm_right = np.cross(arm_dir, np.array([0.0, 0.0, 1.0], dtype=np.float32))
        arm_right = arm_right / (np.linalg.norm(arm_right) or 1.0)
        arm_up = np.cross(arm_right, arm_dir)
        for r in range(n_rings):
            frac = r / max(1, n_rings - 1)
            center = origin + arm_dir * (frac * arm_reach)
            rad = r_shoulder + (r_cuff - r_shoulder) * frac
            for i in range(n_seg):
                phi = 2.0 * math.pi * i / n_seg
                n_vec = arm_right * math.cos(phi) + arm_up * math.sin(phi)
                p = center + n_vec * rad
                verts.append(p.tolist())
                norms.append(n_vec.tolist())
                u = (0.54 if side > 0 else 0.04) + 0.40 * (i / n_seg)
                v = 0.54 + 0.18 * frac
                uvs.append([u, v])
        for r in range(n_rings - 1):
            add_quad_strip(tris, v_start + r * n_seg, v_start + (r + 1) * n_seg, n_seg, closed=True)
        panels.append(PanelGeometry(pname, v_start, len(verts) - v_start, t_start, len(tris) - t_start, True))
    return tracking


def _append_diagonal_drape_ribbon(
    verts: List[List[float]],
    norms: List[List[float]],
    uvs: List[List[float]],
    tris: List[List[int]],
    panels: List[PanelGeometry],
    *,
    panel_name: str,
    width_m: float = 0.16,
    u_band: Tuple[float, float] = (0.04, 0.44),
) -> Tuple[int, int]:
    """Builds a smooth swept 3D cloth ribbon from right hip, diagonally over chest, over left shoulder, down back."""
    v_start = len(verts)
    t_start = len(tris)
    # 12 spine control points sweeping over front torso -> left shoulder -> back cascade
    waypoints = [
        (-0.20, 0.96, 0.16),
        (-0.14, 1.06, 0.19),
        (-0.06, 1.16, 0.20),
        (0.02, 1.26, 0.20),
        (0.09, 1.35, 0.17),
        (0.13, 1.43, 0.09),  # Top left shoulder crest
        (0.14, 1.41, -0.02),
        (0.13, 1.31, -0.13),
        (0.12, 1.18, -0.17),
        (0.11, 1.02, -0.18),
        (0.11, 0.86, -0.18),
        (0.12, 0.72, -0.18),
    ]
    n_across = 5
    for r_i, (cx, cy, cz) in enumerate(waypoints):
        v_uv = 0.05 + 0.90 * (r_i / (len(waypoints) - 1))
        for j in range(n_across):
            f = (j / (n_across - 1)) - 0.5  # -0.5 to +0.5
            pleat_wave = 0.006 * math.sin(j * math.pi)
            px = cx + f * width_m * 0.75
            py = cy + f * 0.012
            pz = cz + (pleat_wave if cz >= 0 else -pleat_wave)
            nz = 1.0 if cz >= 0 else -1.0
            verts.append([px, py, pz])
            norms.append([0.0, 0.15 if r_i == 5 else 0.0, nz])
            uvs.append([u_band[0] + (j / (n_across - 1)) * (u_band[1] - u_band[0]), v_uv])
    for r_i in range(len(waypoints) - 1):
        add_quad_strip(tris, v_start + r_i * n_across, v_start + (r_i + 1) * n_across, n_across, closed=False)
    v_cnt = len(verts) - v_start
    panels.append(PanelGeometry(panel_name, v_start, v_cnt, t_start, len(tris) - t_start, True))
    return v_start, v_cnt


def _finalize_output(
    *,
    category: str,
    subcategory: str,
    engine_id: str,
    start_t: float,
    verts: List[List[float]],
    uvs: List[List[float]],
    tris: List[List[int]],
    panels: List[PanelGeometry],
    joint_indices: np.ndarray,
    joint_weights: np.ndarray,
    fit: str,
    intelligence: Optional[GarmentIntelligenceV2Result],
    has_back_view: bool,
    material_tag: str,
    semantic_map: Dict[str, Tuple[str, Optional[str], str]],
    provenance_tier: str = "pattern_constructed",
) -> ReconstructionOutput:
    pos_np = np.array(verts, dtype=np.float32)
    idx_np = np.array(tris, dtype=np.uint32)
    norm_np = calculate_smooth_normals(pos_np, idx_np)
    uv_np = np.array(uvs, dtype=np.float32)

    mesh = GarmentMesh(pos_np, norm_np, uv_np, idx_np, joint_indices, joint_weights)
    quality_report = GarmentMeshValidator.validate(mesh)
    proportions = GarmentProportionsEstimator.estimate(
        category=category, subcategory=subcategory, fit=fit, intelligence=intelligence
    )
    obs_mask = identify_observed_surface(pos_np, has_back_view=has_back_view)
    obs_count = int(np.sum(obs_mask))
    inf_count = len(pos_np) - obs_count
    obs_ratio = round(obs_count / max(1, len(pos_np)), 3)

    graph = GarmentComponentGraph()
    for p in panels:
        b_min, b_max, dims = compute_component_bounds(pos_np, p.vertex_start_idx, p.vertex_count)
        sem_type, parent_id, attach = semantic_map.get(p.name, ("panel", None, "torso_root"))
        graph.add_node(
            GarmentComponentNode(
                component_id=p.name,
                category=category,
                semantic_type=sem_type,
                parent_id=parent_id,
                dimensions_m=dims,
                bounding_box_3d=(b_min, b_max),
                attachment_location=attach,
                material_assignment=material_tag,
                confidence=1.0,
                provenance=provenance_tier,
                vertex_range=(p.vertex_start_idx, p.vertex_count),
                triangle_range=(p.triangle_start_idx, p.triangle_count),
                representation_type="GEOMETRIC_MESH",
            )
        )

    return ReconstructionOutput(
        mesh=mesh,
        panels=panels,
        quality_report=quality_report,
        proportions=proportions,
        observed_vertex_count=obs_count,
        inferred_vertex_count=inf_count,
        observed_surface_ratio=obs_ratio,
        provenance=provenance_tier,
        engine_id=engine_id,
        reconstruction_time_ms=round((time.perf_counter() - start_t) * 1000.0, 2),
        component_graph=graph,
    )


class IndianDrapedGarmentBuilder:
    """Dedicated 3D parametric builder for Indian draped, unstitched, flared & layered silhouettes."""

    @staticmethod
    def build_saree_ensemble(
        *,
        category: str,
        subcategory: str,
        fit: str,
        intelligence: Optional[GarmentIntelligenceV2Result],
        has_back_view: bool,
        engine_id: str,
        provenance_tier: str = "pattern_constructed",
    ) -> ReconstructionOutput:
        t0 = time.perf_counter()
        sub_l = subcategory.lower()
        is_mekhela = "mekhela" in sub_l or "settu" in sub_l
        verts: List[List[float]] = []
        norms: List[List[float]] = []
        uvs: List[List[float]] = []
        tris: List[List[int]] = []
        panels: List[PanelGeometry] = []

        # 1. Cropped Choli Blouse (y = 1.15 .. 1.40)
        n_seg = 24
        choli_rings = [
            (1.40, 0.165, 0.105),
            (1.31, 0.184, 0.132),
            (1.22, 0.172, 0.120),
            (1.15, 0.156, 0.104),
        ]
        c_start = len(verts)
        ct_start = len(tris)
        c_ring_starts: List[int] = []
        for r_i, (y, rx, rz) in enumerate(choli_rings):
            c_ring_starts.append(len(verts))
            v_uv = 0.05 + 0.30 * (r_i / (len(choli_rings) - 1))
            for i in range(n_seg):
                th = 2.0 * math.pi * i / n_seg
                verts.append([rx * math.cos(th), y, 0.048 + rz * math.sin(th)])
                norms.append([math.cos(th), 0.0, math.sin(th)])
                uvs.append([0.55 + 0.40 * (i / n_seg), v_uv])
        for r_i in range(len(choli_rings) - 1):
            add_quad_strip(tris, c_ring_starts[r_i], c_ring_starts[r_i + 1], n_seg, closed=True)
        panels.append(PanelGeometry("fitted_choli_blouse", c_start, len(verts) - c_start, ct_start, len(tris) - ct_start, True))

        # 2. Choli short sleeves
        arm_tracking = _append_sleeve_tubes(
            verts, norms, uvs, tris, panels,
            arm_reach=0.18, r_shoulder=0.058, r_cuff=0.052, n_rings=6, n_seg=14,
        )

        # 3. Draped Saree Pleated Skirt / Mekhela Wrap (y = 1.01 .. 0.14) with front box pleat ridges
        skirt_rings = [
            (1.01, 0.190, 0.138),
            (0.84, 0.215, 0.158),
            (0.62, 0.232, 0.172),
            (0.38, 0.254, 0.188),
            (0.14, 0.278, 0.205),
        ]
        s_seg = 32
        s_start = len(verts)
        st_start = len(tris)
        s_starts: List[int] = []
        for r_i, (y, rx, rz) in enumerate(skirt_rings):
            s_starts.append(len(verts))
            v_uv = 0.38 + 0.56 * (r_i / (len(skirt_rings) - 1))
            for i in range(s_seg):
                th = 2.0 * math.pi * i / s_seg
                # Front center box pleat relief (around theta = pi/2, +Z side)
                front_ang = abs(math.sin(th)) if math.sin(th) > 0.35 else 0.0
                pleat_amp = 0.015 * front_ang * math.cos(10.0 * math.cos(th)) * (0.4 + 0.6 * r_i / 4.0)
                px = rx * math.cos(th)
                pz = 0.025 + (rz + pleat_amp) * math.sin(th)
                verts.append([px, y, pz])
                norms.append([math.cos(th), 0.0, math.sin(th)])
                uvs.append([0.04 + 0.44 * (i / s_seg), v_uv])
        for r_i in range(len(skirt_rings) - 1):
            add_quad_strip(tris, s_starts[r_i], s_starts[r_i + 1], s_seg, closed=True)
        skirt_name = "mekhela_pleated_lower_wrap" if is_mekhela else "saree_pleated_skirt_wrap"
        panels.append(PanelGeometry(skirt_name, s_start, len(verts) - s_start, st_start, len(tris) - st_start, True))

        # 4. Diagonal Shoulder Pallu / Chador Drape
        pallu_name = "chador_diagonal_drape" if is_mekhela else "diagonal_pallu_drape"
        p_start, p_cnt = _append_diagonal_drape_ribbon(
            verts, norms, uvs, tris, panels, panel_name=pallu_name, width_m=0.17, u_band=(0.54, 0.94),
        )

        pos_np = np.array(verts, dtype=np.float32)
        labels = assign_vertex_labels(
            len(pos_np),
            [
                ("fitted_choli", c_start, len(choli_rings) * n_seg),
                ("left_sleeve", arm_tracking[0][0], arm_tracking[0][1]),
                ("right_sleeve", arm_tracking[1][0], arm_tracking[1][1]),
                ("lower_wrap", s_start, len(skirt_rings) * s_seg),
                ("pallu", p_start, p_cnt),
            ],
            default="lower_wrap",
        )
        # Rig upper choli & sleeves via torso skinning, lower pleated skirt via wrap skinning, and pallu via torso
        ji_t, jw_t = compute_torso_skinning(pos_np, hem_y=0.72, top_y=1.42, component_labels=labels)
        ji_s, jw_s = _compute_skirt_wrap_skinning(pos_np, waist_y=1.01)
        lower_mask = np.array([lbl == "lower_wrap" for lbl in labels])
        ji_t[lower_mask] = ji_s[lower_mask]
        jw_t[lower_mask] = jw_s[lower_mask]

        return _finalize_output(
            category=category,
            subcategory=subcategory,
            engine_id=engine_id,
            provenance_tier=provenance_tier,
            start_t=t0,
            verts=verts,
            uvs=uvs,
            tris=tris,
            panels=panels,
            joint_indices=ji_t,
            joint_weights=jw_t,
            fit=fit,
            intelligence=intelligence,
            has_back_view=has_back_view,
            material_tag="woven_silk_or_handloom_drape",
            semantic_map={
                "fitted_choli_blouse": ("blouse_bodice", None, "upper_torso"),
                "left_sleeve": ("sleeve", "fitted_choli_blouse", "left_shoulder"),
                "right_sleeve": ("sleeve", "fitted_choli_blouse", "right_shoulder"),
                skirt_name: ("draped_pleats", "fitted_choli_blouse", "waist_wrap"),
                pallu_name: ("pallu_drape", skirt_name, "left_shoulder_diagonal"),
            },
        )

    @staticmethod
    def build_dhoti_or_veshti(
        *,
        category: str,
        subcategory: str,
        fit: str,
        intelligence: Optional[GarmentIntelligenceV2Result],
        has_back_view: bool,
        engine_id: str,
        provenance_tier: str = "pattern_constructed",
    ) -> ReconstructionOutput:
        t0 = time.perf_counter()
        sub_l = subcategory.lower()
        is_veshti = any(k in sub_l for k in ("veshti", "mundu", "lungi", "phanek", "rignai", "puan", "dakmanda"))
        verts: List[List[float]] = []
        norms: List[List[float]] = []
        uvs: List[List[float]] = []
        tris: List[List[int]] = []
        panels: List[PanelGeometry] = []

        if is_veshti:
            # Unstitched cylindrical wrap with overlapping front pleat/border
            rings = [
                (0.98, 0.195, 0.145),
                (0.76, 0.215, 0.165),
                (0.50, 0.228, 0.175),
                (0.24, 0.242, 0.185),
                (0.12, 0.248, 0.190),
            ]
            n_seg = 28
            v_start = len(verts)
            t_start = len(tris)
            r_starts: List[int] = []
            for r_i, (y, rx, rz) in enumerate(rings):
                r_starts.append(len(verts))
                v_uv = 0.05 + 0.90 * (r_i / (len(rings) - 1))
                for i in range(n_seg):
                    th = 2.0 * math.pi * i / n_seg
                    fold = 0.010 * max(0.0, math.sin(th))
                    verts.append([rx * math.cos(th), y, 0.02 + (rz + fold) * math.sin(th)])
                    norms.append([math.cos(th), 0.0, math.sin(th)])
                    uvs.append([0.05 + 0.90 * (i / n_seg), v_uv])
            for r_i in range(len(rings) - 1):
                add_quad_strip(tris, r_starts[r_i], r_starts[r_i + 1], n_seg, closed=True)
            panels.append(PanelGeometry("unstitched_veshti_wrap", v_start, len(verts) - v_start, t_start, len(tris) - t_start, True))

            pos_np = np.array(verts, dtype=np.float32)
            ji, jw = _compute_skirt_wrap_skinning(pos_np, waist_y=0.98)
            return _finalize_output(
                category=category,
                subcategory=subcategory,
                engine_id=engine_id,
                provenance_tier=provenance_tier,
                start_t=t0,
                verts=verts,
                uvs=uvs,
                tris=tris,
                panels=panels,
                joint_indices=ji,
                joint_weights=jw,
                fit=fit,
                intelligence=intelligence,
                has_back_view=has_back_view,
                material_tag="handloom_cotton_kasavu",
                semantic_map={"unstitched_veshti_wrap": ("unstitched_wrap", None, "waist_pelvis")},
            )

        # Bifurcated draped dhoti / dhoti_pants: waist girdle + billowing cowled pleated leg drapes tapering to ankle
        n_seg = 28
        w_start = len(verts)
        wt_start = len(tris)
        waist_rings = [(1.00, 0.192, 0.138), (0.86, 0.214, 0.155)]
        w_starts: List[int] = []
        for r_i, (y, rx, rz) in enumerate(waist_rings):
            w_starts.append(len(verts))
            for i in range(n_seg):
                th = 2.0 * math.pi * i / n_seg
                verts.append([rx * math.cos(th), y, 0.02 + rz * math.sin(th)])
                norms.append([math.cos(th), 0.0, math.sin(th)])
                uvs.append([0.08 + 0.84 * (i / n_seg), 0.06 + r_i * 0.12])
        add_quad_strip(tris, w_starts[0], w_starts[1], n_seg, closed=True)
        panels.append(PanelGeometry("dhoti_pleated_waistband", w_start, len(verts) - w_start, wt_start, len(tris) - wt_start, True))

        leg_seg = 18
        leg_profile = [
            (0.84, 0.118, 0.145),
            (0.68, 0.128, 0.158),  # Voluminous dhoti cowl mid-thigh
            (0.46, 0.105, 0.128),
            (0.24, 0.072, 0.082),
            (0.10, 0.056, 0.062),  # Gathered ankle cuff
        ]
        leg_track: List[Tuple[int, int]] = []
        for side_name, side in [("left_dhoti_drape", 1.0), ("right_dhoti_drape", -1.0)]:
            ls = len(verts)
            lts = len(tris)
            l_starts: List[int] = []
            for r_i, (y, rx_n, rz_n) in enumerate(leg_profile):
                l_starts.append(len(verts))
                cx = side * (0.104 + 0.008 * r_i / 4.0)
                for i in range(leg_seg):
                    th = 2.0 * math.pi * i / leg_seg
                    cowl = 0.012 * math.sin(3.0 * th) * (1.0 - r_i / 4.0) if math.sin(th) > 0 else 0.0
                    px = cx + (rx_n + cowl) * math.cos(th)
                    px = max(0.005, px) if side > 0 else min(-0.005, px)
                    pz = rz_n * math.sin(th)
                    verts.append([px, y, pz])
                    norms.append([math.cos(th), 0.0, math.sin(th)])
                    uvs.append([(0.54 if side > 0 else 0.04) + 0.42 * (i / leg_seg), 0.24 + 0.68 * (r_i / 4.0)])
            for r_i in range(len(leg_profile) - 1):
                add_quad_strip(tris, l_starts[r_i], l_starts[r_i + 1], leg_seg, closed=True)
            panels.append(PanelGeometry(side_name, ls, len(verts) - ls, lts, len(tris) - lts, True))
            leg_track.append((ls, len(leg_profile) * leg_seg))

        pos_np = np.array(verts, dtype=np.float32)
        labels = assign_vertex_labels(
            len(pos_np),
            [
                ("left_leg", leg_track[0][0], leg_track[0][1]),
                ("right_leg", leg_track[1][0], leg_track[1][1]),
            ],
            default="pelvis",
        )
        ji, jw = compute_bottoms_skinning(pos_np, crotch_y=0.84, waist_y=1.00, component_labels=labels)
        return _finalize_output(
            category=category,
            subcategory=subcategory,
            engine_id=engine_id,
            provenance_tier=provenance_tier,
            start_t=t0,
            verts=verts,
            uvs=uvs,
            tris=tris,
            panels=panels,
            joint_indices=ji,
            joint_weights=jw,
            fit=fit,
            intelligence=intelligence,
            has_back_view=has_back_view,
            material_tag="handloom_cotton_dhoti",
            semantic_map={
                "dhoti_pleated_waistband": ("waist_wrap", None, "pelvis_waist"),
                "left_dhoti_drape": ("bifurcated_drape", "dhoti_pleated_waistband", "left_thigh"),
                "right_dhoti_drape": ("bifurcated_drape", "dhoti_pleated_waistband", "right_thigh"),
            },
        )

    @staticmethod
    def build_lehenga_ensemble(
        *,
        category: str,
        subcategory: str,
        fit: str,
        intelligence: Optional[GarmentIntelligenceV2Result],
        has_back_view: bool,
        engine_id: str,
        provenance_tier: str = "pattern_constructed",
    ) -> ReconstructionOutput:
        t0 = time.perf_counter()
        verts: List[List[float]] = []
        norms: List[List[float]] = []
        uvs: List[List[float]] = []
        tris: List[List[int]] = []
        panels: List[PanelGeometry] = []

        # 1. Cropped Choli Bodice (y = 1.14 .. 1.40) + short sleeves
        n_seg = 24
        choli_rings = [(1.40, 0.165, 0.105), (1.30, 0.184, 0.132), (1.14, 0.156, 0.104)]
        c_start = len(verts)
        ct_start = len(tris)
        c_starts: List[int] = []
        for r_i, (y, rx, rz) in enumerate(choli_rings):
            c_starts.append(len(verts))
            for i in range(n_seg):
                th = 2.0 * math.pi * i / n_seg
                verts.append([rx * math.cos(th), y, 0.048 + rz * math.sin(th)])
                norms.append([math.cos(th), 0.0, math.sin(th)])
                uvs.append([0.55 + 0.40 * (i / n_seg), 0.05 + 0.25 * (r_i / 2.0)])
        for r_i in range(2):
            add_quad_strip(tris, c_starts[r_i], c_starts[r_i + 1], n_seg, closed=True)
        panels.append(PanelGeometry("lehenga_choli_bodice", c_start, len(verts) - c_start, ct_start, len(tris) - ct_start, True))

        arm_tracking = _append_sleeve_tubes(
            verts, norms, uvs, tris, panels,
            arm_reach=0.18, r_shoulder=0.058, r_cuff=0.052, n_rings=6, n_seg=14,
        )

        # 2. Voluminous Gored Kalidar Flared Skirt (y = 1.02 .. 0.10) with radial flare flutes
        l_rings = [
            (1.02, 0.188, 0.136),
            (0.84, 0.238, 0.185),
            (0.62, 0.295, 0.242),
            (0.36, 0.352, 0.298),
            (0.10, 0.405, 0.348),
        ]
        l_seg = 36
        l_start = len(verts)
        lt_start = len(tris)
        l_starts: List[int] = []
        for r_i, (y, rx, rz) in enumerate(l_rings):
            l_starts.append(len(verts))
            flare_f = r_i / (len(l_rings) - 1)
            for i in range(l_seg):
                th = 2.0 * math.pi * i / l_seg
                kali_flute = 0.016 * flare_f * math.cos(12.0 * th)
                verts.append([(rx + kali_flute) * math.cos(th), y, 0.02 + (rz + kali_flute) * math.sin(th)])
                norms.append([math.cos(th), 0.0, math.sin(th)])
                uvs.append([0.04 + 0.45 * (i / l_seg), 0.34 + 0.60 * flare_f])
        for r_i in range(len(l_rings) - 1):
            add_quad_strip(tris, l_starts[r_i], l_starts[r_i + 1], l_seg, closed=True)
        panels.append(PanelGeometry("lehenga_kalidar_flared_skirt", l_start, len(verts) - l_start, lt_start, len(tris) - lt_start, True))

        # 3. Draped Dupatta overlay ribbon
        d_start, d_cnt = _append_diagonal_drape_ribbon(
            verts, norms, uvs, tris, panels, panel_name="lehenga_dupatta_drape", width_m=0.14, u_band=(0.54, 0.94),
        )

        pos_np = np.array(verts, dtype=np.float32)
        labels = assign_vertex_labels(
            len(pos_np),
            [
                ("choli", c_start, len(choli_rings) * n_seg),
                ("left_sleeve", arm_tracking[0][0], arm_tracking[0][1]),
                ("right_sleeve", arm_tracking[1][0], arm_tracking[1][1]),
                ("lehenga_skirt", l_start, len(l_rings) * l_seg),
                ("dupatta", d_start, d_cnt),
            ],
            default="lehenga_skirt",
        )
        ji_t, jw_t = compute_torso_skinning(pos_np, hem_y=0.72, top_y=1.42, component_labels=labels)
        ji_s, jw_s = _compute_skirt_wrap_skinning(pos_np, waist_y=1.02)
        sk_mask = np.array([lbl == "lehenga_skirt" for lbl in labels])
        ji_t[sk_mask] = ji_s[sk_mask]
        jw_t[sk_mask] = jw_s[sk_mask]

        return _finalize_output(
            category=category,
            subcategory=subcategory,
            engine_id=engine_id,
            provenance_tier=provenance_tier,
            start_t=t0,
            verts=verts,
            uvs=uvs,
            tris=tris,
            panels=panels,
            joint_indices=ji_t,
            joint_weights=jw_t,
            fit=fit,
            intelligence=intelligence,
            has_back_view=has_back_view,
            material_tag="embroidered_silk_or_velvet",
            semantic_map={
                "lehenga_choli_bodice": ("choli", None, "upper_torso"),
                "left_sleeve": ("sleeve", "lehenga_choli_bodice", "left_shoulder"),
                "right_sleeve": ("sleeve", "lehenga_choli_bodice", "right_shoulder"),
                "lehenga_kalidar_flared_skirt": ("kalidar_skirt", "lehenga_choli_bodice", "waist_pelvis"),
                "lehenga_dupatta_drape": ("dupatta_drape", "lehenga_choli_bodice", "left_shoulder_diagonal"),
            },
        )

    @staticmethod
    def build_ethnic_vest_or_coat(
        *,
        category: str,
        subcategory: str,
        fit: str,
        intelligence: Optional[GarmentIntelligenceV2Result],
        has_back_view: bool,
        engine_id: str,
        provenance_tier: str = "pattern_constructed",
    ) -> ReconstructionOutput:
        """Builds sleeveless Nehru Jacket / Sadri or full-sleeve structured Sherwani / Bandhgala / Pheran."""
        t0 = time.perf_counter()
        sub_l = subcategory.lower()
        is_vest = any(k in sub_l for k in ("nehru", "sadri", "modi", "waistcoat"))
        is_pheran = any(k in sub_l for k in ("pheran", "goncha", "bakhu"))
        ease = 0.048 if is_pheran else 0.020
        hem_y = 0.84 if is_vest else (0.44 if is_pheran else 0.62)

        verts: List[List[float]] = []
        norms: List[List[float]] = []
        uvs: List[List[float]] = []
        tris: List[List[int]] = []
        panels: List[PanelGeometry] = []
        n_seg = 28

        rings = [
            (1.42, 0.174 + ease, 0.114 + ease),
            (1.26, 0.188 + ease, 0.128 + ease),
            (1.06, 0.172 + ease, 0.118 + ease),
            (0.86, 0.194 + ease, 0.132 + ease),
            (hem_y, 0.212 + ease, 0.145 + ease),
        ]
        if is_vest:
            rings = rings[:-1] + [(hem_y, 0.196 + ease, 0.134 + ease)]

        t_start = len(verts)
        tt_start = len(tris)
        r_starts: List[int] = []
        for r_i, (y, rx, rz) in enumerate(rings):
            r_starts.append(len(verts))
            v_uv = 0.05 + 0.78 * (r_i / (len(rings) - 1))
            for i in range(n_seg):
                th = 2.0 * math.pi * i / n_seg
                verts.append([rx * math.cos(th), y, 0.045 + rz * math.sin(th)])
                norms.append([math.cos(th), 0.0, math.sin(th)])
                uvs.append([0.05 + 0.90 * (i / n_seg), v_uv])
        for r_i in range(len(rings) - 1):
            add_quad_strip(tris, r_starts[r_i], r_starts[r_i + 1], n_seg, closed=True)
        body_name = "pheran_wool_body" if is_pheran else ("nehru_vest_body" if is_vest else "sherwani_bandhgala_body")
        panels.append(PanelGeometry(body_name, t_start, len(verts) - t_start, tt_start, len(tris) - tt_start, True))

        arm_tracking: List[Tuple[int, int]] = []
        if not is_vest:
            arm_tracking = _append_sleeve_tubes(
                verts, norms, uvs, tris, panels,
                arm_reach=0.52, r_shoulder=0.072 if is_pheran else 0.064, r_cuff=0.068 if is_pheran else 0.050,
            )

        pos_np = np.array(verts, dtype=np.float32)
        label_ranges: List[Tuple[str, int, int]] = []
        if arm_tracking:
            label_ranges = [
                ("left_sleeve", arm_tracking[0][0], arm_tracking[0][1]),
                ("right_sleeve", arm_tracking[1][0], arm_tracking[1][1]),
            ]
        labels = assign_vertex_labels(len(pos_np), label_ranges, default="torso")
        ji, jw = compute_torso_skinning(pos_np, hem_y=hem_y, top_y=1.42, is_kurta=True, component_labels=labels)
        return _finalize_output(
            category=category,
            subcategory=subcategory,
            engine_id=engine_id,
            provenance_tier=provenance_tier,
            start_t=t0,
            verts=verts,
            uvs=uvs,
            tris=tris,
            panels=panels,
            joint_indices=ji,
            joint_weights=jw,
            fit=fit,
            intelligence=intelligence,
            has_back_view=has_back_view,
            material_tag="wool_felt" if is_pheran else "raw_silk_or_brocade",
            semantic_map={
                body_name: ("torso", None, "spine_core"),
                "left_sleeve": ("sleeve", body_name, "left_shoulder"),
                "right_sleeve": ("sleeve", body_name, "right_shoulder"),
            },
        )
