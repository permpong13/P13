# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except
"""P13 Columns Cal — Pro Edition (Exact Legacy Shared Parameters)."""
from __future__ import print_function

__title__ = "Columns\nCal"
__author__ = "Permpong Taweekul (P13)"
__doc__ = "Set Column Levels Parameters: Base_Level, Level_Bottom_of_Column & Level_Top_of_Column."

import os
from pyrevit import DB
import p13_calc_pro as core

# ชื่อพารามิเตอร์ดั้งเดิม 100% จาก Column_Cal.py
DEFAULT_PARAMS = {
    "base": "Base_Level",
    "bottom": "Level_Bottom_of_Column",
    "top": "Level_Top_of_Column",
}

# Optional Tag Support (จะซิงค์เฉพาะเมื่อมีไฟล์ .rfa วางอยู่ในโฟลเดอร์ ไม่เด้งถามหาไฟล์ถ้าไม่มี)
COL_TAG_CFG = {
    "bic": DB.BuiltInCategory.OST_StructuralColumnTags,
    "file_name": "Column_Tag_By_P13.rfa",
    "family_name": "Column_Tag_By_P13",
    "preferred_type": None,
    "config_name": "ColumnCal",
    "config_key": "column_tag_family_path",
    "optional": True,
}


def _get_level_param(doc, col, bips, fallback_names):
    for bip in bips:
        try:
            p = col.get_Parameter(bip)
            if p and p.StorageType == DB.StorageType.ElementId:
                lid = p.AsElementId()
                if lid and lid != DB.ElementId.InvalidElementId:
                    lvl = doc.GetElement(lid)
                    if isinstance(lvl, DB.Level):
                        return lvl
        except Exception:
            continue
    for nm in fallback_names:
        p = col.LookupParameter(nm)
        if p and p.StorageType == DB.StorageType.ElementId:
            lid = p.AsElementId()
            if lid and lid != DB.ElementId.InvalidElementId:
                lvl = doc.GetElement(lid)
                if isinstance(lvl, DB.Level):
                    return lvl
    return None


def _get_double_param(col, bips, fallback_names):
    for bip in bips:
        try:
            p = col.get_Parameter(bip)
            if p and p.HasValue and p.StorageType == DB.StorageType.Double:
                return p.AsDouble()
        except Exception:
            continue
    for nm in fallback_names:
        p = col.LookupParameter(nm)
        if p and p.HasValue and p.StorageType == DB.StorageType.Double:
            return p.AsDouble()
    return 0.0


def analyze_columns(doc, elements, datum_mode, base_fmt, _include_arch_cols, param_map):
    survey_off = core.get_survey_offset_ft(doc) if datum_mode == "SURVEY" else 0.0
    records = []

    for col in elements:
        if isinstance(col, DB.FamilyInstance) and col.SuperComponent is not None:
            continue
        if core.is_demolished(col):
            continue

        cid = core.eid_val(col.Id)
        label = core.get_family_and_type_label(doc, col)
        in_grp = core.is_element_in_group(col)
        lock_owner = core.get_worksharing_lock_owner(doc, col.Id)

        base_lvl = _get_level_param(
            doc, col,
            (DB.BuiltInParameter.FAMILY_BASE_LEVEL_PARAM, DB.BuiltInParameter.SCHEDULE_LEVEL_PARAM),
            ("Base Level", "Schedule Level"),
        )
        top_lvl = _get_level_param(
            doc, col,
            (DB.BuiltInParameter.FAMILY_TOP_LEVEL_PARAM,),
            ("Top Level",),
        )

        base_off_ft = _get_double_param(
            col,
            (DB.BuiltInParameter.FAMILY_BASE_LEVEL_OFFSET_PARAM, DB.BuiltInParameter.SCHEDULE_BASE_LEVEL_OFFSET_PARAM),
            ("Base Offset",),
        )
        top_off_ft = _get_double_param(
            col,
            (DB.BuiltInParameter.FAMILY_TOP_LEVEL_OFFSET_PARAM,),
            ("Top Offset",),
        )

        src = u"Levels + Offsets"
        if base_lvl is not None and top_lvl is not None:
            base_int_ft = float(base_lvl.Elevation)
            bot_int_ft = base_int_ft + base_off_ft
            top_int_ft = float(top_lvl.Elevation) + top_off_ft
            lvl_name = u"{} -> {}".format(
                core.get_element_name(base_lvl, u"B"),
                core.get_element_name(top_lvl, u"T"),
            )
            base_only_name = core.get_element_name(base_lvl, u"Level")
        else:
            # Fallback for curve-driven Slanted Columns without explicit Top Level
            loc = getattr(col, "Location", None)
            bb = col.get_BoundingBox(None)
            if loc is not None and hasattr(loc, "Curve") and loc.Curve is not None:
                z0 = loc.Curve.GetEndPoint(0).Z
                z1 = loc.Curve.GetEndPoint(1).Z
                bot_int_ft = float(min(z0, z1))
                top_int_ft = float(max(z0, z1))
                base_int_ft = float(base_lvl.Elevation) if base_lvl else bot_int_ft
                base_only_name = core.get_element_name(base_lvl, u"CurveZ") if base_lvl else u"Slanted"
                lvl_name = base_only_name
                src = u"Slanted Curve"
            elif bb is not None and base_lvl is not None:
                base_int_ft = float(base_lvl.Elevation)
                bot_int_ft = float(bb.Min.Z)
                top_int_ft = float(bb.Max.Z)
                base_only_name = core.get_element_name(base_lvl, u"Level")
                lvl_name = base_only_name
                src = u"3D BBox"
            else:
                records.append({
                    "el": col, "id": cid, "label": label, "level_name": u"-",
                    "bottom_ft": 0.0, "top_ft": 0.0, "in_group": in_grp,
                    "lock_owner": lock_owner, "valid": False, "needs_update": False,
                    "writes": [], "status": u"Missing Base/Top Level",
                })
                continue

        base_dat_ft = core.apply_datum_offset(base_int_ft, base_lvl, datum_mode, survey_off)
        bot_dat_ft = core.apply_datum_offset(bot_int_ft, base_lvl, datum_mode, survey_off)
        top_dat_ft = core.apply_datum_offset(top_int_ft, base_lvl, datum_mode, survey_off)
        base_txt = core.format_base_text(base_only_name, base_dat_ft, base_fmt)

        writes = core.build_writes_for_element(
            col, param_map, base_dat_ft, base_txt, bot_dat_ft, top_dat_ft
        )

        all_ok = bool(writes) and all(
            core.is_param_value_current(col.LookupParameter(w["name"]), w["val_ft"], w.get("text"))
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
            "el": col, "id": cid, "label": label, "level_name": lvl_name,
            "bottom_ft": bot_dat_ft, "top_ft": top_dat_ft, "in_group": in_grp,
            "lock_owner": lock_owner, "valid": True,
            "needs_update": (not all_ok) and (not lock_owner) and (not in_grp),
            "writes": writes, "status": st_txt,
        })

    return records


if __name__ == "__main__":
    core.run_calculator_workflow(
        tool_key="ColumnsCal",
        tool_title="Columns Cal",
        tool_subtitle="Updates Base_Level, Level_Bottom_of_Column & Level_Top_of_Column (100% Group Safe)",
        target_bics=[DB.BuiltInCategory.OST_StructuralColumns],
        default_params=DEFAULT_PARAMS,
        analyzer_fn=analyze_columns,
        extra_opt_label=u"Include Architectural Columns (OST_Columns) as well",
        script_dir=os.path.dirname(__file__),
        tag_cfg=COL_TAG_CFG,
    )
