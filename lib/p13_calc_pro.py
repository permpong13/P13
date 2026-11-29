# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except,too-many-lines,too-many-arguments
"""P13 Calculation Pro Shared Engine (Exact Legacy Parameter & Tag Sync Edition).

Provides:
- Triple-Shield Model Group Protection (100% Zero Ungroup Prompts)
- Exact P13 Tag Family Loader, Preferred Type Selector & SharedParameter GUID Sync
- Backward-Compatible Config Keys ('DoorsCal', 'WallCal')
- Multi-Category Safe Parameter Re-Binding (Preserves Shared 'Level_Bottom_of_Column')
- Unified WPF Preview Dashboard + 1-Click Shift+Click Silent Execution + Detailed Output Report
"""
from __future__ import print_function

import os
import sys
import tempfile

import clr
clr.AddReference("System")
clr.AddReference("System.Data")
clr.AddReference("System.Xml")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

import System
from System.Collections.Generic import List
from System.Data import DataTable
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Markup import XamlReader

from pyrevit import revit, DB, script, forms, EXEC_PARAMS

try:
    from pyrevit import HOST_APP
except Exception:
    HOST_APP = None

PY2 = sys.version_info[0] < 3
TEXT_TYPE = unicode if PY2 else str  # noqa: F821

METERS_PER_FOOT = 0.3048
MAX_PREVIEW_ROWS = 2500
NONE_OPTION = u"<None / Skip>"


# ==============================================================================
# 1. CROSS-VERSION HELPERS (REVIT 2024 .NET 4.8 & REVIT 2025-2026+ .NET 8)
# ==============================================================================
def to_text(val):
    if val is None:
        return u""
    if isinstance(val, TEXT_TYPE):
        return val
    try:
        return val.decode("utf-8")
    except Exception:
        return TEXT_TYPE(val)


def eid_val(element_id):
    if element_id is None:
        return -1
    if hasattr(element_id, "Value"):
        return int(element_id.Value)
    return int(element_id.IntegerValue)


def make_eid(int_val):
    try:
        return DB.ElementId(System.Int64(int_val))
    except Exception:
        return DB.ElementId(int(int_val))


def norm_alnum(val):
    return u"".join(ch for ch in to_text(val).lower() if ch.isalnum())


def get_element_name(element, fallback=u"Unnamed"):
    if element is None:
        return to_text(fallback)
    try:
        val = DB.Element.Name.__get__(element)
        if val:
            return to_text(val)
    except Exception:
        pass
    try:
        if hasattr(element, "Name") and element.Name:
            return to_text(element.Name)
    except Exception:
        pass
    try:
        val = DB.Element.Name.GetValue(element)
        if val:
            return to_text(val)
    except Exception:
        pass
    for bip in (
        DB.BuiltInParameter.SYMBOL_NAME_PARAM,
        DB.BuiltInParameter.ALL_MODEL_TYPE_NAME,
        DB.BuiltInParameter.DATUM_TEXT,
    ):
        try:
            p = element.get_Parameter(bip)
            if p and p.HasValue and p.AsString():
                return to_text(p.AsString())
        except Exception:
            pass
    return to_text(fallback)


def get_family_and_type_label(document, element):
    try:
        tid = element.GetTypeId()
        etype = document.GetElement(tid) if (tid and tid != DB.ElementId.InvalidElementId) else None
        if etype is not None:
            t_name = get_element_name(etype, u"Type")
            f_name = u""
            if hasattr(etype, "FamilyName") and etype.FamilyName:
                f_name = to_text(etype.FamilyName)
            else:
                p_fam = etype.get_Parameter(DB.BuiltInParameter.ALL_MODEL_FAMILY_NAME)
                if p_fam and p_fam.HasValue and p_fam.AsString():
                    f_name = to_text(p_fam.AsString())
            if f_name:
                return u"{} : {}".format(f_name, t_name)
            return t_name
    except Exception:
        pass
    return get_element_name(element, str(eid_val(element.Id)))


def is_element_in_group(element):
    try:
        gid = getattr(element, "GroupId", DB.ElementId.InvalidElementId)
        return bool(gid and gid != DB.ElementId.InvalidElementId)
    except Exception:
        return False


def is_demolished(element):
    try:
        dem_id = getattr(element, "DemolishedPhaseId", DB.ElementId.InvalidElementId)
        return bool(dem_id and dem_id != DB.ElementId.InvalidElementId)
    except Exception:
        return False


def get_worksharing_lock_owner(document, element_id):
    if not document.IsWorkshared:
        return u""
    try:
        status = DB.WorksharingUtils.GetCheckoutStatus(document, element_id)
        if status == DB.CheckoutStatus.OwnedByOtherUser:
            info = DB.WorksharingUtils.GetWorksharingTooltipInfo(document, element_id)
            return to_text(info.Owner or u"Other User")
    except Exception:
        pass
    return u""


def get_survey_offset_ft(document):
    try:
        pos = document.ActiveProjectLocation.GetProjectPosition(DB.XYZ.Zero)
        if pos:
            return float(pos.Elevation)
    except Exception:
        pass
    return 0.0


def apply_datum_offset(internal_elev_ft, lvl_ref, datum_mode, survey_offset_ft):
    if datum_mode == "SURVEY":
        return float(internal_elev_ft) + survey_offset_ft
    if datum_mode == "INTERNAL":
        return float(internal_elev_ft)
    if lvl_ref is not None:
        try:
            proj_delta = float(lvl_ref.ProjectElevation) - float(lvl_ref.Elevation)
            return float(internal_elev_ft) + proj_delta
        except Exception:
            pass
    return float(internal_elev_ft)


class AntiUngroupFailuresPreprocessor(DB.IFailuresPreprocessor):
    """Shield 3: Suppress harmless warnings and cleanly roll back any Error
    so Revit NEVER displays a modal 'Ungroup' error prompt."""
    __namespace__ = "P13CalcSuiteProV3"

    def PreprocessFailures(self, failuresAccessor):
        try:
            for msg in failuresAccessor.GetFailureMessages():
                sev = msg.GetSeverity()
                if sev == DB.FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(msg)
                elif sev == DB.FailureSeverity.Error:
                    return DB.FailureProcessingResult.ProceedWithRollBack
        except Exception:
            pass
        return DB.FailureProcessingResult.Continue


# ==============================================================================
# 2. P13 TAG FAMILY LOADER & SHARED PARAMETER GUID EXTRACTOR
# ==============================================================================
def _find_matching_tag_family(document, tag_bic, tag_file_name, tag_family_name=None):
    if not tag_bic or not tag_file_name:
        return None
    cat_id = DB.ElementId(tag_bic)
    target_norm = norm_alnum(tag_family_name or os.path.splitext(tag_file_name)[0])

    for fam in DB.FilteredElementCollector(document).OfClass(DB.Family):
        try:
            fcat = fam.FamilyCategory
            if not fcat or eid_val(fcat.Id) != eid_val(cat_id):
                continue
            fname = norm_alnum(get_element_name(fam, u""))
            if target_norm and (fname == target_norm or target_norm in fname):
                return fam
        except Exception:
            continue
    return None


def _resolve_tag_file_path(script_dir, tag_file_name, legacy_cfg_name, legacy_cfg_key, allow_picker=True):
    if not tag_file_name:
        return None
    if script_dir:
        bundled = os.path.join(script_dir, tag_file_name)
        if os.path.isfile(bundled):
            return bundled

    if legacy_cfg_name and legacy_cfg_key:
        cfg = script.get_config(legacy_cfg_name)
        saved = to_text(cfg.get_option(legacy_cfg_key, u""))
        if saved and os.path.isfile(saved):
            return saved

        if allow_picker:
            picked = forms.pick_file(
                file_ext="rfa",
                title="Select {}".format(tag_file_name),
            )
            if picked and os.path.isfile(picked):
                cfg.set_option(legacy_cfg_key, picked)
                script.save_config()
                return picked
    return None


def _find_preferred_tag_symbol(document, family, tag_bic, preferred_type_name=None):
    if family is None or not tag_bic:
        return None
    cat_id = DB.ElementId(tag_bic)
    fallback = None
    pref_norm = norm_alnum(preferred_type_name) if preferred_type_name else u""

    for sym_id in family.GetFamilySymbolIds():
        sym = document.GetElement(sym_id)
        if not sym or not sym.Category:
            continue
        if eid_val(sym.Category.Id) != eid_val(cat_id):
            continue
        if fallback is None:
            fallback = sym
        if pref_norm and norm_alnum(get_element_name(sym, u"")) == pref_norm:
            return sym
    return fallback


def ensure_tag_loaded_and_extract_guids(document, script_dir, tag_cfg, allow_picker=True):
    """Load the P13 Tag .rfa if configured, set default tag type, and extract
    SharedParameter GUIDs so project parameters match the tag 100%."""
    guid_map = {}
    tag_status = "not_configured"
    tag_symbol = None

    if not tag_cfg:
        return tag_status, None, guid_map

    tag_bic = tag_cfg.get("bic")
    tag_file = tag_cfg.get("file_name")
    tag_fam_name = tag_cfg.get("family_name")
    pref_type = tag_cfg.get("preferred_type")
    cfg_name = tag_cfg.get("config_name")
    cfg_key = tag_cfg.get("config_key")
    optional_only = bool(tag_cfg.get("optional", False))

    if not tag_bic or not tag_file:
        return tag_status, None, guid_map

    fam = _find_matching_tag_family(document, tag_bic, tag_file, tag_fam_name)

    if fam is None:
        fpath = _resolve_tag_file_path(
            script_dir,
            tag_file,
            cfg_name,
            cfg_key,
            allow_picker=(allow_picker and not optional_only),
        )
        if not fpath:
            return "missing_file", None, guid_map

        existing_ids = set(
            eid_val(f.Id) for f in DB.FilteredElementCollector(document).OfClass(DB.Family)
        )
        t_load = DB.Transaction(document, "Load {}".format(tag_file))
        t_load.Start()
        try:
            document.LoadFamily(fpath)
            t_load.Commit()
        except Exception as err:
            if t_load.HasStarted() and not t_load.HasEnded():
                t_load.RollBack()
            return "load_failed: {}".format(err), None, guid_map

        fam = _find_matching_tag_family(document, tag_bic, tag_file, tag_fam_name)
        if fam is None:
            cat_id = DB.ElementId(tag_bic)
            for cand in DB.FilteredElementCollector(document).OfClass(DB.Family):
                try:
                    if eid_val(cand.Id) not in existing_ids:
                        if cand.FamilyCategory and eid_val(cand.FamilyCategory.Id) == eid_val(cat_id):
                            fam = cand
                            break
                except Exception:
                    continue

    if fam is None:
        return "family_not_found", None, guid_map

    tag_symbol = _find_preferred_tag_symbol(document, fam, tag_bic, pref_type)
    if tag_symbol is not None:
        cat_id = DB.ElementId(tag_bic)
        try:
            cur_def = document.GetDefaultFamilyTypeId(cat_id)
            if eid_val(cur_def) == eid_val(tag_symbol.Id):
                tag_status = "already_default"
            else:
                t_def = DB.Transaction(document, "Set Default P13 Tag")
                t_def.Start()
                try:
                    document.SetDefaultFamilyTypeId(cat_id, tag_symbol.Id)
                    t_def.Commit()
                    tag_status = "set_default"
                except Exception as err:
                    if t_def.HasStarted() and not t_def.HasEnded():
                        t_def.RollBack()
                    tag_status = "default_set_failed: {}".format(err)
        except Exception as err:
            tag_status = "default_check_failed: {}".format(err)
    else:
        tag_status = "type_not_found"

    # Extract SharedParameter GUIDs directly from the loaded Tag Family in memory
    fam_doc = None
    try:
        fam_doc = document.EditFamily(fam)
        if fam_doc:
            for sp in DB.FilteredElementCollector(fam_doc).OfClass(DB.SharedParameterElement):
                try:
                    sdef = sp.GetDefinition()
                    if sdef and sdef.Name:
                        guid_map[to_text(sdef.Name)] = sp.GuidValue
                except Exception:
                    continue
    except Exception:
        pass
    finally:
        if fam_doc is not None:
            try:
                fam_doc.Close(False)
            except Exception:
                pass

    return tag_status, tag_symbol, guid_map


# ==============================================================================
# 3. PARAMETER BINDING & GROUP-SAFE VALUE WRITER
# ==============================================================================
def collect_project_param_names(document):
    names = set()
    try:
        it = document.ParameterBindings.ForwardIterator()
        it.Reset()
        while it.MoveNext():
            if it.Key and it.Key.Name:
                names.add(to_text(it.Key.Name))
    except Exception:
        pass
    return sorted(names, key=lambda s: s.lower())


def get_param_data_kind(param):
    if param is None:
        return "OTHER"
    st = param.StorageType
    if st == DB.StorageType.String:
        return "TEXT"
    if st == DB.StorageType.Integer:
        return "INTEGER"
    if st == DB.StorageType.Double:
        defn = param.Definition
        if hasattr(defn, "GetDataType"):
            try:
                if defn.GetDataType() == DB.SpecTypeId.Number:
                    return "NUMBER"
                return "LENGTH"
            except Exception:
                pass
        try:
            if defn.ParameterType == DB.ParameterType.Number:
                return "NUMBER"
        except Exception:
            pass
        return "LENGTH"
    return "OTHER"


def can_param_vary_in_group(param):
    """Shield 1: True ONLY when Revit confirms VariesAcrossGroups == True."""
    if param is None or param.IsReadOnly:
        return False
    try:
        defn = param.Definition
        if isinstance(defn, DB.InternalDefinition):
            return bool(getattr(defn, "VariesAcrossGroups", False))
    except Exception:
        pass
    return False


def _find_binding(document, param_name):
    it = document.ParameterBindings.ForwardIterator()
    it.Reset()
    while it.MoveNext():
        if it.Key and to_text(it.Key.Name) == to_text(param_name):
            return it.Key, it.Current
    return None, None


def _create_external_def(app, param_name, data_kind, forced_guid=None):
    orig_sp = u""
    try:
        orig_sp = app.SharedParametersFilename
    except Exception:
        orig_sp = u""

    # If no Tag GUID overrides it, respect definition in user's active SharedParameter file
    if forced_guid is None:
        try:
            sp_active = app.OpenSharedParameterFile()
            if sp_active:
                for grp in sp_active.Groups:
                    for dfn in grp.Definitions:
                        if to_text(dfn.Name) == to_text(param_name):
                            return dfn
        except Exception:
            pass

    temp_sp = os.path.join(tempfile.gettempdir(), "Auto_SharedParams_Revit.txt")
    with open(temp_sp, "w") as f:
        f.write("")

    ext_def = None
    try:
        app.SharedParametersFilename = temp_sp
        sp_file = app.OpenSharedParameterFile()
        if sp_file:
            grp = sp_file.Groups.get_Item("Data")
            if not grp:
                grp = sp_file.Groups.Create("Data")
            try:
                if data_kind == "TEXT":
                    spec = DB.SpecTypeId.String.Text
                elif data_kind == "NUMBER":
                    spec = DB.SpecTypeId.Number
                else:
                    spec = DB.SpecTypeId.Length
                opt = DB.ExternalDefinitionCreationOptions(param_name, spec)
            except AttributeError:
                if data_kind == "TEXT":
                    ptype = DB.ParameterType.Text
                elif data_kind == "NUMBER":
                    ptype = DB.ParameterType.Number
                else:
                    ptype = DB.ParameterType.Length
                opt = DB.ExternalDefinitionCreationOptions(param_name, ptype)

            if forced_guid is not None:
                try:
                    opt.GUID = forced_guid
                except Exception:
                    pass
            ext_def = grp.Definitions.Create(opt)
    finally:
        if orig_sp:
            try:
                app.SharedParametersFilename = orig_sp
            except Exception:
                pass
    return ext_def


def ensure_parameters_bound(document, app, param_specs, target_bics, tag_guid_map=None):
    """Ensure requested Shared Parameters exist and are bound to target_bics
    WITHOUT dropping any previously bound categories (critical for 'Level_Bottom_of_Column'
    which is shared across OST_StructuralColumns and OST_Walls)."""
    tag_guid_map = tag_guid_map or {}
    target_cats = []
    for bic in target_bics:
        try:
            cat = document.Settings.Categories.get_Item(bic)
            if cat and cat.AllowsBoundParameters:
                target_cats.append(cat)
        except Exception:
            continue

    if not target_cats:
        return {}

    param_results = {}
    t_bind = DB.Transaction(document, "Setup P13 Parameters")
    t_bind.Start()
    try:
        for pspec in param_specs:
            pname = to_text(pspec.get("name", u"")).strip()
            if not pname or pname == NONE_OPTION:
                continue
            pkind = pspec.get("kind", "LENGTH")
            want_guid = tag_guid_map.get(pname)

            existing_def, existing_bind = _find_binding(document, pname)

            if existing_def and existing_bind:
                if not isinstance(existing_bind, DB.TypeBinding):
                    # Build a fresh CategorySet preserving ALL existing bound categories
                    merged_set = app.Create.NewCategorySet()
                    it_old = existing_bind.Categories.ForwardIterator()
                    while it_old.MoveNext():
                        if it_old.Current:
                            merged_set.Insert(it_old.Current)

                    needs_reinsert = False
                    for tc in target_cats:
                        if not merged_set.Contains(tc):
                            merged_set.Insert(tc)
                            needs_reinsert = True

                    if needs_reinsert:
                        nb = app.Create.NewInstanceBinding(merged_set)
                        try:
                            document.ParameterBindings.ReInsert(existing_def, nb, DB.GroupTypeId.Data)
                        except (AttributeError, TypeError):
                            document.ParameterBindings.ReInsert(existing_def, nb)
                        param_results[pname] = "updated"
                    else:
                        param_results[pname] = "exists"
                else:
                    param_results[pname] = "exists_type"
            else:
                target_def = None
                if want_guid is not None:
                    sp_el = DB.SharedParameterElement.Lookup(document, want_guid)
                    if sp_el is not None:
                        target_def = sp_el.GetDefinition()

                if target_def is None:
                    for sp_el in DB.FilteredElementCollector(document).OfClass(DB.SharedParameterElement):
                        try:
                            sdef = sp_el.GetDefinition()
                            if sdef and to_text(sdef.Name) == pname:
                                target_def = sdef
                                break
                        except Exception:
                            continue

                if target_def is None:
                    target_def = _create_external_def(app, pname, pkind, forced_guid=want_guid)

                if target_def is not None:
                    fresh_set = app.Create.NewCategorySet()
                    for tc in target_cats:
                        fresh_set.Insert(tc)
                    nb = app.Create.NewInstanceBinding(fresh_set)
                    try:
                        document.ParameterBindings.Insert(target_def, nb, DB.GroupTypeId.Data)
                    except AttributeError:
                        document.ParameterBindings.Insert(
                            target_def, nb, DB.BuiltInParameterGroup.PG_DATA
                        )
                    param_results[pname] = "created"
                else:
                    param_results[pname] = "failed"

            # Enable SetAllowVaryBetweenGroups whenever Revit supports it (e.g. Base_Level Text)
            defn_after, _ = _find_binding(document, pname)
            if defn_after and isinstance(defn_after, DB.InternalDefinition):
                try:
                    if not defn_after.VariesAcrossGroups:
                        defn_after.SetAllowVaryBetweenGroups(document, True)
                except Exception:
                    pass

        t_bind.Commit()
    except Exception:
        if t_bind.HasStarted() and not t_bind.HasEnded():
            t_bind.RollBack()

    return param_results


def is_param_value_current(param, val_ft, text_override=None):
    if param is None or not param.HasValue:
        return False
    kind = get_param_data_kind(param)
    try:
        if kind == "TEXT":
            expected = (
                to_text(text_override)
                if text_override is not None
                else u"{:.3f}".format(val_ft * METERS_PER_FOOT)
            )
            return to_text(param.AsString()) == expected
        if kind == "NUMBER":
            return abs(param.AsDouble() - (val_ft * METERS_PER_FOOT)) < 1e-4
        if kind == "LENGTH":
            return abs(param.AsDouble() - val_ft) < 1e-4
        if kind == "INTEGER":
            return param.AsInteger() == int(round(val_ft * METERS_PER_FOOT * 1000.0))
    except Exception:
        pass
    return False


def set_param_smart(param, val_ft, text_override=None):
    if param is None or param.IsReadOnly:
        return False
    kind = get_param_data_kind(param)
    if kind == "TEXT":
        txt = (
            to_text(text_override)
            if text_override is not None
            else u"{:.3f}".format(val_ft * METERS_PER_FOOT)
        )
        return bool(param.Set(txt))
    if kind == "NUMBER":
        return bool(param.Set(float(val_ft * METERS_PER_FOOT)))
    if kind == "LENGTH":
        return bool(param.Set(float(val_ft)))
    if kind == "INTEGER":
        return bool(param.Set(int(round(val_ft * METERS_PER_FOOT * 1000.0))))
    return False


# ==============================================================================
# 4. ELEMENT COLLECTION & TRIPLE-SHIELD BATCH EXECUTOR
# ==============================================================================
def collect_elements_by_scope(document, uidoc, scope_mode, target_bics):
    bic_id_set = set(eid_val(DB.ElementId(b)) for b in target_bics)
    if scope_mode == "SELECTION" and uidoc is not None:
        out = []
        seen = set()
        for sid in uidoc.Selection.GetElementIds():
            el = document.GetElement(sid)
            if el is None:
                continue
            if isinstance(el, DB.Group):
                try:
                    for mid in el.GetMemberIds():
                        mel = document.GetElement(mid)
                        if mel and eid_val(mel.Id) not in seen:
                            if mel.Category and eid_val(mel.Category.Id) in bic_id_set:
                                if not isinstance(mel, DB.ElementType):
                                    seen.add(eid_val(mel.Id))
                                    out.append(mel)
                except Exception:
                    pass
            elif el.Category and eid_val(el.Category.Id) in bic_id_set:
                if not isinstance(el, DB.ElementType) and eid_val(el.Id) not in seen:
                    seen.add(eid_val(el.Id))
                    out.append(el)
        return out

    cat_list = List[DB.BuiltInCategory]()
    for b in target_bics:
        cat_list.Add(b)
    mc_filter = DB.ElementMulticategoryFilter(cat_list)

    if scope_mode == "VIEW" and document.ActiveView is not None:
        coll = DB.FilteredElementCollector(document, document.ActiveView.Id)
    else:
        coll = DB.FilteredElementCollector(document)
    return list(coll.WherePasses(mc_filter).WhereElementIsNotElementType().ToElements())


def build_writes_for_element(el, param_map, base_ft, base_txt, bot_ft, top_ft):
    writes = []
    p_base = to_text(param_map.get("base", u"")).strip()
    p_bot = to_text(param_map.get("bottom", u"")).strip()
    p_top = to_text(param_map.get("top", u"")).strip()

    if p_base and p_base != NONE_OPTION:
        writes.append({"name": p_base, "val_ft": base_ft, "text": base_txt})
    if p_bot and p_bot != NONE_OPTION:
        writes.append({"name": p_bot, "val_ft": bot_ft})
    if p_top and p_top != NONE_OPTION:
        writes.append({"name": p_top, "val_ft": top_ft})
    return writes


def run_triple_shield_calculation(
    document,
    app,
    tool_title,
    records,
    param_specs,
    target_bics,
    script_dir=None,
    tag_cfg=None,
    allow_tag_picker=True,
):
    """Execute Tag Setup + Parameter Binding + Ungrouped Writes + Group-Safe Varying Writes
    all inside a single atomic 1-Undo TransactionGroup."""
    stats = {
        "total": len(records),
        "updated_normal": 0,
        "updated_grouped_partial": 0,
        "unchanged": 0,
        "group_protected": 0,
        "locked_skipped": 0,
        "invalid_geom": 0,
        "cancelled": False,
        "tag_status": "not_configured",
        "tag_symbol_name": u"",
        "param_results": {},
        "warnings": [],
    }

    tg = DB.TransactionGroup(document, "P13 {}".format(tool_title))
    tg.Start()
    try:
        t_stat, t_sym, guid_map = ensure_tag_loaded_and_extract_guids(
            document, script_dir, tag_cfg, allow_picker=allow_tag_picker
        )
        stats["tag_status"] = t_stat
        if t_sym is not None:
            stats["tag_symbol_name"] = get_element_name(t_sym, u"P13 Tag")

        stats["param_results"] = ensure_parameters_bound(
            document, app, param_specs, target_bics, tag_guid_map=guid_map
        )

        ungrouped_recs = []
        grouped_recs = []
        for r in records:
            if not r["valid"]:
                stats["invalid_geom"] += 1
                if len(stats["warnings"]) < 15:
                    stats["warnings"].append(u"ID {} [{}]: {}".format(r["id"], r["label"], r["status"]))
                continue
            if r["lock_owner"]:
                stats["locked_skipped"] += 1
                continue
            if r["in_group"]:
                grouped_recs.append(r)
            else:
                ungrouped_recs.append(r)

        # Transaction A: Normal (Ungrouped) Elements
        if ungrouped_recs:
            t_norm = DB.Transaction(document, "{} - Normal Elements".format(tool_title))
            f_opt = t_norm.GetFailureHandlingOptions()
            try:
                f_opt.SetFailuresPreprocessor(AntiUngroupFailuresPreprocessor())
                t_norm.SetFailureHandlingOptions(f_opt)
            except Exception:
                pass
            t_norm.Start()

            with forms.ProgressBar(
                title="P13 {} — Updating ({{value}} of {{max_value}})".format(tool_title),
                cancellable=True,
            ) as pb:
                step = max(1, len(ungrouped_recs) // 80)
                for idx, r in enumerate(ungrouped_recs, 1):
                    if idx % step == 0 or idx == len(ungrouped_recs):
                        if pb.cancelled:
                            stats["cancelled"] = True
                            break
                        pb.update_progress(idx, len(ungrouped_recs))

                    el = r["el"]
                    wrote_any = False
                    all_current = True
                    for w in r["writes"]:
                        p = el.LookupParameter(w["name"])
                        if p is None or p.IsReadOnly:
                            all_current = False
                            continue
                        if is_param_value_current(p, w["val_ft"], w.get("text")):
                            continue
                        all_current = False
                        if set_param_smart(p, w["val_ft"], w.get("text")):
                            wrote_any = True

                    if wrote_any:
                        stats["updated_normal"] += 1
                    elif all_current:
                        stats["unchanged"] += 1

            if stats["cancelled"]:
                t_norm.RollBack()
                tg.RollBack()
                return stats
            t_norm.Commit()

        # Transaction B (Shield 1, 2 & 3): Grouped Elements — ONLY write VaryAcrossGroups params!
        if grouped_recs and not stats["cancelled"]:
            t_grp = DB.Transaction(document, "{} - Group-Safe Vary Params".format(tool_title))
            fg_opt = t_grp.GetFailureHandlingOptions()
            try:
                fg_opt.SetFailuresPreprocessor(AntiUngroupFailuresPreprocessor())
                fg_opt.SetClearAfterRollback(True)
                t_grp.SetFailureHandlingOptions(fg_opt)
            except Exception:
                pass
            t_grp.Start()

            grp_touched = 0
            grp_skipped_len = 0

            for r in grouped_recs:
                el = r["el"]
                wrote_safe = False
                blocked_len = False
                for w in r["writes"]:
                    p = el.LookupParameter(w["name"])
                    if p is None or p.IsReadOnly:
                        continue
                    if is_param_value_current(p, w["val_ft"], w.get("text")):
                        continue
                    # SHIELD 1: NEVER call Set() on Length / non-varying parameters inside a Group!
                    if not can_param_vary_in_group(p):
                        blocked_len = True
                        continue
                    try:
                        if set_param_smart(p, w["val_ft"], w.get("text")):
                            wrote_safe = True
                    except Exception:
                        blocked_len = True

                if wrote_safe:
                    grp_touched += 1
                if blocked_len:
                    grp_skipped_len += 1

            if grp_touched > 0:
                res_status = t_grp.Commit()
                if res_status == DB.TransactionStatus.Committed:
                    stats["updated_grouped_partial"] += grp_touched
                else:
                    stats["group_protected"] += len(grouped_recs)
            else:
                t_grp.RollBack()

            stats["group_protected"] += grp_skipped_len

        tg.Assimilate()
        return stats
    except Exception:
        if tg.HasStarted():
            tg.RollBack()
        raise


def print_execution_report(tool_title, param_map, stats):
    """Print concise summary only when warnings or grouped protections exist, else toast."""
    msg = (
        u"Updated: {}  |  Up-to-Date: {}  |  Group-Safe (Base_Level): {}  |  Group-Protected Skips: {}"
        .format(
            stats["updated_normal"],
            stats["unchanged"],
            stats["updated_grouped_partial"],
            stats["group_protected"],
        )
    )
    forms.toast(msg, title=u"P13 {} Complete".format(tool_title))

    if stats["warnings"]:
        out = script.get_output()
        out.print_md(u"### P13 {} — Diagnostic Warnings".format(tool_title))
        out.print_md(
            u"- Target Parameters: `{}`, `{}`, `{}`".format(
                param_map.get("base"), param_map.get("bottom"), param_map.get("top")
            )
        )
        for w in stats["warnings"]:
            out.print_md(u"- " + w)


# ==============================================================================
# 5. UNIFIED PRO WPF PREVIEW DASHBOARD (WITH EDITABLE PARAMETER MAPPING)
# ==============================================================================
SUITE_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="P13 Elevation Calculator — Pro Edition"
        Width="1060" Height="700" MinWidth="900" MinHeight="580"
        WindowStartupLocation="CenterScreen"
        Background="#F3F4F6" FontFamily="Segoe UI" FontSize="12"
        UseLayoutRounding="True" SnapsToDevicePixels="True">
    <Grid>
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <!-- HEADER -->
        <Border Grid.Row="0" Background="#1F252D" Padding="18,12">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>
                <StackPanel>
                    <TextBlock Name="lbl_title" Text="P13 Elevation Calculator"
                               FontSize="16" FontWeight="SemiBold" Foreground="#FFFFFF"/>
                    <TextBlock Name="lbl_subtitle" Text="100% Model Group Safe | Atomic 1-Undo TransactionGroup"
                               FontSize="11.5" Foreground="#9CA3AF" Margin="0,2,0,0"/>
                </StackPanel>
                <Border Grid.Column="1" Background="#14532D" BorderBrush="#22C55E"
                        BorderThickness="1" CornerRadius="4" Padding="10,5" VerticalAlignment="Center">
                    <TextBlock Text="GROUP SHIELD: ACTIVE" Foreground="#DCFCE7" FontSize="11" FontWeight="SemiBold"/>
                </Border>
            </Grid>
        </Border>

        <!-- ROW 1: SCOPE, DATUM & OPTIONS -->
        <Border Grid.Row="1" Background="#FFFFFF" BorderBrush="#E5E7EB" BorderThickness="0,0,0,1" Padding="16,10">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="185"/>
                    <ColumnDefinition Width="195"/>
                    <ColumnDefinition Width="185"/>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="220"/>
                </Grid.ColumnDefinitions>

                <StackPanel Grid.Column="0" Margin="0,0,12,0">
                    <TextBlock Text="Target Scope:" FontSize="11" FontWeight="SemiBold" Foreground="#374151" Margin="0,0,0,3"/>
                    <ComboBox Name="cb_scope" Height="26"/>
                </StackPanel>

                <StackPanel Grid.Column="1" Margin="0,0,12,0">
                    <TextBlock Text="Elevation Datum:" FontSize="11" FontWeight="SemiBold" Foreground="#374151" Margin="0,0,0,3"/>
                    <ComboBox Name="cb_datum" Height="26"/>
                </StackPanel>

                <StackPanel Grid.Column="2" Margin="0,0,12,0">
                    <TextBlock Text="Base_Level Format:" FontSize="11" FontWeight="SemiBold" Foreground="#374151" Margin="0,0,0,3"/>
                    <ComboBox Name="cb_base_fmt" Height="26"/>
                </StackPanel>

                <StackPanel Grid.Column="3" VerticalAlignment="Bottom" Margin="0,0,12,3">
                    <CheckBox Name="chk_extra_opt" Content="Enable Fallback" IsChecked="True"/>
                </StackPanel>

                <StackPanel Grid.Column="4">
                    <TextBlock Text="Quick Search / Filter:" FontSize="11" FontWeight="SemiBold" Foreground="#374151" Margin="0,0,0,3"/>
                    <TextBox Name="txt_search" Height="26" VerticalContentAlignment="Center" Padding="6,0" BorderBrush="#CBD5E1"/>
                </StackPanel>
            </Grid>
        </Border>

        <!-- ROW 2: SHARED PARAMETER NAMES (LOCKED TO ORIGINAL DEFAULTS, EDITABLE IF NEEDED) -->
        <Border Grid.Row="2" Background="#F8FAFC" BorderBrush="#D0D7DE" BorderThickness="0,0,0,1" Padding="16,9">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>

                <StackPanel Grid.Column="0" Margin="0,0,12,0">
                    <TextBlock Text="Base Level Param (Text - Group Safe):" FontSize="11" FontWeight="SemiBold" Foreground="#1E293B" Margin="0,0,0,3"/>
                    <ComboBox Name="cb_param_base" IsEditable="True" Height="25"/>
                </StackPanel>

                <StackPanel Grid.Column="1" Margin="0,0,12,0">
                    <TextBlock Text="Bottom Elevation Param (Length):" FontSize="11" FontWeight="SemiBold" Foreground="#1E293B" Margin="0,0,0,3"/>
                    <ComboBox Name="cb_param_bot" IsEditable="True" Height="25"/>
                </StackPanel>

                <StackPanel Grid.Column="2" Margin="0,0,12,0">
                    <TextBlock Text="Top Elevation Param (Length):" FontSize="11" FontWeight="SemiBold" Foreground="#1E293B" Margin="0,0,0,3"/>
                    <ComboBox Name="cb_param_top" IsEditable="True" Height="25"/>
                </StackPanel>

                <StackPanel Grid.Column="3" Orientation="Horizontal" VerticalAlignment="Bottom">
                    <Button Name="btn_apply_params" Content="Re-Check" Padding="10,0" Height="25"
                            Background="#FFFFFF" BorderBrush="#CBD5E1" Margin="0,0,6,0"/>
                    <Button Name="btn_reset_params" Content="Original P13 Names" Padding="10,0" Height="25"
                            Background="#FFFFFF" BorderBrush="#CBD5E1"/>
                </StackPanel>
            </Grid>
        </Border>

        <!-- ROW 3: PREVIEW GRID -->
        <Border Grid.Row="3" Margin="14,10,14,10" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="1" CornerRadius="4">
            <Grid>
                <Grid.RowDefinitions>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="*"/>
                </Grid.RowDefinitions>

                <Border Grid.Row="0" Background="#F8FAFC" BorderBrush="#E2E8F0" BorderThickness="0,0,0,1" Padding="12,7">
                    <Grid>
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="*"/>
                            <ColumnDefinition Width="Auto"/>
                        </Grid.ColumnDefinitions>
                        <TextBlock Name="lbl_summary" Text="Analyzing elements..." FontWeight="SemiBold" Foreground="#1E293B" VerticalAlignment="Center"/>
                        <StackPanel Grid.Column="1" Orientation="Horizontal">
                            <CheckBox Name="chk_pending_only" Content="Pending / Grouped Only" Margin="0,0,14,0" VerticalAlignment="Center"/>
                            <Button Name="btn_zoom" Content="Zoom to Selected" Padding="10,2" Height="24" Background="#FFFFFF" BorderBrush="#CBD5E1"/>
                        </StackPanel>
                    </Grid>
                </Border>

                <DataGrid Name="dg_preview" Grid.Row="1"
                          AutoGenerateColumns="False" IsReadOnly="True"
                          CanUserAddRows="False" CanUserDeleteRows="False"
                          SelectionMode="Single" GridLinesVisibility="Horizontal"
                          HorizontalGridLinesBrush="#F1F5F9" RowHeight="25"
                          AlternatingRowBackground="#FAFBFD" BorderThickness="0"
                          HeadersVisibility="Column">
                    <DataGrid.Columns>
                        <DataGridTextColumn Header="ID" Binding="{Binding [ID]}" Width="75"/>
                        <DataGridTextColumn Header="Family : Type" Binding="{Binding [FamilyType]}" Width="225"/>
                        <DataGridTextColumn Header="Host Level" Binding="{Binding [BaseLevel]}" Width="120"/>
                        <DataGridTextColumn Header="Bottom (m)" Binding="{Binding [BottomM]}" Width="90"/>
                        <DataGridTextColumn Header="Top (m)" Binding="{Binding [TopM]}" Width="90"/>
                        <DataGridTextColumn Header="Span / Ht (m)" Binding="{Binding [HeightM]}" Width="95"/>
                        <DataGridTextColumn Header="Group?" Binding="{Binding [GroupFlag]}" Width="65"/>
                        <DataGridTextColumn Header="QA / Status" Binding="{Binding [Status]}" Width="*"/>
                    </DataGrid.Columns>
                </DataGrid>
            </Grid>
        </Border>

        <!-- ROW 4: FOOTER -->
        <Border Grid.Row="4" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="0,1,0,0" Padding="16,10">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>
                <TextBlock Name="lbl_params_footer"
                           Text="Target Parameters: -"
                           Foreground="#64748B" FontSize="11" VerticalAlignment="Center"/>
                <StackPanel Grid.Column="1" Orientation="Horizontal">
                    <Button Name="btn_run" Content="Update Parameters Safely" Width="200" Height="30"
                            Background="#006CBE" Foreground="#FFFFFF" BorderBrush="#005A9E"
                            FontWeight="SemiBold" Margin="0,0,8,0" IsDefault="True"/>
                    <Button Name="btn_close" Content="Cancel" Width="85" Height="30"
                            Background="#FFFFFF" BorderBrush="#CBD5E1" IsCancel="True"/>
                </StackPanel>
            </Grid>
        </Border>
    </Grid>
</Window>
"""

SCOPE_ITEMS = [
    ("ALL", "Entire Model"),
    ("VIEW", "Active View Only"),
    ("SELECTION", "Current Selection"),
]

DATUM_ITEMS = [
    ("PROJECT", "Project Elevation"),
    ("SURVEY", "Survey / Shared (MSL)"),
    ("INTERNAL", "Internal Origin"),
]

BASE_FMT_ITEMS = [
    ("METERS_3DEC", "0.000 (e.g. 4.650)"),
    ("SIGNED_M", "+0.000 (e.g. +4.650)"),
    ("LEVEL_NAME", "Level Name (e.g. L1)"),
]


def format_base_text(level_name, elev_ft, fmt_code):
    elev_m = elev_ft * METERS_PER_FOOT
    if fmt_code == "SIGNED_M":
        return u"{:+.3f}".format(elev_m)
    if fmt_code == "LEVEL_NAME":
        return to_text(level_name)
    return u"{:.3f}".format(elev_m)


def _safe_row_id(row_view):
    try:
        return int(row_view.Row["ID"])
    except Exception:
        return int(row_view["ID"])


def _populate_editable_combo(cb, active_text, preferred_list, project_params):
    cb.Items.Clear()
    seen = set()
    for item in [active_text] + list(preferred_list) + list(project_params) + [NONE_OPTION]:
        txt = to_text(item).strip()
        if txt and txt not in seen:
            seen.add(txt)
            cb.Items.Add(txt)
    cb.Text = to_text(active_text)


def run_calculator_workflow(
    tool_key,
    tool_title,
    tool_subtitle,
    target_bics,
    default_params,
    analyzer_fn,
    extra_opt_label=u"Enable 3D BoundingBox Fallback",
    script_dir=None,
    tag_cfg=None,
):
    """Unified entry point for Door Top Cal, Wall Top Cal, and Columns Cal."""
    document = revit.doc
    uidoc = revit.uidoc
    if document is None or document.IsFamilyDocument:
        forms.alert(
            "Please open a Revit Project (.rvt) before running {}.".format(tool_title),
            title=tool_title,
        )
        return

    app = document.Application
    cfg = script.get_config("P13_CalcPro_" + tool_key)

    orig_base = to_text(default_params["base"])
    orig_bot = to_text(default_params["bottom"])
    orig_top = to_text(default_params["top"])

    saved_base = to_text(cfg.get_option("param_base", orig_base)) or orig_base
    saved_bot = to_text(cfg.get_option("param_bottom", orig_bot)) or orig_bot
    saved_top = to_text(cfg.get_option("param_top", orig_top)) or orig_top

    has_sel = False
    if uidoc is not None:
        try:
            has_sel = len(uidoc.Selection.GetElementIds()) > 0
        except Exception:
            has_sel = False

    saved_scope = "SELECTION" if has_sel else to_text(cfg.get_option("scope", "ALL"))
    saved_datum = to_text(cfg.get_option("datum", "PROJECT"))
    saved_fmt = to_text(cfg.get_option("base_fmt", "METERS_3DEC"))
    saved_extra = bool(cfg.get_option("extra_opt", True))

    is_shift = bool(getattr(EXEC_PARAMS, "config_mode", False)) or bool(globals().get("__shiftclick__", False))

    if is_shift:
        pmap = {"base": saved_base, "bottom": saved_bot, "top": saved_top}
        pspecs = [
            {"name": saved_base, "kind": "TEXT"},
            {"name": saved_bot, "kind": "LENGTH"},
            {"name": saved_top, "kind": "LENGTH"},
        ]
        bics_active = list(target_bics)
        if tool_key == "ColumnsCal" and saved_extra:
            bics_active.append(DB.BuiltInCategory.OST_Columns)

        raw_els = collect_elements_by_scope(document, uidoc, saved_scope, bics_active)
        if not raw_els:
            forms.alert("No matching elements found in scope.", title=tool_title)
            return
        recs = analyzer_fn(document, raw_els, saved_datum, saved_fmt, saved_extra, pmap)
        stats = run_triple_shield_calculation(
            document, app, tool_title, recs, pspecs, bics_active,
            script_dir=script_dir, tag_cfg=tag_cfg, allow_tag_picker=False,
        )
        print_execution_report(tool_title, pmap, stats)
        return

    # Interactive WPF Mode
    proj_params = collect_project_param_names(document)
    win = XamlReader.Parse(SUITE_XAML)
    win.Title = u"P13 {} — Pro Edition (Group-Safe)".format(tool_title)
    try:
        hwnd = HOST_APP.uiapp.MainWindowHandle if HOST_APP else System.IntPtr.Zero
        if hwnd != System.IntPtr.Zero:
            WindowInteropHelper(win).Owner = hwnd
    except Exception:
        pass

    win.FindName("lbl_title").Text = to_text(tool_title)
    win.FindName("lbl_subtitle").Text = to_text(tool_subtitle)

    cb_scope = win.FindName("cb_scope")
    cb_datum = win.FindName("cb_datum")
    cb_base_fmt = win.FindName("cb_base_fmt")
    chk_extra = win.FindName("chk_extra_opt")
    txt_search = win.FindName("txt_search")
    cb_p_base = win.FindName("cb_param_base")
    cb_p_bot = win.FindName("cb_param_bot")
    cb_p_top = win.FindName("cb_param_top")
    btn_apply_p = win.FindName("btn_apply_params")
    btn_reset_p = win.FindName("btn_reset_params")
    lbl_summary = win.FindName("lbl_summary")
    chk_pending = win.FindName("chk_pending_only")
    btn_zoom = win.FindName("btn_zoom")
    dg_preview = win.FindName("dg_preview")
    lbl_footer = win.FindName("lbl_params_footer")
    btn_run = win.FindName("btn_run")
    btn_close = win.FindName("btn_close")

    chk_extra.Content = to_text(extra_opt_label)
    chk_extra.IsChecked = saved_extra

    _populate_editable_combo(cb_p_base, saved_base, [orig_base, u"CNT_Base Level"], proj_params)
    _populate_editable_combo(cb_p_bot, saved_bot, [orig_bot], proj_params)
    _populate_editable_combo(cb_p_top, saved_top, [orig_top], proj_params)

    for idx, (c, l) in enumerate(SCOPE_ITEMS):
        cb_scope.Items.Add(l)
        if c == saved_scope:
            cb_scope.SelectedIndex = idx
    if cb_scope.SelectedIndex < 0:
        cb_scope.SelectedIndex = 0

    for idx, (c, l) in enumerate(DATUM_ITEMS):
        cb_datum.Items.Add(l)
        if c == saved_datum:
            cb_datum.SelectedIndex = idx
    if cb_datum.SelectedIndex < 0:
        cb_datum.SelectedIndex = 0

    for idx, (c, l) in enumerate(BASE_FMT_ITEMS):
        cb_base_fmt.Items.Add(l)
        if c == saved_fmt:
            cb_base_fmt.SelectedIndex = idx
    if cb_base_fmt.SelectedIndex < 0:
        cb_base_fmt.SelectedIndex = 0

    ui_state = {"recs": [], "dt": None, "stats": None, "pmap": {}, "bics": list(target_bics)}

    def _cur_pmap():
        return {
            "base": to_text(cb_p_base.Text).strip() or NONE_OPTION,
            "bottom": to_text(cb_p_bot.Text).strip() or NONE_OPTION,
            "top": to_text(cb_p_top.Text).strip() or NONE_OPTION,
        }

    def _filter_grid():
        dt = ui_state["dt"]
        if dt is None:
            return
        clauses = []
        q = to_text(txt_search.Text).strip().replace("'", "''")
        if q:
            clauses.append(
                u"([ID] LIKE '%{0}%' OR [FamilyType] LIKE '%{0}%' OR [BaseLevel] LIKE '%{0}%' OR [Status] LIKE '%{0}%')"
                .format(q)
            )
        if bool(chk_pending.IsChecked):
            clauses.append(u"[PendingFlag] = '1'")
        dt.DefaultView.RowFilter = u" AND ".join(clauses)

    def _refresh(*_a):
        sc = SCOPE_ITEMS[max(0, cb_scope.SelectedIndex)][0]
        dm = DATUM_ITEMS[max(0, cb_datum.SelectedIndex)][0]
        bf = BASE_FMT_ITEMS[max(0, cb_base_fmt.SelectedIndex)][0]
        ex = bool(chk_extra.IsChecked)
        pmap = _cur_pmap()
        ui_state["pmap"] = pmap

        bics_active = list(target_bics)
        if tool_key == "ColumnsCal" and ex:
            bics_active.append(DB.BuiltInCategory.OST_Columns)
        ui_state["bics"] = bics_active

        tag_note = u"Tag: {}".format(tag_cfg["file_name"]) if (tag_cfg and tag_cfg.get("file_name")) else u"No RFA Tag"
        lbl_footer.Text = u"Parameters: {} | {} | {}   ({})".format(
            pmap["base"], pmap["bottom"], pmap["top"], tag_note
        )

        raw_els = collect_elements_by_scope(document, uidoc, sc, bics_active)
        recs = analyzer_fn(document, raw_els, dm, bf, ex, pmap)
        ui_state["recs"] = recs

        dt = DataTable("CalcPreview")
        for col in ("ID", "FamilyType", "BaseLevel", "BottomM", "TopM", "HeightM", "GroupFlag", "Status", "PendingFlag"):
            dt.Columns.Add(col, System.String)

        c_pend = 0
        c_ok = 0
        c_grp = 0
        c_err = 0

        for i, r in enumerate(recs):
            if not r["valid"]:
                c_err += 1
            elif r["in_group"]:
                c_grp += 1
            elif r["needs_update"]:
                c_pend += 1
            else:
                c_ok += 1

            if i < MAX_PREVIEW_ROWS:
                row = dt.NewRow()
                row["ID"] = str(r["id"])
                row["FamilyType"] = r["label"]
                row["BaseLevel"] = r["level_name"]
                row["BottomM"] = u"{:.3f}".format(r["bottom_ft"] * METERS_PER_FOOT) if r["valid"] else u"-"
                row["TopM"] = u"{:.3f}".format(r["top_ft"] * METERS_PER_FOOT) if r["valid"] else u"-"
                row["HeightM"] = u"{:.3f}".format((r["top_ft"] - r["bottom_ft"]) * METERS_PER_FOOT) if r["valid"] else u"-"
                row["GroupFlag"] = u"Group" if r["in_group"] else u"-"
                row["Status"] = r["status"]
                row["PendingFlag"] = "1" if (r["needs_update"] or r["in_group"] or not r["valid"]) else "0"
                dt.Rows.Add(row)

        ui_state["dt"] = dt
        dg_preview.ItemsSource = dt.DefaultView
        _filter_grid()
        lbl_summary.Text = (
            u"Found: {}  |  Pending Update: {}  |  Up-to-Date: {}  |  In Groups (Protected): {}  |  Warnings: {}"
            .format(len(recs), c_pend, c_ok, c_grp, c_err)
        )
        btn_run.IsEnabled = len(recs) > 0

    def _reset_defaults(*_a):
        cb_p_base.Text = orig_base
        cb_p_bot.Text = orig_bot
        cb_p_top.Text = orig_top
        _refresh()

    def _zoom(*_a):
        sel = dg_preview.SelectedItem
        if not sel or uidoc is None:
            return
        try:
            tid = make_eid(_safe_row_id(sel))
            lst = List[DB.ElementId]()
            lst.Add(tid)
            uidoc.Selection.SetElementIds(lst)
            uidoc.ShowElements(tid)
        except Exception:
            pass

    def _execute(*_a):
        _refresh()
        sc = SCOPE_ITEMS[max(0, cb_scope.SelectedIndex)][0]
        dm = DATUM_ITEMS[max(0, cb_datum.SelectedIndex)][0]
        bf = BASE_FMT_ITEMS[max(0, cb_base_fmt.SelectedIndex)][0]
        ex = bool(chk_extra.IsChecked)
        pmap = ui_state["pmap"]

        cfg.set_option("scope", sc)
        cfg.set_option("datum", dm)
        cfg.set_option("base_fmt", bf)
        cfg.set_option("extra_opt", ex)
        cfg.set_option("param_base", pmap["base"])
        cfg.set_option("param_bottom", pmap["bottom"])
        cfg.set_option("param_top", pmap["top"])
        script.save_config()

        pspecs = [
            {"name": pmap["base"], "kind": "TEXT"},
            {"name": pmap["bottom"], "kind": "LENGTH"},
            {"name": pmap["top"], "kind": "LENGTH"},
        ]

        ui_state["stats"] = run_triple_shield_calculation(
            document, app, tool_title, ui_state["recs"], pspecs, ui_state["bics"],
            script_dir=script_dir, tag_cfg=tag_cfg, allow_tag_picker=True,
        )
        win.Close()

    cb_scope.SelectionChanged += _refresh
    cb_datum.SelectionChanged += _refresh
    cb_base_fmt.SelectionChanged += _refresh
    chk_extra.Click += _refresh
    cb_p_base.SelectionChanged += _refresh
    cb_p_bot.SelectionChanged += _refresh
    cb_p_top.SelectionChanged += _refresh
    btn_apply_p.Click += _refresh
    btn_reset_p.Click += _reset_defaults
    chk_pending.Click += lambda _s, _a: _filter_grid()
    txt_search.TextChanged += lambda _s, _a: _filter_grid()
    dg_preview.MouseDoubleClick += _zoom
    btn_zoom.Click += _zoom
    btn_run.Click += _execute
    btn_close.Click += lambda _s, _a: win.Close()

    _refresh()
    win.ShowDialog()

    stats = ui_state["stats"]
    if not stats:
        return
    if stats.get("cancelled"):
        forms.toast("Operation cancelled — changes cleanly rolled back.", title=tool_title)
        return
    print_execution_report(tool_title, ui_state["pmap"], stats)
