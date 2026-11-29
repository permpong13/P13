
# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except,too-many-lines
"""P13 Windows Elevation Calculator (Pro Edition).

Calculates and writes Base_Level, Bottom of Windows, and Top of Windows
with automatic Shared Parameter GUID synchronization for Windows_Tag_By_P13.rfa.
"""
from __future__ import print_function

__title__ = "Windows\nCal"
__author__ = "Permpong Taweekul (P13)"
__doc__ = "Calculate Top of Windows, Bottom of Windows, and Base_Level parameters."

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
FEET_PER_METER = 1.0 / METERS_PER_FOOT

WINDOW_TAG_FILE_NAME = "Windows_Tag_By_P13.rfa"
CONFIG_SECTION = "P13_WindowsCal_Pro"

PARAM_BASE = "Base_Level"
PARAM_BOTTOM = "Bottom of Windows"
PARAM_TOP = "Top of Windows"

REQUIRED_PARAMS = [
    (PARAM_BASE, "Text"),
    (PARAM_BOTTOM, "Length"),
    (PARAM_TOP, "Length"),
]


# ==============================================================================
# 1. CROSS-VERSION & SAFE HELPER FUNCTIONS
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
    """Return integer ElementId value safely across Revit 2020-2026+."""
    if element_id is None:
        return -1
    if hasattr(element_id, "Value"):
        return int(element_id.Value)
    return int(element_id.IntegerValue)


def make_eid(int_val):
    """Create ElementId from integer across Revit 2020-2026+."""
    try:
        return DB.ElementId(System.Int64(int_val))
    except Exception:
        return DB.ElementId(int(int_val))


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


def normalize_token(value):
    if not value:
        return u""
    return u"".join(ch for ch in to_text(value).lower() if ch.isalnum())


def is_element_in_group(element):
    try:
        gid = getattr(element, "GroupId", DB.ElementId.InvalidElementId)
        return bool(gid and gid != DB.ElementId.InvalidElementId)
    except Exception:
        return False


def get_worksharing_lock_owner(document, element_id):
    """Return owner username if element is checked out by another user."""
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


class SilentGroupFailuresPreprocessor(DB.IFailuresPreprocessor):
    """Suppress warnings and cleanly roll back disallowed group edits without modal dialogs."""
    __namespace__ = "P13WindowsCalPro"

    def PreprocessFailures(self, failuresAccessor):
        try:
            msgs = failuresAccessor.GetFailureMessages()
            for msg in msgs:
                sev = msg.GetSeverity()
                if sev == DB.FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(msg)
                elif sev == DB.FailureSeverity.Error:
                    return DB.FailureProcessingResult.ProceedWithRollBack
        except Exception:
            pass
        return DB.FailureProcessingResult.Continue


# ==============================================================================
# 2. P13 WINDOW TAG LOADER & SHARED PARAMETER GUID EXTRACTOR
# ==============================================================================
def is_p13_window_tag_family(family):
    if not family:
        return False
    try:
        cat = family.FamilyCategory
        cat_id = DB.ElementId(DB.BuiltInCategory.OST_WindowTags)
        if not cat or eid_val(cat.Id) != eid_val(cat_id):
            return False
    except Exception:
        return False

    fam_norm = normalize_token(get_element_name(family, u""))
    target_norm = normalize_token(os.path.splitext(WINDOW_TAG_FILE_NAME)[0])
    return bool(
        (target_norm and target_norm in fam_norm)
        or ("window" in fam_norm and "tag" in fam_norm and "p13" in fam_norm)
    )


def find_p13_window_tag_family(document):
    for fam in DB.FilteredElementCollector(document).OfClass(DB.Family):
        if is_p13_window_tag_family(fam):
            return fam
    return None


def find_window_tag_symbol(document, family):
    if not family:
        return None
    cat_id = DB.ElementId(DB.BuiltInCategory.OST_WindowTags)
    for sym_id in family.GetFamilySymbolIds():
        sym = document.GetElement(sym_id)
        try:
            if sym and sym.Category and eid_val(sym.Category.Id) == eid_val(cat_id):
                return sym
        except Exception:
            continue
    return None


def resolve_bundled_tag_path(prompt_if_missing=False):
    bundled = os.path.join(os.path.dirname(os.path.abspath(__file__)), WINDOW_TAG_FILE_NAME)
    if os.path.isfile(bundled):
        return bundled

    cfg = script.get_config(CONFIG_SECTION)
    saved = to_text(cfg.get_option("window_tag_family_path", u""))
    if saved and os.path.isfile(saved):
        return saved

    if prompt_if_missing:
        picked = forms.pick_file(
            file_ext="rfa",
            title="Select {}".format(WINDOW_TAG_FILE_NAME)
        )
        if picked and os.path.isfile(picked):
            cfg.set_option("window_tag_family_path", picked)
            script.save_config()
            return picked
    return None


def extract_tag_shared_param_guids(document, tag_family):
    """Extract {param_name: System.Guid} directly from the loaded Window Tag family!
    Must be called when document.IsModifiable is False."""
    guid_map = {}
    if not tag_family or document.IsModifiable:
        return guid_map

    fam_doc = None
    try:
        fam_doc = document.EditFamily(tag_family)
        if fam_doc:
            sp_elements = (
                DB.FilteredElementCollector(fam_doc)
                .OfClass(DB.SharedParameterElement)
                .ToElements()
            )
            for sp_el in sp_elements:
                try:
                    sp_def = sp_el.GetDefinition()
                    if sp_def and sp_def.Name:
                        guid_map[to_text(sp_def.Name)] = sp_el.GuidValue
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
    return guid_map


def ensure_tag_loaded_and_guids(document, set_as_default=True, prompt_file=False):
    """Ensure P13 Window Tag is loaded, optionally set as default, and return (status_msg, symbol, guid_map)."""
    family = find_p13_window_tag_family(document)
    loaded_now = False

    if not family:
        tag_path = resolve_bundled_tag_path(prompt_if_missing=prompt_file)
        if tag_path:
            before_ids = set(
                eid_val(f.Id) for f in DB.FilteredElementCollector(document).OfClass(DB.Family)
            )
            t_load = DB.Transaction(document, "Load P13 Window Tag")
            t_load.Start()
            try:
                document.LoadFamily(tag_path)
                t_load.Commit()
                loaded_now = True
            except Exception as exc:
                if t_load.HasStarted() and not t_load.HasEnded():
                    t_load.RollBack()
                return u"Tag load failed ({})".format(to_text(exc)), None, {}

            family = find_p13_window_tag_family(document)
            if not family:
                cat_id = DB.ElementId(DB.BuiltInCategory.OST_WindowTags)
                for cand in DB.FilteredElementCollector(document).OfClass(DB.Family):
                    if eid_val(cand.Id) not in before_ids:
                        if cand.FamilyCategory and eid_val(cand.FamilyCategory.Id) == eid_val(cat_id):
                            family = cand
                            break

    if not family:
        return u"Tag RFA not found (using project parameters)", None, {}

    # Extract exact Shared Parameter GUIDs while no Transaction is open
    guid_map = extract_tag_shared_param_guids(document, family)
    symbol = find_window_tag_symbol(document, family)
    if not symbol:
        return u"Tag loaded (no symbol found)", None, guid_map

    cat_id = DB.ElementId(DB.BuiltInCategory.OST_WindowTags)
    is_already_def = False
    try:
        cur_def_id = document.GetDefaultFamilyTypeId(cat_id)
        is_already_def = (eid_val(cur_def_id) == eid_val(symbol.Id))
    except Exception:
        pass

    if set_as_default and not is_already_def:
        t_def = DB.Transaction(document, "Set Default Window Tag")
        t_def.Start()
        try:
            document.SetDefaultFamilyTypeId(cat_id, symbol.Id)
            t_def.Commit()
            is_already_def = True
        except Exception:
            if t_def.HasStarted() and not t_def.HasEnded():
                t_def.RollBack()

    sym_name = get_element_name(symbol, u"P13 Window Tag")
    guid_note = u", {} GUIDs synced".format(len(guid_map)) if guid_map else u""
    if loaded_now and is_already_def:
        status_txt = u"Loaded '{}' & set as default{}".format(sym_name, guid_note)
    elif is_already_def:
        status_txt = u"'{}' ready (Default{})".format(sym_name, guid_note)
    else:
        status_txt = u"'{}' loaded{}".format(sym_name, guid_note)
    return status_txt, symbol, guid_map


# ==============================================================================
# 3. SHARED PARAMETER BINDING ENGINE (WITH EXACT TAG GUID MATCHING)
# ==============================================================================
def find_existing_binding(document, param_name):
    it = document.ParameterBindings.ForwardIterator()
    it.Reset()
    while it.MoveNext():
        defn = it.Key
        if defn and to_text(defn.Name) == to_text(param_name):
            return defn, it.Current
    return None, None


def get_definition_guid(document, definition):
    """Return System.Guid if definition belongs to a SharedParameterElement, else None."""
    try:
        if hasattr(definition, "Id"):
            el = document.GetElement(definition.Id)
            if isinstance(el, DB.SharedParameterElement):
                return el.GuidValue
    except Exception:
        pass
    return None


def create_external_def_with_guid(app, param_name, param_type, target_guid=None):
    """Create ExternalDefinition in a clean temporary shared parameter file,
    honoring target_guid if supplied so Tag labels match 100%."""
    orig_sp = u""
    try:
        orig_sp = app.SharedParametersFilename
    except Exception:
        orig_sp = u""

    temp_sp = os.path.join(tempfile.gettempdir(), "P13_WindowsCal_SharedParams.txt")
    # Write fresh empty UTF-8 shared parameter file so stale definitions never collide
    with open(temp_sp, "w") as f:
        f.write("")

    ext_def = None
    try:
        app.SharedParametersFilename = temp_sp
        sp_file = app.OpenSharedParameterFile()
        if sp_file:
            grp = sp_file.Groups.get_Item("P13_Data") or sp_file.Groups.Create("P13_Data")
            try:
                spec = DB.SpecTypeId.String.Text if param_type == "Text" else DB.SpecTypeId.Length
                opt = DB.ExternalDefinitionCreationOptions(param_name, spec)
            except AttributeError:
                ptype = DB.ParameterType.Text if param_type == "Text" else DB.ParameterType.Length
                opt = DB.ExternalDefinitionCreationOptions(param_name, ptype)

            if target_guid is not None:
                opt.GUID = target_guid
            ext_def = grp.Definitions.Create(opt)
    finally:
        if orig_sp:
            try:
                app.SharedParametersFilename = orig_sp
            except Exception:
                pass
    return ext_def


def ensure_window_parameters_bound(document, app, guid_map, repair_mismatched_guid=True):
    """Bind Base_Level, Bottom of Windows, and Top of Windows to OST_Windows,
    matching Tag GUIDs and enabling VaryBetweenGroups on Text parameters."""
    win_cat = document.Settings.Categories.get_Item(DB.BuiltInCategory.OST_Windows)
    if not win_cat or not win_cat.AllowsBoundParameters:
        return False, u"OST_Windows category cannot bind parameters."

    results = []
    t_bind = DB.Transaction(document, "Prepare P13 Window Parameters")
    t_bind.Start()
    try:
        for p_name, p_type in REQUIRED_PARAMS:
            expected_guid = guid_map.get(p_name)
            existing_def, existing_binding = find_existing_binding(document, p_name)

            # Check if existing parameter has a mismatched GUID (causes '?' in tag!)
            if existing_def and expected_guid is not None and repair_mismatched_guid:
                cur_guid = get_definition_guid(document, existing_def)
                if cur_guid != expected_guid:
                    # Snapshot current values on windows before re-binding with correct Tag GUID
                    saved_vals = {}
                    for w in (
                        DB.FilteredElementCollector(document)
                        .OfCategory(DB.BuiltInCategory.OST_Windows)
                        .WhereElementIsNotElementType()
                    ):
                        pw = w.LookupParameter(p_name)
                        if pw and pw.HasValue:
                            if pw.StorageType == DB.StorageType.Double:
                                saved_vals[eid_val(w.Id)] = pw.AsDouble()
                            elif pw.StorageType == DB.StorageType.String:
                                saved_vals[eid_val(w.Id)] = pw.AsString()

                    # Remove wrong-GUID parameter element / binding
                    if hasattr(existing_def, "Id") and existing_def.Id != DB.ElementId.InvalidElementId:
                        try:
                            document.Delete(existing_def.Id)
                            existing_def = None
                            existing_binding = None
                        except Exception:
                            pass

                    if existing_def is None:
                        # Create with exact Tag GUID (possibly reusing existing SharedParameterElement in doc)
                        sp_existing = DB.SharedParameterElement.Lookup(document, expected_guid)
                        target_def = (
                            sp_existing.GetDefinition()
                            if sp_existing
                            else create_external_def_with_guid(app, p_name, p_type, expected_guid)
                        )
                        if target_def:
                            cat_set = app.Create.NewCategorySet()
                            cat_set.Insert(win_cat)
                            new_bind = app.Create.NewInstanceBinding(cat_set)
                            try:
                                document.ParameterBindings.Insert(target_def, new_bind, DB.GroupTypeId.Data)
                            except AttributeError:
                                document.ParameterBindings.Insert(
                                    target_def, new_bind, DB.BuiltInParameterGroup.PG_DATA
                                )
                            # Restore snapshotted values
                            for w in (
                                DB.FilteredElementCollector(document)
                                .OfCategory(DB.BuiltInCategory.OST_Windows)
                                .WhereElementIsNotElementType()
                            ):
                                wid = eid_val(w.Id)
                                if wid in saved_vals and not is_element_in_group(w):
                                    pw = w.LookupParameter(p_name)
                                    if pw and not pw.IsReadOnly:
                                        try:
                                            pw.Set(saved_vals[wid])
                                        except Exception:
                                            pass
                            results.append(u"{}: GUID synced".format(p_name))
                            existing_def, existing_binding = find_existing_binding(document, p_name)

            if existing_def and existing_binding:
                cat_set = existing_binding.Categories
                if not cat_set.Contains(win_cat):
                    cat_set.Insert(win_cat)
                    new_bind = app.Create.NewInstanceBinding(cat_set)
                    try:
                        document.ParameterBindings.ReInsert(existing_def, new_bind, DB.GroupTypeId.Data)
                    except (AttributeError, TypeError):
                        document.ParameterBindings.ReInsert(existing_def, new_bind)
                    results.append(u"{}: category updated".format(p_name))
                else:
                    results.append(u"{}: ready".format(p_name))
            else:
                sp_existing = (
                    DB.SharedParameterElement.Lookup(document, expected_guid)
                    if expected_guid is not None
                    else None
                )
                target_def = (
                    sp_existing.GetDefinition()
                    if sp_existing
                    else create_external_def_with_guid(app, p_name, p_type, expected_guid)
                )
                if not target_def:
                    raise RuntimeError("Could not create definition for '{}'".format(p_name))

                cat_set = app.Create.NewCategorySet()
                cat_set.Insert(win_cat)
                new_bind = app.Create.NewInstanceBinding(cat_set)
                try:
                    document.ParameterBindings.Insert(target_def, new_bind, DB.GroupTypeId.Data)
                except AttributeError:
                    document.ParameterBindings.Insert(
                        target_def, new_bind, DB.BuiltInParameterGroup.PG_DATA
                    )
                results.append(u"{}: created".format(p_name))

            # Enable VaryBetweenGroups ONLY on Text parameter (Revit blocks Length VaryBetweenGroups)
            if p_type == "Text":
                defn_now, _ = find_existing_binding(document, p_name)
                if defn_now and isinstance(defn_now, DB.InternalDefinition):
                    try:
                        if not defn_now.VariesAcrossGroups:
                            defn_now.SetAllowVaryBetweenGroups(document, True)
                    except Exception:
                        pass

        t_bind.Commit()
        return True, u" | ".join(results)
    except Exception as exc:
        if t_bind.HasStarted() and not t_bind.HasEnded():
            t_bind.RollBack()
        return False, to_text(exc)


# ==============================================================================
# 4. WINDOW GEOMETRY & ELEVATION ANALYSIS ENGINE
# ==============================================================================
def get_survey_elevation_offset_ft(document):
    """Return Shared/Survey elevation at Internal Origin (in feet)."""
    try:
        pos = document.ActiveProjectLocation.GetProjectPosition(DB.XYZ.Zero)
        if pos:
            return float(pos.Elevation)
    except Exception:
        pass
    return 0.0


def resolve_window_level(document, win, all_levels_sorted):
    """Resolve host Level of a window, with fallback to LevelId or nearest Level below BBox."""
    for bip in (
        DB.BuiltInParameter.FAMILY_LEVEL_PARAM,
        DB.BuiltInParameter.SCHEDULE_LEVEL_PARAM,
    ):
        try:
            p = win.get_Parameter(bip)
            if p:
                lid = p.AsElementId()
                if lid and lid != DB.ElementId.InvalidElementId:
                    lvl = document.GetElement(lid)
                    if isinstance(lvl, DB.Level):
                        return lvl
        except Exception:
            pass

    try:
        lid = getattr(win, "LevelId", DB.ElementId.InvalidElementId)
        if lid and lid != DB.ElementId.InvalidElementId:
            lvl = document.GetElement(lid)
            if isinstance(lvl, DB.Level):
                return lvl
    except Exception:
        pass

    # Fallback for Curtain Wall Windows: find highest Level <= window BBox Min.Z
    try:
        bbox = win.get_BoundingBox(None)
        if bbox and all_levels_sorted:
            min_z = bbox.Min.Z
            best = all_levels_sorted[0]
            for lvl in all_levels_sorted:
                if lvl.Elevation <= min_z + 0.05:
                    best = lvl
            return best
    except Exception:
        pass
    return None


def resolve_sill_and_height(document, win, base_elev_internal_ft, use_bbox_fallback=True):
    """Return (sill_ft, height_ft, method_label, error_hint)."""
    win_type = document.GetElement(win.GetTypeId())

    # 1. Sill Height (Instance -> Lookup -> Type Default)
    sill_p = win.get_Parameter(DB.BuiltInParameter.INSTANCE_SILL_HEIGHT_PARAM)
    if not sill_p or not sill_p.HasValue:
        sill_p = win.LookupParameter("Sill Height")
    if (not sill_p or not sill_p.HasValue) and win_type:
        for s_name in ("Default Sill Height", "Sill Height"):
            cand = win_type.LookupParameter(s_name)
            if cand and cand.HasValue:
                sill_p = cand
                break

    has_sill = bool(sill_p and sill_p.HasValue)
    sill_ft = float(sill_p.AsDouble()) if has_sill else 0.0

    # 2. Window Height (Instance -> Type BuiltIn -> Common Names -> Heuristic Scan)
    height_p = win.get_Parameter(DB.BuiltInParameter.FAMILY_HEIGHT_PARAM)
    if not height_p or not height_p.HasValue:
        height_p = win.LookupParameter("Height")
    if (not height_p or not height_p.HasValue) and win_type:
        height_p = win_type.get_Parameter(DB.BuiltInParameter.FAMILY_HEIGHT_PARAM)
        if not height_p or not height_p.HasValue:
            for h_name in ("Height", "Rough Height", "Window Height", "Overall Height", "Frame Height"):
                cand = win_type.LookupParameter(h_name)
                if cand and cand.StorageType == DB.StorageType.Double and cand.HasValue and cand.AsDouble() > 1e-4:
                    height_p = cand
                    break

    if (not height_p or not height_p.HasValue or height_p.AsDouble() <= 1e-4) and win_type:
        for p in win_type.Parameters:
            try:
                if p.StorageType == DB.StorageType.Double and p.HasValue and p.AsDouble() > 1e-4:
                    nm = to_text(p.Definition.Name).lower()
                    if ("height" in nm or nm in ("ht", "h")) and "sill" not in nm and "head" not in nm:
                        height_p = p
                        break
            except Exception:
                continue

    if height_p and height_p.HasValue and height_p.AsDouble() > 1e-4:
        # For Curtain Wall panels/windows without INSTANCE_SILL_HEIGHT_PARAM, compute Sill from BBox if needed
        if not has_sill and use_bbox_fallback:
            try:
                bbox = win.get_BoundingBox(None)
                if bbox:
                    sill_ft = bbox.Min.Z - base_elev_internal_ft
            except Exception:
                pass
        return sill_ft, float(height_p.AsDouble()), u"Param", u""

    # 3. Check INSTANCE_HEAD_HEIGHT_PARAM - Sill Height
    head_p = win.get_Parameter(DB.BuiltInParameter.INSTANCE_HEAD_HEIGHT_PARAM)
    if head_p and head_p.HasValue:
        diff_h = float(head_p.AsDouble()) - sill_ft
        if diff_h > 1e-4:
            return sill_ft, diff_h, u"Head-Sill", u""

    # 4. 3D Geometry BoundingBox Fallback (Curtain Wall / Custom Direct Geometry Windows)
    if use_bbox_fallback:
        try:
            bbox = win.get_BoundingBox(None)
            if bbox and (bbox.Max.Z - bbox.Min.Z) > 1e-3:
                b_sill = bbox.Min.Z - base_elev_internal_ft
                b_height = bbox.Max.Z - bbox.Min.Z
                return float(b_sill), float(b_height), u"3D BBox", u""
        except Exception:
            pass

    # Build diagnostic hint if all methods failed
    diag = []
    if win_type:
        for p in win_type.Parameters:
            try:
                if p.StorageType == DB.StorageType.Double and p.HasValue:
                    diag.append(u"{}={:.0f}mm".format(to_text(p.Definition.Name), p.AsDouble() * 304.8))
            except Exception:
                continue
    hint = u"Missing Height (Type params: {})".format(u", ".join(diag[:5]) if diag else u"none")
    return sill_ft, None, u"Failed", hint


def format_base_level_text(level_name, base_elev_ft, fmt_mode):
    elev_m = base_elev_ft * METERS_PER_FOOT
    if fmt_mode == "SIGNED_M":
        return u"{:+.3f}".format(elev_m)
    if fmt_mode == "LEVEL_NAME":
        return to_text(level_name)
    if fmt_mode == "NAME_AND_M":
        return u"{} ({:+.3f})".format(to_text(level_name), elev_m)
    # Default: "METERS_3DEC" ("{:.3f}" — matches existing P13 standard)
    return u"{:.3f}".format(elev_m)


def collect_target_windows(document, uidoc, scope_mode):
    """Collect Windows by scope: ALL, VIEW, or SELECTION."""
    if scope_mode == "SELECTION" and uidoc is not None:
        win_cat_id = eid_val(DB.ElementId(DB.BuiltInCategory.OST_Windows))
        items = []
        for sel_id in uidoc.Selection.GetElementIds():
            el = document.GetElement(sel_id)
            if el and el.Category and eid_val(el.Category.Id) == win_cat_id:
                if not isinstance(el, DB.ElementType):
                    items.append(el)
        return items

    if scope_mode == "VIEW" and document.ActiveView is not None:
        return list(
            DB.FilteredElementCollector(document, document.ActiveView.Id)
            .OfCategory(DB.BuiltInCategory.OST_Windows)
            .WhereElementIsNotElementType()
            .ToElements()
        )

    return list(
        DB.FilteredElementCollector(document)
        .OfCategory(DB.BuiltInCategory.OST_Windows)
        .WhereElementIsNotElementType()
        .ToElements()
    )


def analyze_windows(document, windows_list, datum_mode, base_fmt_mode, use_bbox_fallback, skip_demolished=True):
    """Analyze windows without modifying the model; return list of record dicts."""
    all_levels = sorted(
        list(DB.FilteredElementCollector(document).OfClass(DB.Level).ToElements()),
        key=lambda l: l.Elevation
    )
    survey_offset_ft = get_survey_elevation_offset_ft(document) if datum_mode == "SURVEY" else 0.0

    records = []
    for win in windows_list:
        if skip_demolished:
            try:
                dem_id = getattr(win, "DemolishedPhaseId", DB.ElementId.InvalidElementId)
                if dem_id and dem_id != DB.ElementId.InvalidElementId:
                    continue
            except Exception:
                pass

        wid = eid_val(win.Id)
        wtype = document.GetElement(win.GetTypeId())
        fam_name = get_element_name(getattr(wtype, "Family", None), u"Window")
        type_name = get_element_name(wtype, u"Standard")
        full_type = u"{} : {}".format(fam_name, type_name)

        in_group = is_element_in_group(win)
        lock_owner = get_worksharing_lock_owner(document, win.Id)

        lvl = resolve_window_level(document, win, all_levels)
        if not lvl:
            records.append({
                "win": win,
                "id": wid,
                "family_type": full_type,
                "level_name": u"-",
                "base_ft": 0.0,
                "sill_ft": 0.0,
                "height_ft": 0.0,
                "bottom_ft": 0.0,
                "top_ft": 0.0,
                "base_text": u"",
                "in_group": in_group,
                "lock_owner": lock_owner,
                "valid": False,
                "needs_update": False,
                "status": u"ERROR: Missing Host Level",
            })
            continue

        lvl_name = get_element_name(lvl, u"Level")
        lvl_internal_ft = float(lvl.Elevation)
        sill_ft, height_ft, method_lbl, err_hint = resolve_sill_and_height(
            document, win, lvl_internal_ft, use_bbox_fallback=use_bbox_fallback
        )

        if height_ft is None:
            records.append({
                "win": win,
                "id": wid,
                "family_type": full_type,
                "level_name": lvl_name,
                "base_ft": 0.0,
                "sill_ft": sill_ft,
                "height_ft": 0.0,
                "bottom_ft": 0.0,
                "top_ft": 0.0,
                "base_text": u"",
                "in_group": in_group,
                "lock_owner": lock_owner,
                "valid": False,
                "needs_update": False,
                "status": u"ERROR: {}".format(err_hint),
            })
            continue

        if datum_mode == "RELATIVE_LEVEL":
            datum_base_ft = 0.0
        elif datum_mode == "SURVEY":
            datum_base_ft = lvl_internal_ft + survey_offset_ft
        else:
            # PROJECT Elevation (ProjectElevation respects PBP elevation base)
            try:
                datum_base_ft = float(lvl.ProjectElevation)
            except Exception:
                datum_base_ft = lvl_internal_ft

        bottom_ft = datum_base_ft + sill_ft
        top_ft = datum_base_ft + sill_ft + height_ft
        base_txt = format_base_level_text(lvl_name, datum_base_ft, base_fmt_mode)

        # Compare with current parameter values on window
        p_base = win.LookupParameter(PARAM_BASE)
        p_bot = win.LookupParameter(PARAM_BOTTOM)
        p_top = win.LookupParameter(PARAM_TOP)

        cur_base_ok = False
        if p_base and p_base.HasValue:
            if p_base.StorageType == DB.StorageType.String:
                cur_base_ok = (to_text(p_base.AsString()) == base_txt)
            elif p_base.StorageType == DB.StorageType.Double:
                cur_base_ok = (abs(p_base.AsDouble() - datum_base_ft) < 1e-4)

        cur_bot_ok = bool(p_bot and p_bot.HasValue and abs(p_bot.AsDouble() - bottom_ft) < 1e-4)
        cur_top_ok = bool(p_top and p_top.HasValue and abs(p_top.AsDouble() - top_ft) < 1e-4)
        already_synced = (cur_base_ok and cur_bot_ok and cur_top_ok)

        if lock_owner:
            status_str = u"LOCKED by {}".format(lock_owner)
        elif in_group:
            status_str = u"GROUPED (Up-to-Date)" if already_synced else u"GROUPED (Base_Level Only / Safe Skip)"
        elif already_synced:
            status_str = u"Up-to-Date" if method_lbl == u"Param" else u"Up-to-Date ({})".format(method_lbl)
        else:
            status_str = u"Ready to Update" if method_lbl == u"Param" else u"Ready ({})".format(method_lbl)

        records.append({
            "win": win,
            "id": wid,
            "family_type": full_type,
            "level_name": lvl_name,
            "base_ft": datum_base_ft,
            "sill_ft": sill_ft,
            "height_ft": height_ft,
            "bottom_ft": bottom_ft,
            "top_ft": top_ft,
            "base_text": base_txt,
            "in_group": in_group,
            "lock_owner": lock_owner,
            "valid": True,
            "needs_update": not already_synced,
            "status": status_str,
        })

    return records


# ==============================================================================
# 5. EXECUTION ENGINE (SINGLE TRANSACTION GROUP + GROUP-SAFE SUBTRANSACTIONS)
# ==============================================================================
def apply_window_calculations(
    document,
    app,
    records,
    set_default_tag=True,
    sync_tag_guids=True,
    skip_grouped=True,
    show_progress=True,
):
    """Run tag setup, GUID-synced parameter binding, and window parameter updates
    inside a single atomic TransactionGroup."""
    stats = {
        "updated": 0,
        "unchanged": 0,
        "grouped_skipped": 0,
        "locked_skipped": 0,
        "errors": 0,
        "cancelled": False,
        "tag_status": u"",
        "bind_status": u"",
        "error_messages": [],
    }

    tg = DB.TransactionGroup(document, "P13 Windows Elevation Cal")
    tg.Start()
    try:
        # Step A: Load P13 Window Tag & extract exact Shared Parameter GUIDs
        tag_status, _, guid_map = ensure_tag_loaded_and_guids(
            document, set_as_default=set_default_tag, prompt_file=False
        )
        stats["tag_status"] = tag_status

        # Step B: Ensure Shared Parameters exist & match Tag GUIDs
        bind_ok, bind_msg = ensure_window_parameters_bound(
            document, app, guid_map, repair_mismatched_guid=sync_tag_guids
        )
        stats["bind_status"] = bind_msg
        if not bind_ok:
            tg.RollBack()
            stats["errors"] += 1
            stats["error_messages"].append(u"Parameter setup failed: {}".format(bind_msg))
            return stats

        # Step C: Write calculated elevations inside a single Transaction
        t_write = DB.Transaction(document, "Update Window Elevations")
        fail_opt = t_write.GetFailureHandlingOptions()
        try:
            fail_opt.SetFailuresPreprocessor(SilentGroupFailuresPreprocessor())
            fail_opt.SetClearAfterRollback(True)
            t_write.SetFailureHandlingOptions(fail_opt)
        except Exception:
            pass

        t_write.Start()
        total = max(1, len(records))

        def _process_single(rec):
            if not rec["valid"]:
                stats["errors"] += 1
                stats["error_messages"].append(
                    u"ID {} [{}]: {}".format(rec["id"], rec["family_type"], rec["status"])
                )
                return

            if rec["lock_owner"]:
                stats["locked_skipped"] += 1
                return

            win = rec["win"]
            if rec["in_group"] and skip_grouped:
                # Safely write ONLY Base_Level (Text VariesAcrossGroups=True) inside SubTransaction
                st_grp = DB.SubTransaction(document)
                st_grp.Start()
                try:
                    p_b = win.LookupParameter(PARAM_BASE)
                    if p_b and not p_b.IsReadOnly and p_b.StorageType == DB.StorageType.String:
                        p_b.Set(rec["base_text"])
                    st_grp.Commit()
                except Exception:
                    if st_grp.HasStarted():
                        st_grp.RollBack()
                stats["grouped_skipped"] += 1
                return

            if not rec["needs_update"]:
                stats["unchanged"] += 1
                return

            st = DB.SubTransaction(document)
            st.Start()
            try:
                p_base = win.LookupParameter(PARAM_BASE)
                if p_base and not p_base.IsReadOnly:
                    if p_base.StorageType == DB.StorageType.String:
                        p_base.Set(rec["base_text"])
                    elif p_base.StorageType == DB.StorageType.Double:
                        p_base.Set(rec["base_ft"])

                p_bot = win.LookupParameter(PARAM_BOTTOM)
                if p_bot and not p_bot.IsReadOnly:
                    p_bot.Set(rec["bottom_ft"])

                p_top = win.LookupParameter(PARAM_TOP)
                if p_top and not p_top.IsReadOnly:
                    p_top.Set(rec["top_ft"])

                st.Commit()
                stats["updated"] += 1
            except Exception as exc:
                if st.HasStarted():
                    st.RollBack()
                if rec["in_group"]:
                    stats["grouped_skipped"] += 1
                else:
                    stats["errors"] += 1
                    stats["error_messages"].append(u"ID {}: {}".format(rec["id"], to_text(exc)))

        if show_progress:
            with forms.ProgressBar(
                title="P13 Windows Cal — Updating ({value} of {max_value})",
                cancellable=True,
            ) as pb:
                for idx, rec in enumerate(records, 1):
                    if pb.cancelled:
                        stats["cancelled"] = True
                        break
                    _process_single(rec)
                    if idx % 5 == 0 or idx == total:
                        pb.update_progress(idx, total)
        else:
            for rec in records:
                _process_single(rec)

        if stats["cancelled"]:
            t_write.RollBack()
            tg.RollBack()
            return stats

        t_write.Commit()
        tg.Assimilate()
        return stats
    except Exception as exc:
        if tg.HasStarted():
            tg.RollBack()
        stats["errors"] += 1
        stats["error_messages"].append(to_text(exc))
        return stats


# ==============================================================================
# 6. REVIT-NATIVE WPF DASHBOARD UI
# ==============================================================================
WINDOWS_CAL_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="P13 Windows Elevation Calculator — Pro Edition"
        Width="980" Height="660" MinWidth="840" MinHeight="540"
        WindowStartupLocation="CenterScreen"
        Background="#F3F4F6" FontFamily="Segoe UI" FontSize="12"
        UseLayoutRounding="True" SnapsToDevicePixels="True">
    <Grid>
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <!-- DARK HEADER -->
        <Border Grid.Row="0" Background="#1F252D" Padding="18,12">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>
                <StackPanel>
                    <TextBlock Text="Windows Elevation Calculator (Top / Bottom / Base_Level)"
                               FontSize="16" FontWeight="SemiBold" Foreground="#FFFFFF"/>
                    <TextBlock Name="lbl_header_sub"
                               Text="Calculates window sill &amp; head elevations and syncs Shared Parameter GUIDs with Windows_Tag_By_P13.rfa"
                               FontSize="11.5" Foreground="#9CA3AF" Margin="0,2,0,0"/>
                </StackPanel>
                <Border Grid.Column="1" Background="#2D3643" BorderBrush="#3E4C5E" BorderThickness="1"
                        CornerRadius="4" Padding="10,4" VerticalAlignment="Center">
                    <TextBlock Name="lbl_tag_badge" Text="Tag: Checking..." Foreground="#93C5FD" FontSize="11" FontWeight="SemiBold"/>
                </Border>
            </Grid>
        </Border>

        <!-- CONFIGURATION BAR -->
        <Border Grid.Row="1" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="0,0,0,1" Padding="16,10">
            <Grid>
                <Grid.RowDefinitions>
                    <RowDefinition Height="Auto"/>
                    <RowDefinition Height="Auto"/>
                </Grid.RowDefinitions>

                <Grid Grid.Row="0">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="190"/>
                        <ColumnDefinition Width="220"/>
                        <ColumnDefinition Width="220"/>
                        <ColumnDefinition Width="*"/>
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
                        <TextBlock Text="Base_Level Text Format:" FontSize="11" FontWeight="SemiBold" Foreground="#374151" Margin="0,0,0,3"/>
                        <ComboBox Name="cb_base_fmt" Height="26"/>
                    </StackPanel>

                    <StackPanel Grid.Column="3">
                        <TextBlock Text="Quick Search (ID / Type / Level / Status):" FontSize="11" FontWeight="SemiBold" Foreground="#374151" Margin="0,0,0,3"/>
                        <TextBox Name="txt_search" Height="26" VerticalContentAlignment="Center" Padding="6,0" BorderBrush="#CBD5E1"/>
                    </StackPanel>
                </Grid>

                <WrapPanel Grid.Row="1" Orientation="Horizontal" Margin="0,10,0,0">
                    <CheckBox Name="chk_default_tag" Content="Load &amp; set Windows_Tag_By_P13.rfa as default tag"
                              IsChecked="True" Margin="0,0,18,0" VerticalAlignment="Center"/>
                    <CheckBox Name="chk_sync_guid" Content="Auto-sync Shared Parameter GUIDs with P13 Tag"
                              IsChecked="True" Margin="0,0,18,0" VerticalAlignment="Center"/>
                    <CheckBox Name="chk_bbox_fallback" Content="3D BoundingBox fallback (for Curtain Wall / custom windows)"
                              IsChecked="True" Margin="0,0,18,0" VerticalAlignment="Center"/>
                    <CheckBox Name="chk_only_changed" Content="Show only rows needing update / errors"
                              IsChecked="False" VerticalAlignment="Center"/>
                </WrapPanel>
            </Grid>
        </Border>

        <!-- PREVIEW DATAGRID -->
        <Border Grid.Row="2" Margin="14,10,14,10" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="1" CornerRadius="4">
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
                        <TextBlock Name="lbl_summary" Text="Analyzing windows..." FontWeight="SemiBold" Foreground="#1E293B" VerticalAlignment="Center"/>
                        <StackPanel Grid.Column="1" Orientation="Horizontal">
                            <TextBlock Text="Tip: Double-click any row to zoom to that window in Revit"
                                       FontSize="11" Foreground="#64748B" VerticalAlignment="Center" Margin="0,0,10,0"/>
                            <Button Name="btn_zoom" Content="Zoom to Selected" Padding="10,2" Height="24"
                                    Background="#FFFFFF" BorderBrush="#CBD5E1"/>
                        </StackPanel>
                    </Grid>
                </Border>

                <DataGrid Name="dg_windows" Grid.Row="1"
                          AutoGenerateColumns="False" IsReadOnly="True"
                          CanUserAddRows="False" CanUserDeleteRows="False"
                          SelectionMode="Single" GridLinesVisibility="Horizontal"
                          HorizontalGridLinesBrush="#F1F5F9" RowHeight="26"
                          AlternatingRowBackground="#FAFBFD" BorderThickness="0"
                          HeadersVisibility="Column">
                    <DataGrid.Columns>
                        <DataGridTextColumn Header="Element ID" Binding="{Binding [ID]}" Width="85"/>
                        <DataGridTextColumn Header="Family &amp; Type" Binding="{Binding [FamilyType]}" Width="220"/>
                        <DataGridTextColumn Header="Host Level" Binding="{Binding [Level]}" Width="100"/>
                        <DataGridTextColumn Header="Base_Level" Binding="{Binding [BaseText]}" Width="95"/>
                        <DataGridTextColumn Header="Sill (m)" Binding="{Binding [SillM]}" Width="75"/>
                        <DataGridTextColumn Header="Height (m)" Binding="{Binding [HeightM]}" Width="80"/>
                        <DataGridTextColumn Header="Bottom (m)" Binding="{Binding [BottomM]}" Width="90"/>
                        <DataGridTextColumn Header="Top (m)" Binding="{Binding [TopM]}" Width="90"/>
                        <DataGridTextColumn Header="Status" Binding="{Binding [Status]}" Width="*"/>
                    </DataGrid.Columns>
                </DataGrid>
            </Grid>
        </Border>

        <!-- FOOTER -->
        <Border Grid.Row="3" Background="#FFFFFF" BorderBrush="#D0D7DE" BorderThickness="0,1,0,0" Padding="16,10">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="Auto"/>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>

                <Button Name="btn_browse_tag" Grid.Column="0" Content="Locate Tag .rfa..."
                        Padding="10,0" Height="28" Background="#F8FAFC" BorderBrush="#CBD5E1"/>

                <TextBlock Name="lbl_footer_hint" Grid.Column="1"
                           Text="All changes run in 1 Undo step (Shift+Click ribbon button for instant silent mode)."
                           Foreground="#64748B" FontSize="11" VerticalAlignment="Center" Margin="12,0"/>

                <StackPanel Grid.Column="2" Orientation="Horizontal">
                    <Button Name="btn_run" Content="Calculate &amp; Update Windows" Width="195" Height="30"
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


SCOPE_OPTIONS = [
    ("ALL", "All Project Windows"),
    ("VIEW", "Active View Only"),
    ("SELECTION", "Current Selection"),
]

DATUM_OPTIONS = [
    ("PROJECT", "Project Elevation (Standard Level)"),
    ("SURVEY", "Survey / Shared Elevation (MSL)"),
    ("RELATIVE_LEVEL", "Relative to Host Level (0.000)"),
]

BASE_FMT_OPTIONS = [
    ("METERS_3DEC", "Meters 3-dec (e.g. 3.500)"),
    ("SIGNED_M", "Signed Meters (e.g. +3.500)"),
    ("LEVEL_NAME", "Level Name (e.g. L2)"),
    ("NAME_AND_M", "Level + Elev (e.g. L2 (+3.500))"),
]


def load_saved_settings(uidoc):
    cfg = script.get_config(CONFIG_SECTION)
    default_scope = "ALL"
    if uidoc is not None:
        try:
            win_cat_id = eid_val(DB.ElementId(DB.BuiltInCategory.OST_Windows))
            sel_ids = uidoc.Selection.GetElementIds()
            if sel_ids and any(
                uidoc.Document.GetElement(sid)
                and uidoc.Document.GetElement(sid).Category
                and eid_val(uidoc.Document.GetElement(sid).Category.Id) == win_cat_id
                for sid in sel_ids
            ):
                default_scope = "SELECTION"
        except Exception:
            pass

    return {
        "scope": to_text(cfg.get_option("scope", default_scope)),
        "datum": to_text(cfg.get_option("datum", "PROJECT")),
        "base_fmt": to_text(cfg.get_option("base_fmt", "METERS_3DEC")),
        "default_tag": bool(cfg.get_option("default_tag", True)),
        "sync_guid": bool(cfg.get_option("sync_guid", True)),
        "bbox_fallback": bool(cfg.get_option("bbox_fallback", True)),
    }


def save_user_settings(settings_dict):
    cfg = script.get_config(CONFIG_SECTION)
    for k, v in settings_dict.items():
        cfg.set_option(k, v)
    script.save_config()


def launch_pro_dialog(document, uidoc, app):
    win = XamlReader.Parse(WINDOWS_CAL_XAML)
    try:
        hwnd = HOST_APP.uiapp.MainWindowHandle if HOST_APP else System.IntPtr.Zero
        if hwnd != System.IntPtr.Zero:
            WindowInteropHelper(win).Owner = hwnd
    except Exception:
        pass

    lbl_tag_badge = win.FindName("lbl_tag_badge")
    cb_scope = win.FindName("cb_scope")
    cb_datum = win.FindName("cb_datum")
    cb_base_fmt = win.FindName("cb_base_fmt")
    txt_search = win.FindName("txt_search")
    chk_default_tag = win.FindName("chk_default_tag")
    chk_sync_guid = win.FindName("chk_sync_guid")
    chk_bbox_fallback = win.FindName("chk_bbox_fallback")
    chk_only_changed = win.FindName("chk_only_changed")
    lbl_summary = win.FindName("lbl_summary")
    dg_windows = win.FindName("dg_windows")
    btn_zoom = win.FindName("btn_zoom")
    btn_browse_tag = win.FindName("btn_browse_tag")
    btn_run = win.FindName("btn_run")
    btn_close = win.FindName("btn_close")

    prefs = load_saved_settings(uidoc)

    for idx, (code, label) in enumerate(SCOPE_OPTIONS):
        cb_scope.Items.Add(label)
        if code == prefs["scope"]:
            cb_scope.SelectedIndex = idx
    if cb_scope.SelectedIndex < 0:
        cb_scope.SelectedIndex = 0

    for idx, (code, label) in enumerate(DATUM_OPTIONS):
        cb_datum.Items.Add(label)
        if code == prefs["datum"]:
            cb_datum.SelectedIndex = idx
    if cb_datum.SelectedIndex < 0:
        cb_datum.SelectedIndex = 0

    for idx, (code, label) in enumerate(BASE_FMT_OPTIONS):
        cb_base_fmt.Items.Add(label)
        if code == prefs["base_fmt"]:
            cb_base_fmt.SelectedIndex = idx
    if cb_base_fmt.SelectedIndex < 0:
        cb_base_fmt.SelectedIndex = 0

    chk_default_tag.IsChecked = prefs["default_tag"]
    chk_sync_guid.IsChecked = prefs["sync_guid"]
    chk_bbox_fallback.IsChecked = prefs["bbox_fallback"]

    state = {"records": [], "table": None, "executed_stats": None}

    def _refresh_tag_badge():
        fam = find_p13_window_tag_family(document)
        if fam:
            lbl_tag_badge.Text = u"Tag Loaded: {}".format(get_element_name(fam, u"P13 Window Tag"))
        elif resolve_bundled_tag_path(prompt_if_missing=False):
            lbl_tag_badge.Text = u"Tag Ready to Auto-Load ({})".format(WINDOW_TAG_FILE_NAME)
        else:
            lbl_tag_badge.Text = u"Tag .rfa Not Found (Click 'Locate Tag .rfa...')"

    def _current_codes():
        s_code = SCOPE_OPTIONS[max(0, cb_scope.SelectedIndex)][0]
        d_code = DATUM_OPTIONS[max(0, cb_datum.SelectedIndex)][0]
        f_code = BASE_FMT_OPTIONS[max(0, cb_base_fmt.SelectedIndex)][0]
        return s_code, d_code, f_code

    def _apply_row_filter():
        dt = state["table"]
        if dt is None:
            return
        clauses = []
        q = to_text(txt_search.Text).strip().replace("'", "''")
        if q:
            clauses.append(
                u"([ID] LIKE '%{0}%' OR [FamilyType] LIKE '%{0}%' OR [Level] LIKE '%{0}%' OR [Status] LIKE '%{0}%')"
                .format(q)
            )
        if bool(chk_only_changed.IsChecked):
            clauses.append(u"[ActionFlag] = '1'")
        dt.DefaultView.RowFilter = u" AND ".join(clauses)

    def _rebuild_preview(*_args):
        s_code, d_code, f_code = _current_codes()
        use_bbox = bool(chk_bbox_fallback.IsChecked)

        wins = collect_target_windows(document, uidoc, s_code)
        recs = analyze_windows(document, wins, d_code, f_code, use_bbox_fallback=use_bbox)
        state["records"] = recs

        dt = DataTable("WindowsPreview")
        for col_name in (
            "ID", "FamilyType", "Level", "BaseText",
            "SillM", "HeightM", "BottomM", "TopM", "Status", "ActionFlag"
        ):
            dt.Columns.Add(col_name, System.String)

        cnt_ready = 0
        cnt_uptodate = 0
        cnt_grouped = 0
        cnt_err = 0

        for r in recs:
            if not r["valid"]:
                cnt_err += 1
            elif r["in_group"]:
                cnt_grouped += 1
            elif r["needs_update"]:
                cnt_ready += 1
            else:
                cnt_uptodate += 1

            row = dt.NewRow()
            row["ID"] = str(r["id"])
            row["FamilyType"] = r["family_type"]
            row["Level"] = r["level_name"]
            row["BaseText"] = r["base_text"] if r["valid"] else u"-"
            row["SillM"] = u"{:.3f}".format(r["sill_ft"] * METERS_PER_FOOT) if r["valid"] else u"-"
            row["HeightM"] = u"{:.3f}".format(r["height_ft"] * METERS_PER_FOOT) if r["valid"] else u"-"
            row["BottomM"] = u"{:.3f}".format(r["bottom_ft"] * METERS_PER_FOOT) if r["valid"] else u"-"
            row["TopM"] = u"{:.3f}".format(r["top_ft"] * METERS_PER_FOOT) if r["valid"] else u"-"
            row["Status"] = r["status"]
            row["ActionFlag"] = "1" if (r["needs_update"] or not r["valid"]) else "0"
            dt.Rows.Add(row)

        state["table"] = dt
        dg_windows.ItemsSource = dt.DefaultView
        _apply_row_filter()

        lbl_summary.Text = (
            u"Total: {} windows  |  Need Update: {}  |  Up-to-Date: {}  |  Grouped: {}  |  Errors: {}"
            .format(len(recs), cnt_ready, cnt_uptodate, cnt_grouped, cnt_err)
        )
        btn_run.IsEnabled = len(recs) > 0

    def _zoom_selected(*_args):
        sel_row = dg_windows.SelectedItem
        if not sel_row or uidoc is None:
            return
        try:
            id_int = int(sel_row["ID"])
            target_eid = make_eid(id_int)
            id_list = List[DB.ElementId]()
            id_list.Add(target_eid)
            uidoc.Selection.SetElementIds(id_list)
            uidoc.ShowElements(target_eid)
        except Exception:
            pass

    def _on_browse_tag(*_args):
        resolve_bundled_tag_path(prompt_if_missing=True)
        _refresh_tag_badge()

    def _on_run(*_args):
        s_code, d_code, f_code = _current_codes()
        save_user_settings({
            "scope": s_code,
            "datum": d_code,
            "base_fmt": f_code,
            "default_tag": bool(chk_default_tag.IsChecked),
            "sync_guid": bool(chk_sync_guid.IsChecked),
            "bbox_fallback": bool(chk_bbox_fallback.IsChecked),
        })
        stats = apply_window_calculations(
            document=document,
            app=app,
            records=state["records"],
            set_default_tag=bool(chk_default_tag.IsChecked),
            sync_tag_guids=bool(chk_sync_guid.IsChecked),
            skip_grouped=True,
            show_progress=True,
        )
        state["executed_stats"] = stats
        win.Close()

    cb_scope.SelectionChanged += _rebuild_preview
    cb_datum.SelectionChanged += _rebuild_preview
    cb_base_fmt.SelectionChanged += _rebuild_preview
    chk_bbox_fallback.Click += _rebuild_preview
    chk_only_changed.Click += lambda _s, _a: _apply_row_filter()
    txt_search.TextChanged += lambda _s, _a: _apply_row_filter()
    dg_windows.MouseDoubleClick += _zoom_selected
    btn_zoom.Click += _zoom_selected
    btn_browse_tag.Click += _on_browse_tag
    btn_run.Click += _on_run
    btn_close.Click += lambda _s, _a: win.Close()

    _refresh_tag_badge()
    _rebuild_preview()
    win.ShowDialog()
    return state["executed_stats"]


# ==============================================================================
# 7. ENTRY POINT (NORMAL CLICK = PRO UI | SHIFT+CLICK = FAST SILENT RUN)
# ==============================================================================
def main():
    document = revit.doc
    uidoc = revit.uidoc
    if document is None:
        forms.alert("Please open a Revit project document first.", title="P13 Windows Cal")
        return
    if document.IsFamilyDocument:
        forms.alert("This tool runs in Revit Project documents (.rvt), not Family Editor.", title="P13 Windows Cal")
        return

    app = document.Application
    is_shift = bool(getattr(EXEC_PARAMS, "config_mode", False)) or bool(globals().get("__shiftclick__", False))

    if is_shift:
        prefs = load_saved_settings(uidoc)
        wins = collect_target_windows(document, uidoc, "ALL")
        if not wins:
            forms.alert("No windows found in the active model.", title="P13 Windows Cal")
            return
        recs = analyze_windows(
            document,
            wins,
            prefs["datum"],
            prefs["base_fmt"],
            use_bbox_fallback=prefs["bbox_fallback"],
        )
        stats = apply_window_calculations(
            document=document,
            app=app,
            records=recs,
            set_default_tag=prefs["default_tag"],
            sync_tag_guids=prefs["sync_guid"],
            skip_grouped=True,
            show_progress=True,
        )
    else:
        stats = launch_pro_dialog(document, uidoc, app)

    if not stats:
        return
    if stats.get("cancelled"):
        forms.toast("Operation cancelled — all changes were cleanly rolled back.", title="P13 Windows Cal")
        return

    summary_msg = u"Updated: {}  |  Already Current: {}  |  Grouped: {}  |  Errors: {}".format(
        stats["updated"],
        stats["unchanged"],
        stats["grouped_skipped"],
        stats["errors"],
    )

    if stats["errors"] > 0:
        out = script.get_output()
        out.print_md("## P13 Windows Cal — Diagnostic Summary")
        out.print_md("- **Tag Status:** {}".format(stats["tag_status"]))
        out.print_md("- **Parameter Binding:** {}".format(stats["bind_status"]))
        out.print_md("- **Result:** {}".format(summary_msg))
        out.print_md("### Issues Detected")
        for err in stats["error_messages"][:25]:
            out.print_md("- {}".format(err))
    else:
        forms.toast(summary_msg, title="P13 Windows Cal Completed")


if __name__ == "__main__":
    main()
