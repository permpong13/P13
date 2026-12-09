
# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except
"""P13 Wall Top Cal - Pro Edition v2.2 (Strict Category: Walls Only)."""
from __future__ import print_function

__title__ = "Wall\nCal"
__author__ = "Permpong Taweekul (P13)"
__doc__ = (
    "Calculate wall elevations strictly for Wall elements (Category: Walls / OST_Walls)\n"
    "and configure Wall Tag by P13 for the project."
)

import os
from System.Collections.Generic import List
from pyrevit import DB, HOST_APP
import p13_calc_pro as core

# Strict Wall filtering options within OST_Walls:
WALL_BIC = DB.BuiltInCategory.OST_Walls
ALLOW_CURTAIN_WALLS = False   # False = skip Curtain Wall / Storefront (process solid/basic walls only)
ALLOW_INPLACE_WALLS = False   # False = skip Model In-Place / DirectShape items without wall constraints

# Exact legacy Shared Parameter names (100% matched with Wall Tag by P13.rfa)
DEFAULT_PARAMS = {
    "base": "Base_Level",
    "bottom": "Level_Bottom_of_Column",
    "top": "Top of Wall",
}

# Exact legacy Wall Tag family configuration
WALL_TAG_CFG = {
    "bic": DB.BuiltInCategory.OST_WallTags,
    "file_name": "Wall Tag by P13.rfa",
    "family_name": "Wall Tag by P13",
    "preferred_type": "Wall Tag",
    "config_name": "WallCal",
    "config_key": "wall_tag_family_path",
    "optional": False,
}


def get_wall_category_id_val():
    """Return integer ElementId value for BuiltInCategory.OST_Walls (Revit 2024-2026 safe)."""
    return core.eid_val(DB.ElementId(WALL_BIC))


def is_strict_wall_element(el):
    """Return True ONLY if element is a valid model Wall instance in Category: Walls (OST_Walls)."""
    if el is None or isinstance(el, DB.ElementType):
        return False
    if getattr(el, "ViewSpecific", False):
        return False

    # 1. Strict Category check: MUST be OST_Walls (-2000011)
    cat = getattr(el, "Category", None)
    if cat is None:
        return False
    if core.eid_val(cat.Id) != get_wall_category_id_val():
        return False

    # 2. Exclude Wall Sweeps / Reveals
    if isinstance(el, DB.WallSweep):
        return False

    # 3. Native DB.Wall checks (skip StackedWall parent container & optional Curtain Walls)
    if isinstance(el, DB.Wall):
        try:
            if hasattr(el, "IsStackedWall") and el.IsStackedWall:
                return False
        except Exception:
            pass

        if not ALLOW_CURTAIN_WALLS:
            try:
                wtype = el.WallType
                if wtype is not None and wtype.Kind == DB.WallKind.Curtain:
                    return False
            except Exception:
                pass
        return True

    # 4. Non-DB.Wall objects inside OST_Walls (e.g. Model In-Place / FaceWall / DirectShape)
    return bool(ALLOW_INPLACE_WALLS)


def sanitize_preselection_for_walls():
    """Filter active Revit selection so non-Wall categories never leak into Wall Cal."""
    try:
        uidoc = HOST_APP.uidoc
        doc = HOST_APP.doc
        if uidoc is None or doc is None:
            return

        sel_ids = list(uidoc.Selection.GetElementIds())
        if not sel_ids:
            return

        valid_wall_ids = List[DB.ElementId]()
        for eid in sel_ids:
            el = doc.GetElement(eid)
            if is_strict_wall_element(el) and not core.is_demolished(el):
                valid_wall_ids.Add(eid)

        # Update selection only when non-wall elements were mixed in (or clear if 0 walls selected)
        if valid_wall_ids.Count != len(sel_ids):
            uidoc.Selection.SetElementIds(valid_wall_ids)
    except Exception:
        pass


def resolve_inplace_wall_elevations(doc, el):
    """Fallback elevation resolver when ALLOW_INPLACE_WALLS is set to True."""
    lvl = None
    for bip in (
        DB.BuiltInParameter.FAMILY_LEVEL_PARAM,
        DB.BuiltInParameter.INSTANCE_SCHEDULE_ONLY_LEVEL_PARAM,
        DB.BuiltInParameter.LEVEL_PARAM,
    ):
        p = el.get_Parameter(bip)
        if p and p.StorageType == DB.StorageType.ElementId:
            lid = p.AsElementId()
            if lid and lid != DB.ElementId.InvalidElementId:
                cand = doc.GetElement(lid)
                if isinstance(cand, DB.Level):
                    lvl = cand
                    break

    if lvl is None and getattr(el, "LevelId", None) and el.LevelId != DB.ElementId.InvalidElementId:
        cand = doc.GetElement(el.LevelId)
        if isinstance(cand, DB.Level):
            lvl = cand

    bb = el.get_BoundingBox(None)
    if lvl is None or bb is None or (bb.Max.Z - bb.Min.Z) <= 0.01:
        return None, 0.0, 0.0, 0.0
    return lvl, float(lvl.Elevation), float(bb.Min.Z), float(bb.Max.Z)


def analyze_walls(doc, elements, datum_mode, base_fmt, sync_attached_bbox, param_map):
    survey_off = core.get_survey_offset_ft(doc) if datum_mode == "SURVEY" else 0.0
    records = []

    for wall in elements:
        # Strict gate: ignore anything outside Category Walls (OST_Walls) or non-target wall types
        if not is_strict_wall_element(wall):
            continue
        if core.is_demolished(wall):
            continue

        wid = core.eid_val(wall.Id)
        label = core.get_family_and_type_label(doc, wall)
        in_grp = core.is_element_in_group(wall)
        lock_owner = core.get_worksharing_lock_owner(doc, wall.Id)

        # Optional branch if ALLOW_INPLACE_WALLS is explicitly enabled
        if not isinstance(wall, DB.Wall):
            base_lvl, base_int_ft, bot_int_ft, top_int_ft = resolve_inplace_wall_elevations(doc, wall)
            if not isinstance(base_lvl, DB.Level):
                continue
            lvl_name = core.get_element_name(base_lvl, u"Level")
            src = u"In-Place Wall 3D Geometry"
        else:
            p_base_lvl = wall.get_Parameter(DB.BuiltInParameter.WALL_BASE_CONSTRAINT)
            base_lvl_id = p_base_lvl.AsElementId() if p_base_lvl else DB.ElementId.InvalidElementId
            base_lvl = (
                doc.GetElement(base_lvl_id)
                if (base_lvl_id and base_lvl_id != DB.ElementId.InvalidElementId)
                else None
            )

            if not isinstance(base_lvl, DB.Level):
                records.append({
                    "el": wall, "id": wid, "label": label, "level_name": u"-",
                    "bottom_ft": 0.0, "top_ft": 0.0, "in_group": in_grp,
                    "lock_owner": lock_owner, "valid": False, "needs_update": False,
                    "writes": [], "status": u"Missing Base Constraint",
                })
                continue

            lvl_name = core.get_element_name(base_lvl, u"Level")
            p_base_off = wall.get_Parameter(DB.BuiltInParameter.WALL_BASE_OFFSET)
            base_off_ft = p_base_off.AsDouble() if (p_base_off and p_base_off.HasValue) else 0.0

            base_int_ft = float(base_lvl.Elevation)
            bot_int_ft = base_int_ft + base_off_ft

            # Check Top Constraint Level first, then fallback to Unconnected Height
            p_top_lvl = wall.get_Parameter(DB.BuiltInParameter.WALL_HEIGHT_TYPE)
            top_lvl_id = p_top_lvl.AsElementId() if p_top_lvl else DB.ElementId.InvalidElementId
            top_lvl = (
                doc.GetElement(top_lvl_id)
                if (top_lvl_id and top_lvl_id != DB.ElementId.InvalidElementId)
                else None
            )

            p_unconn = wall.LookupParameter("Unconnected Height") or wall.get_Parameter(
                DB.BuiltInParameter.WALL_USER_HEIGHT_PARAM
            )

            if isinstance(top_lvl, DB.Level):
                p_top_off = wall.get_Parameter(DB.BuiltInParameter.WALL_TOP_OFFSET)
                top_off_ft = p_top_off.AsDouble() if (p_top_off and p_top_off.HasValue) else 0.0
                top_int_ft = float(top_lvl.Elevation) + top_off_ft
                src = u"Top Level ({})".format(core.get_element_name(top_lvl, u""))
            elif p_unconn and p_unconn.HasValue:
                top_int_ft = bot_int_ft + p_unconn.AsDouble()
                src = u"Unconnected Height"
            else:
                records.append({
                    "el": wall, "id": wid, "label": label, "level_name": lvl_name,
                    "bottom_ft": 0.0, "top_ft": 0.0, "in_group": in_grp,
                    "lock_owner": lock_owner, "valid": False, "needs_update": False,
                    "writes": [], "status": u"Missing Height Parameter",
                })
                continue

            # Optional Attached Top/Base actual 3D geometry sync (independent Top vs Base check)
            if sync_attached_bbox:
                try:
                    p_att_top = wall.get_Parameter(DB.BuiltInParameter.WALL_TOP_IS_ATTACHED)
                    p_att_base = wall.get_Parameter(DB.BuiltInParameter.WALL_BASE_IS_ATTACHED)
                    att_top = bool(p_att_top and p_att_top.AsInteger() == 1)
                    att_base = bool(p_att_base and p_att_base.AsInteger() == 1)
                    if att_top or att_base:
                        bb = wall.get_BoundingBox(None)
                        if bb is not None and (bb.Max.Z - bb.Min.Z) > 0.05:
                            if att_base:
                                bot_int_ft = float(bb.Min.Z)
                            if att_top:
                                top_int_ft = float(bb.Max.Z)
                            src = u"Attached 3D Geometry"
                except Exception:
                    pass

        base_dat_ft = core.apply_datum_offset(base_int_ft, base_lvl, datum_mode, survey_off)
        bot_dat_ft = core.apply_datum_offset(bot_int_ft, base_lvl, datum_mode, survey_off)
        top_dat_ft = core.apply_datum_offset(top_int_ft, base_lvl, datum_mode, survey_off)
        base_txt = core.format_base_text(lvl_name, base_dat_ft, base_fmt)

        writes = core.build_writes_for_element(
            wall, param_map, base_dat_ft, base_txt, bot_dat_ft, top_dat_ft
        )

        all_ok = bool(writes) and all(
            core.is_param_value_current(wall.LookupParameter(w["name"]), w["val_ft"], w.get("text"))
            for w in writes
        )

        if lock_owner:
            st_txt = u"LOCKED by {}".format(lock_owner)
        elif in_grp:
            st_txt = u"GROUPED (Base_Level Safe / Length Protected)"
        elif all_ok:
            st_txt = u"Up-to-Date ({})".format(src)
        else:
            st_txt = u"Ready to Update ({})".format(src)

        records.append({
            "el": wall, "id": wid, "label": label, "level_name": lvl_name,
            "bottom_ft": bot_dat_ft, "top_ft": top_dat_ft, "in_group": in_grp,
            "lock_owner": lock_owner, "valid": True,
            "needs_update": (not all_ok) and (not lock_owner) and (not in_grp),
            "writes": writes, "status": st_txt,
        })

    return records


def main():
    sanitize_preselection_for_walls()
    core.run_calculator_workflow(
        tool_key="WallCal",
        tool_title="Wall Top Cal",
        tool_subtitle="Strictly Category: Walls (OST_Walls) | Updates Base_Level, Bottom & Top of Wall",
        target_bics=[WALL_BIC],
        default_params=DEFAULT_PARAMS,
        analyzer_fn=analyze_walls,
        extra_opt_label=u"Use Exact 3D Height When Wall Top/Base Is Attached",
        script_dir=os.path.dirname(os.path.abspath(__file__)),
        tag_cfg=WALL_TAG_CFG,
    )


if __name__ == "__main__":
    main()