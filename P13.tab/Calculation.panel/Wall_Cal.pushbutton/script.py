# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except
"""P13 Wall Top Cal — Pro Edition (Exact Legacy Shared Parameters & Tag Sync)."""
from __future__ import print_function

__title__ = "Wall\nCal"
__author__ = "Permpong Taweekul (P13)"
__doc__ = "Calculate wall elevations and configure Wall Tag by P13 for the project."

import os
from pyrevit import DB
import p13_calc_pro as core

# ชื่อพารามิเตอร์ดั้งเดิม 100% จาก Wall_Cal.py (ตรงกับ Wall Tag by P13.rfa)
DEFAULT_PARAMS = {
    "base": "Base_Level",
    "bottom": "Level_Bottom_of_Column",
    "top": "Top of Wall",
}

# ไฟล์ Tag, Family Name, Type Name และ Config Key ดั้งเดิมจาก Wall_Cal.py
WALL_TAG_CFG = {
    "bic": DB.BuiltInCategory.OST_WallTags,
    "file_name": "Wall Tag by P13.rfa",
    "family_name": "Wall Tag by P13",
    "preferred_type": "Wall Tag",
    "config_name": "WallCal",
    "config_key": "wall_tag_family_path",
    "optional": False,
}


def analyze_walls(doc, elements, datum_mode, base_fmt, sync_attached_bbox, param_map):
    survey_off = core.get_survey_offset_ft(doc) if datum_mode == "SURVEY" else 0.0
    records = []

    for wall in elements:
        if core.is_demolished(wall):
            continue
        try:
            if hasattr(wall, "IsStackedWall") and wall.IsStackedWall:
                continue
        except Exception:
            pass

        wid = core.eid_val(wall.Id)
        label = core.get_family_and_type_label(doc, wall)
        in_grp = core.is_element_in_group(wall)
        lock_owner = core.get_worksharing_lock_owner(doc, wall.Id)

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

        # Check Top Constraint Level first, then fallback to Unconnected Height (WALL_USER_HEIGHT_PARAM)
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

        # Optional Attached Top/Base actual 3D geometry sync
        if sync_attached_bbox:
            try:
                p_att_top = wall.get_Parameter(DB.BuiltInParameter.WALL_TOP_IS_ATTACHED)
                p_att_base = wall.get_Parameter(DB.BuiltInParameter.WALL_BASE_IS_ATTACHED)
                is_att = (p_att_top and p_att_top.AsInteger() == 1) or (
                    p_att_base and p_att_base.AsInteger() == 1
                )
                if is_att:
                    bb = wall.get_BoundingBox(None)
                    if bb is not None and (bb.Max.Z - bb.Min.Z) > 0.05:
                        bot_int_ft = float(bb.Min.Z)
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


if __name__ == "__main__":
    core.run_calculator_workflow(
        tool_key="WallCal",
        tool_title="Wall Top Cal",
        tool_subtitle="Updates Base_Level, Level_Bottom_of_Column & Top of Wall (100% Model Group Safe)",
        target_bics=[DB.BuiltInCategory.OST_Walls],
        default_params=DEFAULT_PARAMS,
        analyzer_fn=analyze_walls,
        extra_opt_label=u"Use Exact 3D Height When Wall Top/Base Is Attached",
        script_dir=os.path.dirname(__file__),
        tag_cfg=WALL_TAG_CFG,
    )
