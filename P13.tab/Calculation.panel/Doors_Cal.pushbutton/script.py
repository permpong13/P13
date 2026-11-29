# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except
"""P13 Door Top Cal — Pro Edition (Exact Legacy Shared Parameters & Tag Sync)."""
from __future__ import print_function

__title__ = "Door\nCal"
__author__ = "Permpong Taweekul (P13)"
__doc__ = "Update Door Parameters: Base_Level, Bottom of Door & Top of Door."

import os
from pyrevit import DB
import p13_calc_pro as core

# ชื่อพารามิเตอร์ดั้งเดิม 100% จาก Doors_Cal.py
DEFAULT_PARAMS = {
    "base": "Base_Level",
    "bottom": "Bottom of Door",
    "top": "Top of Door",
}

# ไฟล์ Tag และ Config Key ดั้งเดิมจาก Doors_Cal.py
DOOR_TAG_CFG = {
    "bic": DB.BuiltInCategory.OST_DoorTags,
    "file_name": "Door_Tag_By_P13.rfa",
    "family_name": "Door_Tag_By_P13",
    "preferred_type": None,
    "config_name": "DoorsCal",
    "config_key": "door_tag_family_path",
    "optional": False,
}


def _resolve_door_sill_and_height(doc, door, use_bbox_fallback):
    # 1. Sill Height (Instance -> Type Default Sill Height -> Type Sill Height)
    sill_p = door.get_Parameter(DB.BuiltInParameter.INSTANCE_SILL_HEIGHT_PARAM)
    if not sill_p or not sill_p.HasValue:
        sill_p = door.LookupParameter("Sill Height")

    dtype = doc.GetElement(door.GetTypeId())
    if (not sill_p or not sill_p.HasValue) and dtype is not None:
        sill_p = dtype.LookupParameter("Default Sill Height") or dtype.LookupParameter("Sill Height")

    sill_ft = sill_p.AsDouble() if (sill_p and sill_p.HasValue) else 0.0

    # 2. Door Height (Instance -> Type -> Rough Height -> Length Candidate Scan)
    ht_p = door.get_Parameter(DB.BuiltInParameter.FAMILY_HEIGHT_PARAM)
    if not ht_p or not ht_p.HasValue:
        ht_p = door.LookupParameter("Height")

    if (not ht_p or not ht_p.HasValue) and dtype is not None:
        ht_p = (
            dtype.get_Parameter(DB.BuiltInParameter.FAMILY_HEIGHT_PARAM)
            or dtype.LookupParameter("Height")
            or dtype.get_Parameter(DB.BuiltInParameter.FAMILY_ROUGH_HEIGHT_PARAM)
            or dtype.LookupParameter("Rough Height")
        )
        if not ht_p or not ht_p.HasValue:
            for p in dtype.Parameters:
                if p.StorageType == DB.StorageType.Double and p.HasValue and p.AsDouble() > 0.1:
                    nm = core.to_text(p.Definition.Name).lower()
                    if ("height" in nm or nm in ("h", "ht")) and "sill" not in nm:
                        ht_p = p
                        break

    if ht_p and ht_p.HasValue and ht_p.AsDouble() > 1e-4:
        return sill_ft, ht_p.AsDouble(), u"Param"

    # 3. Curtain Wall Door Panel 3D BoundingBox Fallback
    if use_bbox_fallback:
        bb = door.get_BoundingBox(None)
        if bb is not None and (bb.Max.Z - bb.Min.Z) > 0.1:
            return None, (bb.Max.Z - bb.Min.Z), u"3D BBox"

    return None, None, u"Missing Height Parameter"


def analyze_doors(doc, elements, datum_mode, base_fmt, use_bbox_fallback, param_map):
    survey_off = core.get_survey_offset_ft(doc) if datum_mode == "SURVEY" else 0.0
    records = []

    for door in elements:
        if isinstance(door, DB.FamilyInstance) and door.SuperComponent is not None:
            continue
        if core.is_demolished(door):
            continue

        did = core.eid_val(door.Id)
        label = core.get_family_and_type_label(doc, door)
        in_grp = core.is_element_in_group(door)
        lock_owner = core.get_worksharing_lock_owner(doc, door.Id)

        lp = door.get_Parameter(DB.BuiltInParameter.FAMILY_LEVEL_PARAM)
        lvl_id = lp.AsElementId() if lp else door.LevelId
        lvl = doc.GetElement(lvl_id) if (lvl_id and lvl_id != DB.ElementId.InvalidElementId) else None
        if lvl is None and isinstance(door, DB.FamilyInstance) and door.Host is not None:
            if door.Host.LevelId != DB.ElementId.InvalidElementId:
                lvl = doc.GetElement(door.Host.LevelId)

        if not isinstance(lvl, DB.Level):
            records.append({
                "el": door, "id": did, "label": label, "level_name": u"-",
                "bottom_ft": 0.0, "top_ft": 0.0, "in_group": in_grp,
                "lock_owner": lock_owner, "valid": False, "needs_update": False,
                "writes": [], "status": u"Missing Host Level",
            })
            continue

        lvl_name = core.get_element_name(lvl, u"Level")
        sill_ft, ht_ft, src = _resolve_door_sill_and_height(doc, door, use_bbox_fallback)
        if ht_ft is None:
            records.append({
                "el": door, "id": did, "label": label, "level_name": lvl_name,
                "bottom_ft": 0.0, "top_ft": 0.0, "in_group": in_grp,
                "lock_owner": lock_owner, "valid": False, "needs_update": False,
                "writes": [], "status": src,
            })
            continue

        base_int_ft = float(lvl.Elevation)
        if src == u"3D BBox":
            bb = door.get_BoundingBox(None)
            bot_int_ft = float(bb.Min.Z)
            top_int_ft = float(bb.Max.Z)
        else:
            bot_int_ft = base_int_ft + float(sill_ft)
            top_int_ft = bot_int_ft + float(ht_ft)

        base_dat_ft = core.apply_datum_offset(base_int_ft, lvl, datum_mode, survey_off)
        bot_dat_ft = core.apply_datum_offset(bot_int_ft, lvl, datum_mode, survey_off)
        top_dat_ft = core.apply_datum_offset(top_int_ft, lvl, datum_mode, survey_off)
        base_txt = core.format_base_text(lvl_name, base_dat_ft, base_fmt)

        writes = core.build_writes_for_element(
            door, param_map, base_dat_ft, base_txt, bot_dat_ft, top_dat_ft
        )

        all_ok = bool(writes) and all(
            core.is_param_value_current(door.LookupParameter(w["name"]), w["val_ft"], w.get("text"))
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
            "el": door, "id": did, "label": label, "level_name": lvl_name,
            "bottom_ft": bot_dat_ft, "top_ft": top_dat_ft, "in_group": in_grp,
            "lock_owner": lock_owner, "valid": True,
            "needs_update": (not all_ok) and (not lock_owner) and (not in_grp),
            "writes": writes, "status": st_txt,
        })

    return records


if __name__ == "__main__":
    core.run_calculator_workflow(
        tool_key="DoorsCal",
        tool_title="Door Top Cal",
        tool_subtitle="Updates Base_Level, Bottom of Door & Top of Door (100% Model Group Safe)",
        target_bics=[DB.BuiltInCategory.OST_Doors],
        default_params=DEFAULT_PARAMS,
        analyzer_fn=analyze_doors,
        extra_opt_label=u"Curtain Wall Door 3D BoundingBox Fallback",
        script_dir=os.path.dirname(__file__),
        tag_cfg=DOOR_TAG_CFG,
    )