# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except,too-many-lines,too-many-locals,too-many-branches
"""P13 ImportCAD Manager — Pro Edition v2.1 (Revit 2024–2026+).

Audit, Reload, Relink, Unload/Park, Convert to Clean Lines, and Purge CADs:
- Distinguishes Embedded CAD Imports vs CAD Links with full ExternalFileReference path resolution
- Reload CAD Links, Relink broken DWG paths (LoadFrom), Live Park/Unload & Offline RVT TransmissionData Unload
- Smart CAD-to-Revit Clean Line Converter (replaces non-existent ImportInstance.Explode API)
- Deep Purge for Orphan CADLinkTypes & leftover 'IMPORT-*' LinePatternElements
- Atomic TransactionGroup (1-step Undo), Auto-Unpin option & Central Worksharing Guard
- Dual Theme WPF Interface (Dark Navy/Cyan & Clean Light) + UTF-8 CSV Audit Export
"""
from __future__ import print_function

__title__ = "ImportCAD\nManager"
__author__ = "Permpong Taweekul (P13)"
__doc__ = "Audit, reload, unload, convert to clean lines, and purge CAD Imports & Links (Revit 2024–2026+)"

import io
import os
import sys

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
from System.Windows.Media import BrushConverter
from Microsoft.Win32 import OpenFileDialog, SaveFileDialog

from pyrevit import DB, forms, revit, script

try:
    from pyrevit import HOST_APP
except Exception:
    HOST_APP = None

PY2 = sys.version_info[0] < 3
TEXT_TYPE = unicode if PY2 else str  # noqa: F821

doc = revit.doc
uidoc = revit.uidoc
config = script.get_config()

THEME_CFG_KEY = "importcad_pro_theme"
LAST_DIR_CFG_KEY = "importcad_pro_csv_dir"
PARKED_WS_MAP_KEY = "importcad_pro_parked_ws"
UNLOADED_WORKSET_NAME = "Z_P13_Unloaded_CAD"
MIN_CURVE_LEN_FT = 0.003  # ~0.9 mm


# ==============================================================================
# 1. UNIVERSAL REVIT 2024–2026+ HELPERS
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


def eid_int(eid):
    if eid is None:
        return -1
    if hasattr(eid, "Value"):
        return int(eid.Value)
    return int(eid.IntegerValue)


def make_eid(val):
    try:
        return DB.ElementId(System.Int64(val))
    except Exception:
        return DB.ElementId(int(val))


def elem_name(el, fallback=u"Unnamed"):
    if el is None:
        return to_text(fallback)
    try:
        v = DB.Element.Name.__get__(el)
        if v:
            return to_text(v)
    except Exception:
        pass
    try:
        if hasattr(el, "Name") and el.Name:
            return to_text(el.Name)
    except Exception:
        pass
    try:
        p = el.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
        if p and p.HasValue and p.AsString():
            return to_text(p.AsString())
    except Exception:
        pass
    return to_text(fallback)


def checkout_owner(eid):
    """Return username if element is locked by another user in a Central model."""
    if not doc.IsWorkshared:
        return u""
    try:
        st = DB.WorksharingUtils.GetCheckoutStatus(doc, eid)
        if st == DB.CheckoutStatus.OwnedByOtherUser:
            info = DB.WorksharingUtils.GetWorksharingTooltipInfo(doc, eid)
            return to_text(info.Owner or u"Other User")
    except Exception:
        pass
    return u""


def workset_label(el):
    if not doc.IsWorkshared:
        return u"-"
    try:
        ws_id = el.WorksetId
        if ws_id and ws_id != DB.WorksetId.InvalidWorksetId:
            ws = doc.GetWorksetTable().GetWorkset(ws_id)
            if ws:
                return to_text(ws.Name)
    except Exception:
        pass
    return u"-"


def is_cad_hidden_or_parked(cad, ws_name):
    """Detect whether a CAD instance is currently parked via Workset or hidden in host/active view."""
    if ws_name == UNLOADED_WORKSET_NAME:
        return True
    try:
        if cad.OwnerViewId != DB.ElementId.InvalidElementId:
            vw = doc.GetElement(cad.OwnerViewId)
            if vw and cad.IsHidden(vw):
                return True
        elif doc.ActiveView and cad.IsHidden(doc.ActiveView):
            return True
    except Exception:
        pass
    return False


def resolve_cad_info(cad, ws_name=u"-"):
    """Extract CAD name, kind (Import vs Link), link status, and full file path."""
    is_linked = bool(getattr(cad, "IsLinked", False))
    cad_type = doc.GetElement(cad.GetTypeId())
    if not is_linked and cad_type is not None:
        try:
            if cad_type.IsExternalFileReference():
                is_linked = True
        except Exception:
            pass

    kind = u"CAD Link" if is_linked else u"Embedded Import"
    name = elem_name(cad_type, u"Unknown CAD") if cad_type else elem_name(cad, u"Unknown CAD")
    path_str = u""
    file_status = u"Linked" if is_linked else u"Embedded in RVT"

    if cad_type is not None:
        try:
            if cad_type.IsExternalFileReference():
                ext_ref = cad_type.GetExternalFileReference()
            else:
                ext_ref = DB.ExternalFileUtils.GetExternalFileReference(doc, cad_type.Id)
            if ext_ref:
                mpath = ext_ref.GetAbsolutePath() or ext_ref.GetPath()
                if mpath:
                    path_str = to_text(DB.ModelPathUtils.ConvertModelPathToUserVisiblePath(mpath))
                st_str = to_text(ext_ref.GetLinkedFileStatus())
                if st_str:
                    file_status = st_str
        except Exception:
            pass

    if not path_str:
        for obj in (cad, cad_type):
            if obj is None:
                continue
            try:
                if hasattr(DB.BuiltInParameter, "IMPORT_SYMBOL_FILENAME"):
                    p = obj.get_Parameter(DB.BuiltInParameter.IMPORT_SYMBOL_FILENAME)
                    if p and p.HasValue and p.AsString():
                        path_str = to_text(p.AsString())
                        break
            except Exception:
                pass
            for pname in ("File Name", "Path", "Source Path"):
                try:
                    lp = obj.LookupParameter(pname)
                    if lp and lp.HasValue and lp.AsString():
                        path_str = to_text(lp.AsString())
                        break
                except Exception:
                    pass
            if path_str:
                break

    if is_linked and path_str and not path_str.lower().startswith(("autodesk docs://", "bim 360://")):
        if os.path.isabs(path_str) and not os.path.exists(path_str):
            file_status = u"Missing File"

    if is_linked and file_status not in (u"Unloaded", u"Missing File"):
        if is_cad_hidden_or_parked(cad, ws_name):
            file_status = u"Parked (Hidden)"

    return name, kind, file_status, (path_str or u"(Embedded / No External Path)")


def csv_escape(val):
    txt = to_text(val)
    if u'"' in txt:
        txt = txt.replace(u'"', u'""')
    if any(c in txt for c in (u",", u'"', u"\n", u"\r")):
        return u'"{}"'.format(txt)
    return txt


class SilentFailuresPreprocessor(DB.IFailuresPreprocessor):
    __namespace__ = "P13ImportCADProV21"

    def PreprocessFailures(self, accessor):
        try:
            for msg in accessor.GetFailureMessages():
                if msg.GetSeverity() == DB.FailureSeverity.Warning:
                    accessor.DeleteWarning(msg)
        except Exception:
            pass
        return DB.FailureProcessingResult.Continue


# ==============================================================================
# 2. RELOAD / RELINK / UNLOAD (LIVE PARK & OFFLINE TRANSMISSIONDATA) ENGINE
# ==============================================================================
def get_or_create_unloaded_workset():
    """Find or create a hidden-by-default UserWorkset for parking CAD Links in Workshared models."""
    if not doc.IsWorkshared:
        return None
    for ws in DB.FilteredWorksetCollector(doc).OfKind(DB.WorksetKind.UserWorkset):
        if elem_name(ws, u"") == UNLOADED_WORKSET_NAME:
            return ws
    try:
        new_ws = DB.Workset.Create(doc, UNLOADED_WORKSET_NAME)
        try:
            vis_settings = DB.WorksetDefaultVisibilitySettings.GetWorksetDefaultVisibilitySettings(doc)
            vis_settings.SetWorksetVisibility(new_ws.Id, False)
        except Exception:
            pass
        return new_ws
    except Exception:
        return None


def candidate_views_for_hide():
    """Return non-template graphical views where a model-wide CAD Link can be hidden/unhidden."""
    views = []
    for vw in DB.FilteredElementCollector(doc).OfClass(DB.View):
        try:
            if vw.IsTemplate or isinstance(vw, (DB.ViewSheet, DB.ViewSchedule)):
                continue
            if vw.ViewType in (
                DB.ViewType.FloorPlan, DB.ViewType.CeilingPlan, DB.ViewType.EngineeringPlan,
                DB.ViewType.AreaPlan, DB.ViewType.Section, DB.ViewType.Elevation,
                DB.ViewType.ThreeD, DB.ViewType.DraftingView, DB.ViewType.Detail,
            ):
                views.append(vw)
        except Exception:
            continue
    return views


def park_unload_cad_instances(cad_elements, all_views_cache):
    """Park/hide CAD Link instances in the live open model without losing placement or layer overrides."""
    ws_map = dict(config.get_option(PARKED_WS_MAP_KEY, {}) or {})
    park_ws = get_or_create_unloaded_workset() if doc.IsWorkshared else None
    parked_count = 0
    skipped = []

    for cad in cad_elements:
        cid_str = str(eid_int(cad.Id))
        if not getattr(cad, "IsLinked", False):
            cad_t = doc.GetElement(cad.GetTypeId())
            if not (cad_t and cad_t.IsExternalFileReference()):
                skipped.append(u"ID {} (Embedded Import cannot be unloaded — use Delete/Convert)".format(cid_str))
                continue

        lock_by = checkout_owner(cad.Id)
        if lock_by:
            skipped.append(u"ID {} (Locked by {})".format(cid_str, lock_by))
            continue

        did_park = False
        # 1. Move to hidden Workset if workshared
        if park_ws is not None:
            p_ws = cad.get_Parameter(DB.BuiltInParameter.ELEM_PARTITION_PARAM)
            if p_ws and not p_ws.IsReadOnly:
                cur_ws_int = p_ws.AsInteger()
                if cur_ws_int != park_ws.Id.IntegerValue:
                    ws_map[cid_str] = cur_ws_int
                    try:
                        p_ws.Set(park_ws.Id.IntegerValue)
                        did_park = True
                    except Exception:
                        pass

        # 2. Hide in owner view (2D) or across graphical views (3D)
        id_col = List[DB.ElementId]([cad.Id])
        if cad.OwnerViewId != DB.ElementId.InvalidElementId:
            ov = doc.GetElement(cad.OwnerViewId)
            if ov is not None and not cad.IsHidden(ov) and cad.CanBeHidden(ov):
                try:
                    ov.HideElements(id_col)
                    did_park = True
                except Exception:
                    pass
        else:
            for vw in all_views_cache:
                try:
                    if not cad.IsHidden(vw) and cad.CanBeHidden(vw):
                        vw.HideElements(id_col)
                        did_park = True
                except Exception:
                    continue

        if did_park:
            parked_count += 1
        else:
            skipped.append(u"ID {} (Already parked/unloaded)".format(cid_str))

    config.set_option(PARKED_WS_MAP_KEY, ws_map)
    script.save_config()
    return parked_count, skipped


def reload_and_unpark_cad_links(cad_elements, all_views_cache):
    """Reload CADLinkTypes from disk and restore any parked Workset/View visibility."""
    ws_map = dict(config.get_option(PARKED_WS_MAP_KEY, {}) or {})
    reloaded_types = set()
    unparked_instances = 0
    errors = []

    # 1. Reload unique CADLinkTypes
    for cad in cad_elements:
        tid = eid_int(cad.GetTypeId())
        if tid == -1 or tid in reloaded_types:
            continue
        cad_type = doc.GetElement(cad.GetTypeId())
        if cad_type is None:
            continue
        if not cad_type.IsExternalFileReference():
            errors.append(u"{} (Embedded Import — not an external link)".format(elem_name(cad_type)))
            reloaded_types.add(tid)
            continue
        lock_by = checkout_owner(cad_type.Id)
        if lock_by:
            errors.append(u"{} (Type locked by {})".format(elem_name(cad_type), lock_by))
            reloaded_types.add(tid)
            continue
        try:
            res = cad_type.Reload()
            reloaded_types.add(tid)
            if res and res.LoadResult != DB.LinkLoadResultType.LinkLoaded:
                errors.append(u"{}: {}".format(elem_name(cad_type), res.LoadResult))
        except Exception as ex:
            reloaded_types.add(tid)
            errors.append(u"{}: {}".format(elem_name(cad_type), ex))

    # 2. Restore parked Workset & unhide instances
    for cad in cad_elements:
        cid_str = str(eid_int(cad.Id))
        if checkout_owner(cad.Id):
            continue
        restored = False
        if doc.IsWorkshared and cid_str in ws_map:
            p_ws = cad.get_Parameter(DB.BuiltInParameter.ELEM_PARTITION_PARAM)
            if p_ws and not p_ws.IsReadOnly:
                try:
                    p_ws.Set(int(ws_map[cid_str]))
                    ws_map.pop(cid_str, None)
                    restored = True
                except Exception:
                    pass

        id_col = List[DB.ElementId]([cad.Id])
        if cad.OwnerViewId != DB.ElementId.InvalidElementId:
            ov = doc.GetElement(cad.OwnerViewId)
            if ov is not None and cad.IsHidden(ov):
                try:
                    ov.UnhideElements(id_col)
                    restored = True
                except Exception:
                    pass
        else:
            for vw in all_views_cache:
                try:
                    if cad.IsHidden(vw):
                        vw.UnhideElements(id_col)
                        restored = True
                except Exception:
                    continue
        if restored:
            unparked_instances += 1

    config.set_option(PARKED_WS_MAP_KEY, ws_map)
    script.save_config()
    return len(reloaded_types), unparked_instances, errors


def offline_unload_cads_in_rvt(rvt_file_path):
    """Set all CADLink references to Unloaded (shouldLoad=False) inside a closed .RVT file."""
    mpath = DB.ModelPathUtils.ConvertUserVisiblePathToModelPath(rvt_file_path)
    tdata = DB.TransmissionData.ReadTransmissionData(mpath)
    if tdata is None:
        return 0, u"Could not read TransmissionData from the selected .RVT file."

    unloaded_cnt = 0
    for ref_id in tdata.GetAllExternalFileReferenceIds():
        ext_ref = tdata.GetLastSavedReferenceData(ref_id)
        if ext_ref and ext_ref.ExternalFileReferenceType == DB.ExternalFileReferenceType.CADLink:
            tdata.SetDesiredReferenceData(ref_id, ext_ref.GetPath(), ext_ref.PathType, False)
            unloaded_cnt += 1

    if unloaded_cnt > 0:
        tdata.IsTransmitted = True
        DB.TransmissionData.WriteTransmissionData(mpath, tdata)
    return unloaded_cnt, u""


# ==============================================================================
# 3. SMART CAD GEOMETRY -> CLEAN REVIT LINES CONVERTER
# ==============================================================================
def _extract_curves_recursive(geom_elem, out_curves, max_curves=8000):
    if geom_elem is None or len(out_curves) >= max_curves:
        return
    for g_obj in geom_elem:
        if len(out_curves) >= max_curves:
            break
        if isinstance(g_obj, DB.GeometryInstance):
            try:
                _extract_curves_recursive(g_obj.GetInstanceGeometry(), out_curves, max_curves)
            except Exception:
                pass
        elif isinstance(g_obj, DB.PolyLine):
            try:
                pts = g_obj.GetCoordinates()
                for idx in range(len(pts) - 1):
                    p0, p1 = pts[idx], pts[idx + 1]
                    if p0.DistanceTo(p1) > MIN_CURVE_LEN_FT:
                        out_curves.append(DB.Line.CreateBound(p0, p1))
            except Exception:
                pass
        elif isinstance(g_obj, DB.Curve):
            try:
                if g_obj.IsBound and g_obj.Length > MIN_CURVE_LEN_FT:
                    out_curves.append(g_obj)
            except Exception:
                pass


def _project_curve_to_plane(curve, plane):
    origin = plane.Origin
    normal = plane.Normal
    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)
    q0 = p0 - normal.Multiply(normal.DotProduct(p0 - origin))
    q1 = p1 - normal.Multiply(normal.DotProduct(p1 - origin))
    if q0.DistanceTo(q1) <= MIN_CURVE_LEN_FT:
        return None
    if isinstance(curve, DB.Arc):
        try:
            pm = curve.Evaluate(0.5, True)
            qm = pm - normal.Multiply(normal.DotProduct(pm - origin))
            if q0.DistanceTo(qm) > MIN_CURVE_LEN_FT and q1.DistanceTo(qm) > MIN_CURVE_LEN_FT:
                return DB.Arc.Create(q0, q1, qm)
        except Exception:
            pass
    return DB.Line.CreateBound(q0, q1)


def convert_cad_to_clean_lines(cad_elem, line_style=None, delete_original=True, unpin_if_needed=True):
    locked_by = checkout_owner(cad_elem.Id)
    if locked_by:
        return 0, u"Locked by {}".format(locked_by)

    opts = DB.Options()
    opts.ComputeReferences = False
    opts.IncludeNonVisibleObjects = False
    owner_view = None
    if cad_elem.OwnerViewId != DB.ElementId.InvalidElementId:
        owner_view = doc.GetElement(cad_elem.OwnerViewId)
        if owner_view is not None:
            opts.View = owner_view

    curves = []
    _extract_curves_recursive(cad_elem.get_Geometry(opts), curves, max_curves=8000)
    if not curves:
        return 0, u"No convertible curves found"

    created_count = 0
    if owner_view is not None and getattr(owner_view, "SketchPlane", None) is not None:
        v_plane = owner_view.SketchPlane.GetPlane()
    elif owner_view is not None:
        v_plane = DB.Plane.CreateByNormalAndOrigin(owner_view.ViewDirection, owner_view.Origin)
    else:
        v_plane = None

    z_plane_cache = {}
    for crv in curves:
        try:
            new_crv_el = None
            if owner_view is not None and v_plane is not None:
                flat_crv = _project_curve_to_plane(crv, v_plane)
                if flat_crv is not None:
                    new_crv_el = doc.Create.NewDetailCurve(owner_view, flat_crv)
            else:
                p0 = crv.GetEndPoint(0)
                p1 = crv.GetEndPoint(1)
                if abs(p0.Z - p1.Z) < 1e-4:
                    z_key = round(p0.Z, 4)
                    sk_plane = z_plane_cache.get(z_key)
                    if sk_plane is None:
                        pl = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, DB.XYZ(0.0, 0.0, p0.Z))
                        sk_plane = DB.SketchPlane.Create(doc, pl)
                        z_plane_cache[z_key] = sk_plane
                else:
                    v_dir = (p1 - p0).Normalize()
                    ref_up = DB.XYZ.BasisX if abs(v_dir.DotProduct(DB.XYZ.BasisZ)) > 0.99 else DB.XYZ.BasisZ
                    norm = v_dir.CrossProduct(ref_up).Normalize()
                    pl = DB.Plane.CreateByNormalAndOrigin(norm, p0)
                    sk_plane = DB.SketchPlane.Create(doc, pl)
                new_crv_el = doc.Create.NewModelCurve(crv, sk_plane)

            if new_crv_el is not None:
                if line_style is not None:
                    try:
                        new_crv_el.LineStyle = line_style
                    except Exception:
                        pass
                created_count += 1
        except Exception:
            continue

    if delete_original and created_count > 0:
        if cad_elem.Pinned and unpin_if_needed:
            cad_elem.Pinned = False
        if not cad_elem.Pinned:
            doc.Delete(cad_elem.Id)

    return created_count, u"Converted ({} lines)".format(created_count)


def collect_project_line_styles():
    styles = {}
    try:
        lines_cat = doc.Settings.Categories.get_Item(DB.BuiltInCategory.OST_Lines)
        if lines_cat and lines_cat.SubCategories:
            for sub in lines_cat.SubCategories:
                sname = elem_name(sub, u"")
                if sname and not sname.upper().startswith(u"IMPORT"):
                    gs = sub.GetGraphicsStyle(DB.GraphicsStyleType.Projection)
                    if gs:
                        styles[sname] = gs
    except Exception:
        pass
    return styles


# ==============================================================================
# 4. WPF UI LAYOUT & DUAL THEME PALETTES
# ==============================================================================
THEMES = {
    "DARK": {
        "WinBg": "#0B1120", "HeaderBg": "#0F172A", "BarBg": "#111827",
        "CardBg": "#1E293B", "AltBg": "#162032", "SelBg": "#0369A1",
        "SelFg": "#FFFFFF", "Border": "#334155", "Text": "#F8FAFC",
        "Muted": "#94A3B8", "Accent": "#06B6D4", "AccentDark": "#0891B2",
        "Success": "#059669", "Danger": "#DC2626", "Warn": "#D97706", "InputBg": "#0F172A",
    },
    "LIGHT": {
        "WinBg": "#F1F5F9", "HeaderBg": "#FFFFFF", "BarBg": "#F8FAFC",
        "CardBg": "#FFFFFF", "AltBg": "#F8FAFC", "SelBg": "#BAE6FD",
        "SelFg": "#0F172A", "Border": "#CBD5E1", "Text": "#0F172A",
        "Muted": "#64748B", "Accent": "#0284C7", "AccentDark": "#0369A1",
        "Success": "#059669", "Danger": "#DC2626", "Warn": "#D97706", "InputBg": "#FFFFFF",
    },
}

WINDOW_XAML = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="P13 ImportCAD Manager — Pro Edition v2.1"
        Width="1280" Height="780" MinWidth="1020" MinHeight="600"
        WindowStartupLocation="CenterScreen"
        Background="{DynamicResource WinBg}" FontFamily="Segoe UI" FontSize="12"
        UseLayoutRounding="True" SnapsToDevicePixels="True">
    <Window.Resources>
        <SolidColorBrush x:Key="WinBg" Color="#0B1120"/>
        <SolidColorBrush x:Key="HeaderBg" Color="#0F172A"/>
        <SolidColorBrush x:Key="BarBg" Color="#111827"/>
        <SolidColorBrush x:Key="CardBg" Color="#1E293B"/>
        <SolidColorBrush x:Key="AltBg" Color="#162032"/>
        <SolidColorBrush x:Key="SelBg" Color="#0369A1"/>
        <SolidColorBrush x:Key="SelFg" Color="#FFFFFF"/>
        <SolidColorBrush x:Key="BorderBr" Color="#334155"/>
        <SolidColorBrush x:Key="TextBr" Color="#F8FAFC"/>
        <SolidColorBrush x:Key="MutedBr" Color="#94A3B8"/>
        <SolidColorBrush x:Key="AccentBr" Color="#06B6D4"/>
        <SolidColorBrush x:Key="AccentDarkBr" Color="#0891B2"/>
        <SolidColorBrush x:Key="SuccessBr" Color="#059669"/>
        <SolidColorBrush x:Key="DangerBr" Color="#DC2626"/>
        <SolidColorBrush x:Key="WarnBr" Color="#D97706"/>
        <SolidColorBrush x:Key="InputBg" Color="#0F172A"/>

        <Style x:Key="BtnStd" TargetType="Button">
            <Setter Property="Background" Value="{DynamicResource CardBg}"/>
            <Setter Property="Foreground" Value="{DynamicResource TextBr}"/>
            <Setter Property="BorderBrush" Value="{DynamicResource BorderBr}"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="10,4"/>
            <Setter Property="Height" Value="29"/>
            <Setter Property="Margin" Value="0,0,6,0"/>
            <Setter Property="Cursor" Value="Hand"/>
        </Style>
        <Style x:Key="BtnPrimary" TargetType="Button" BasedOn="{StaticResource BtnStd}">
            <Setter Property="Background" Value="{DynamicResource AccentDarkBr}"/>
            <Setter Property="Foreground" Value="#FFFFFF"/>
            <Setter Property="BorderBrush" Value="{DynamicResource AccentBr}"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
        </Style>
        <Style x:Key="BtnSuccess" TargetType="Button" BasedOn="{StaticResource BtnStd}">
            <Setter Property="Background" Value="{DynamicResource SuccessBr}"/>
            <Setter Property="Foreground" Value="#FFFFFF"/>
            <Setter Property="BorderBrush" Value="{DynamicResource SuccessBr}"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
        </Style>
        <Style x:Key="BtnWarn" TargetType="Button" BasedOn="{StaticResource BtnStd}">
            <Setter Property="Background" Value="{DynamicResource WarnBr}"/>
            <Setter Property="Foreground" Value="#FFFFFF"/>
            <Setter Property="BorderBrush" Value="{DynamicResource WarnBr}"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
        </Style>
        <Style x:Key="BtnDanger" TargetType="Button" BasedOn="{StaticResource BtnStd}">
            <Setter Property="Background" Value="{DynamicResource DangerBr}"/>
            <Setter Property="Foreground" Value="#FFFFFF"/>
            <Setter Property="BorderBrush" Value="{DynamicResource DangerBr}"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
        </Style>
    </Window.Resources>

    <Grid>
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="30"/>
        </Grid.RowDefinitions>

        <!-- HEADER BANNER & KPI SUMMARY -->
        <Border Grid.Row="0" Background="{DynamicResource HeaderBg}"
                BorderBrush="{DynamicResource BorderBr}" BorderThickness="0,0,0,1" Padding="18,11">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>
                <StackPanel VerticalAlignment="Center">
                    <StackPanel Orientation="Horizontal">
                        <TextBlock Text="P13 ImportCAD Manager" FontSize="16" FontWeight="Bold" Foreground="{DynamicResource TextBr}"/>
                        <Border Background="{DynamicResource AccentDarkBr}" CornerRadius="3" Padding="6,1" Margin="8,0,0,0" VerticalAlignment="Center">
                            <TextBlock Text="PRO v2.1" FontSize="9.5" FontWeight="Bold" Foreground="#FFFFFF"/>
                        </Border>
                    </StackPanel>
                    <TextBlock Name="lbl_kpi" Text="Scanning model..." FontSize="11.5" Foreground="{DynamicResource MutedBr}" Margin="0,3,0,0"/>
                </StackPanel>

                <StackPanel Grid.Column="1" Orientation="Horizontal" VerticalAlignment="Center">
                    <Button Name="btn_offline_unload" Content="Offline Unload (.RVT)..." Style="{StaticResource BtnStd}"
                            ToolTip="Pre-unloads all CAD Links inside any closed .RVT file on disk via TransmissionData for fast opening"/>
                    <Button Name="btn_export_csv" Content="Export Audit CSV" Style="{StaticResource BtnStd}"/>
                    <Button Name="btn_purge_junk" Content="Purge Orphan CADs &amp; IMPORT-*" Style="{StaticResource BtnWarn}"
                            ToolTip="Deletes unused CADLinkTypes (0 instances) and leftover IMPORT-* Line Patterns"/>
                    <Button Name="btn_theme" Content="Theme: Dark" Style="{StaticResource BtnStd}" Margin="0"/>
                </StackPanel>
            </Grid>
        </Border>

        <!-- SEARCH & FILTER BAR -->
        <Border Grid.Row="1" Background="{DynamicResource BarBg}"
                BorderBrush="{DynamicResource BorderBr}" BorderThickness="0,0,0,1" Padding="16,8">
            <WrapPanel VerticalAlignment="Center">
                <TextBlock Text="SEARCH:" FontSize="11" FontWeight="Bold" Foreground="{DynamicResource AccentBr}"
                           VerticalAlignment="Center" Margin="0,0,8,0"/>
                <TextBox Name="txt_search" Width="240" Height="28" Padding="8,0" VerticalContentAlignment="Center"
                         Background="{DynamicResource InputBg}" Foreground="{DynamicResource TextBr}"
                         BorderBrush="{DynamicResource BorderBr}" Margin="0,0,6,0"
                         ToolTip="Filter by CAD Name, Owner View, Workset, Path, or Element ID"/>
                <Button Name="btn_clear_search" Content="Clear" Style="{StaticResource BtnStd}" Padding="9,4"/>

                <TextBlock Text="FILTER:" FontSize="11" FontWeight="Bold" Foreground="{DynamicResource AccentBr}"
                           VerticalAlignment="Center" Margin="12,0,8,0"/>
                <ComboBox Name="cb_filter" Width="210" Height="28" VerticalContentAlignment="Center" Margin="0,0,14,0"/>

                <CheckBox Name="chk_auto_unpin" Content="Auto-Unpin Locked CADs" IsChecked="True"
                          Foreground="{DynamicResource TextBr}" VerticalAlignment="Center" Margin="0,0,14,0"/>
                <CheckBox Name="chk_purge_type" Content="Also Purge Unused CADLinkType on Delete" IsChecked="True"
                          Foreground="{DynamicResource TextBr}" VerticalAlignment="Center"/>
            </WrapPanel>
        </Border>

        <!-- MAIN DATAGRID -->
        <Border Grid.Row="2" Margin="14,10,14,8" Background="{DynamicResource CardBg}"
                BorderBrush="{DynamicResource BorderBr}" BorderThickness="1" CornerRadius="4">
            <DataGrid Name="dg_cad" AutoGenerateColumns="False" IsReadOnly="True"
                      CanUserAddRows="False" CanUserDeleteRows="False"
                      SelectionMode="Extended" SelectionUnit="FullRow"
                      GridLinesVisibility="All" HorizontalGridLinesBrush="{DynamicResource BorderBr}"
                      VerticalGridLinesBrush="{DynamicResource BorderBr}"
                      Background="{DynamicResource CardBg}" RowBackground="{DynamicResource CardBg}"
                      AlternatingRowBackground="{DynamicResource AltBg}" Foreground="{DynamicResource TextBr}"
                      RowHeight="28" ColumnHeaderHeight="32" BorderThickness="0" HeadersVisibility="Column">
                <DataGrid.ColumnHeaderStyle>
                    <Style TargetType="DataGridColumnHeader">
                        <Setter Property="Background" Value="{DynamicResource HeaderBg}"/>
                        <Setter Property="Foreground" Value="{DynamicResource AccentBr}"/>
                        <Setter Property="FontWeight" Value="SemiBold"/>
                        <Setter Property="Padding" Value="9,0"/>
                        <Setter Property="BorderBrush" Value="{DynamicResource BorderBr}"/>
                        <Setter Property="BorderThickness" Value="0,0,1,1"/>
                    </Style>
                </DataGrid.ColumnHeaderStyle>
                <DataGrid.CellStyle>
                    <Style TargetType="DataGridCell">
                        <Setter Property="Padding" Value="8,0"/>
                        <Setter Property="BorderThickness" Value="0"/>
                        <Setter Property="Template">
                            <Setter.Value>
                                <ControlTemplate TargetType="DataGridCell">
                                    <Border Background="{TemplateBinding Background}" Padding="{TemplateBinding Padding}">
                                        <ContentPresenter VerticalAlignment="Center"/>
                                    </Border>
                                </ControlTemplate>
                            </Setter.Value>
                        </Setter>
                        <Style.Triggers>
                            <Trigger Property="IsSelected" Value="True">
                                <Setter Property="Background" Value="{DynamicResource SelBg}"/>
                                <Setter Property="Foreground" Value="{DynamicResource SelFg}"/>
                            </Trigger>
                        </Style.Triggers>
                    </Style>
                </DataGrid.CellStyle>
                <DataGrid.Columns>
                    <DataGridTextColumn Header="ID" Binding="{Binding [ElementID]}" Width="85"/>
                    <DataGridTextColumn Header="CAD Type" Binding="{Binding [Kind]}" Width="120"/>
                    <DataGridTextColumn Header="CAD Name" Binding="{Binding [Name]}" Width="1.5*"/>
                    <DataGridTextColumn Header="Owner View" Binding="{Binding [ViewName]}" Width="1.25*"/>
                    <DataGridTextColumn Header="Scope / Type" Binding="{Binding [ViewType]}" Width="110"/>
                    <DataGridTextColumn Header="Pinned" Binding="{Binding [Pinned]}" Width="58"/>
                    <DataGridTextColumn Header="Workset" Binding="{Binding [Workset]}" Width="115"/>
                    <DataGridTextColumn Header="Status" Binding="{Binding [Status]}" Width="125"/>
                    <DataGridTextColumn Header="Source Path" Binding="{Binding [Path]}" Width="1.8*"/>
                </DataGrid.Columns>
            </DataGrid>
        </Border>

        <!-- ROW 3: CAD LINK MANAGEMENT BAR (RELOAD / RELINK / UNLOAD) -->
        <Border Grid.Row="3" Background="{DynamicResource HeaderBg}"
                BorderBrush="{DynamicResource BorderBr}" BorderThickness="0,1,0,0" Padding="14,8">
            <WrapPanel VerticalAlignment="Center">
                <TextBlock Text="CAD LINKS CONTROL:" FontSize="11" FontWeight="Bold"
                           Foreground="{DynamicResource AccentBr}" VerticalAlignment="Center" Margin="0,0,10,0"/>
                <Button Name="btn_reload_sel" Content="Reload Selected Links" Style="{StaticResource BtnSuccess}"
                        ToolTip="Reloads selected CAD Links from disk and restores parked/hidden visibility while keeping V/G layer overrides"/>
                <Button Name="btn_reload_all" Content="Reload All CAD Links" Style="{StaticResource BtnStd}"
                        ToolTip="Reloads every CAD Link in the project and restores parked links"/>
                <Button Name="btn_relink_from" Content="Relink From..." Style="{StaticResource BtnPrimary}"
                        ToolTip="Select a new .DWG file path for a moved or missing CAD Link (CADLinkType.LoadFrom)"/>
                <Button Name="btn_unload_sel" Content="Unload / Park Selected Links" Style="{StaticResource BtnWarn}"
                        ToolTip="Parks selected CAD Links onto a hidden Workset and hides them in views without losing coordinates or layer overrides"/>
                <Button Name="btn_unload_all" Content="Unload / Park All Links" Style="{StaticResource BtnStd}"
                        ToolTip="Parks all CAD Links in the active session so views stay clean and fast"/>
            </WrapPanel>
        </Border>

        <!-- ROW 4: SELECTION, CLEAN LINE CONVERTER & DELETE TOOLBAR -->
        <Border Grid.Row="4" Background="{DynamicResource BarBg}"
                BorderBrush="{DynamicResource BorderBr}" BorderThickness="0,1,0,0" Padding="14,9">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="Auto"/>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>

                <StackPanel Grid.Column="0" Orientation="Horizontal" VerticalAlignment="Center">
                    <Button Name="btn_sel_all" Content="Select All" Style="{StaticResource BtnStd}"/>
                    <Button Name="btn_sel_none" Content="Clear Sel" Style="{StaticResource BtnStd}"/>
                    <Button Name="btn_zoom" Content="Zoom &amp; Select" Style="{StaticResource BtnPrimary}"
                            ToolTip="Opens host view, selects the CAD instance, and zooms to fit (Double-click row)"/>
                </StackPanel>

                <StackPanel Grid.Column="2" Orientation="Horizontal" VerticalAlignment="Center">
                    <TextBlock Text="Line Style:" Foreground="{DynamicResource MutedBr}" VerticalAlignment="Center" Margin="0,0,6,0"/>
                    <ComboBox Name="cb_linestyle" Width="145" Height="28" VerticalContentAlignment="Center" Margin="0,0,8,0"
                              ToolTip="Target Revit Line Style when converting CAD geometry to clean lines"/>
                    <Button Name="btn_convert_sel" Content="Convert Sel to Clean Lines" Style="{StaticResource BtnWarn}"
                            ToolTip="Extracts CAD curves into clean Revit Detail/Model Lines and removes the CAD import"/>
                    <Button Name="btn_del_sel" Content="Delete Selected" Style="{StaticResource BtnDanger}"/>
                    <Button Name="btn_del_imports" Content="Delete All Embedded Imports" Style="{StaticResource BtnDanger}"
                            ToolTip="Safely removes all Embedded CAD Imports while keeping CAD Links intact"/>
                    <Button Name="btn_refresh" Content="Refresh" Style="{StaticResource BtnStd}" Margin="0"/>
                </StackPanel>
            </Grid>
        </Border>

        <!-- STATUS & PROGRESS BAR -->
        <Border Grid.Row="5" Background="{DynamicResource HeaderBg}"
                BorderBrush="{DynamicResource BorderBr}" BorderThickness="0,1,0,0" Padding="14,0">
            <Grid>
                <Grid.ColumnDefinitions>
                    <ColumnDefinition Width="*"/>
                    <ColumnDefinition Width="220"/>
                </Grid.ColumnDefinitions>
                <TextBlock Name="lbl_status" Text="Ready — Double-click any row to locate in Revit."
                           Foreground="{DynamicResource MutedBr}" VerticalAlignment="Center" FontSize="11.5"/>
                <ProgressBar Name="pb_main" Grid.Column="1" Height="12" Minimum="0" Maximum="100" Value="0"
                             VerticalAlignment="Center"/>
            </Grid>
        </Border>
    </Grid>
</Window>
"""


# ==============================================================================
# 5. CONTROLLER
# ==============================================================================
class ImportCADManagerPro(object):
    def __init__(self):
        self.win = XamlReader.Parse(WINDOW_XAML)
        try:
            hwnd = HOST_APP.uiapp.MainWindowHandle if HOST_APP else System.IntPtr.Zero
            if hwnd != System.IntPtr.Zero:
                WindowInteropHelper(self.win).Owner = hwnd
        except Exception:
            pass

        self.brush_conv = BrushConverter()
        self.theme = to_text(config.get_option(THEME_CFG_KEY, "DARK")).upper()
        if self.theme not in THEMES:
            self.theme = "DARK"

        self.records = []
        self.dt = None
        self.line_styles = collect_project_line_styles()

        self._bind_controls()
        self.apply_theme(self.theme)
        self.scan_model()

    def _brush(self, code):
        return self.brush_conv.ConvertFromString(code)

    def _bind_controls(self):
        w = self.win
        self.lbl_kpi = w.FindName("lbl_kpi")
        self.btn_offline_unload = w.FindName("btn_offline_unload")
        self.btn_export_csv = w.FindName("btn_export_csv")
        self.btn_purge_junk = w.FindName("btn_purge_junk")
        self.btn_theme = w.FindName("btn_theme")

        self.txt_search = w.FindName("txt_search")
        self.btn_clear_search = w.FindName("btn_clear_search")
        self.cb_filter = w.FindName("cb_filter")
        self.chk_auto_unpin = w.FindName("chk_auto_unpin")
        self.chk_purge_type = w.FindName("chk_purge_type")

        self.dg_cad = w.FindName("dg_cad")
        self.btn_reload_sel = w.FindName("btn_reload_sel")
        self.btn_reload_all = w.FindName("btn_reload_all")
        self.btn_relink_from = w.FindName("btn_relink_from")
        self.btn_unload_sel = w.FindName("btn_unload_sel")
        self.btn_unload_all = w.FindName("btn_unload_all")

        self.btn_sel_all = w.FindName("btn_sel_all")
        self.btn_sel_none = w.FindName("btn_sel_none")
        self.btn_zoom = w.FindName("btn_zoom")
        self.cb_linestyle = w.FindName("cb_linestyle")
        self.btn_convert_sel = w.FindName("btn_convert_sel")
        self.btn_del_sel = w.FindName("btn_del_sel")
        self.btn_del_imports = w.FindName("btn_del_imports")
        self.btn_refresh = w.FindName("btn_refresh")

        self.lbl_status = w.FindName("lbl_status")
        self.pb_main = w.FindName("pb_main")

        for f_opt in (
            "All CAD Elements",
            "Embedded Imports Only (High Risk)",
            "CAD Links Only",
            "Unloaded / Parked Links Only",
            "Missing External Files",
            "Active View Only",
            "3D / Model-Wide CADs Only",
            "Pinned CADs Only",
        ):
            self.cb_filter.Items.Add(f_opt)
        self.cb_filter.SelectedIndex = 0

        self.cb_linestyle.Items.Add("<Default Thin Lines>")
        for sname in sorted(self.line_styles.keys()):
            self.cb_linestyle.Items.Add(sname)
        self.cb_linestyle.SelectedIndex = 0

        self.btn_theme.Click += self._on_toggle_theme
        self.btn_offline_unload.Click += self.offline_unload_rvt_click
        self.btn_export_csv.Click += self.export_audit_csv
        self.btn_purge_junk.Click += self.purge_orphans_and_patterns

        self.txt_search.TextChanged += lambda _s, _a: self.apply_view_filter()
        self.btn_clear_search.Click += self._on_clear_search
        self.cb_filter.SelectionChanged += lambda _s, _a: self.apply_view_filter()

        self.dg_cad.SelectionChanged += lambda _s, _a: self.update_status_counts()
        self.dg_cad.MouseDoubleClick += lambda _s, _a: self.zoom_to_selected()

        self.btn_reload_sel.Click += self.reload_selected_links_click
        self.btn_reload_all.Click += self.reload_all_links_click
        self.btn_relink_from.Click += self.relink_from_click
        self.btn_unload_sel.Click += self.unload_selected_links_click
        self.btn_unload_all.Click += self.unload_all_links_click

        self.btn_sel_all.Click += lambda _s, _a: self.dg_cad.SelectAll()
        self.btn_sel_none.Click += lambda _s, _a: self.dg_cad.UnselectAll()
        self.btn_zoom.Click += lambda _s, _a: self.zoom_to_selected()
        self.btn_convert_sel.Click += self.convert_selected_click
        self.btn_del_sel.Click += self.delete_selected_click
        self.btn_del_imports.Click += self.delete_all_embedded_imports_click
        self.btn_refresh.Click += lambda _s, _a: self.scan_model()
        self.win.PreviewKeyDown += self._on_keydown

    def _on_keydown(self, _sender, args):
        k = args.Key
        if k == System.Windows.Input.Key.F5:
            self.scan_model()
            args.Handled = True
        elif k == System.Windows.Input.Key.Escape:
            if self.txt_search.Text:
                self._on_clear_search(None, None)
                args.Handled = True

    def _on_clear_search(self, _s, _a):
        self.txt_search.Text = u""
        self.cb_filter.SelectedIndex = 0
        self.apply_view_filter()

    def _on_toggle_theme(self, _s, _a):
        self.theme = "LIGHT" if self.theme == "DARK" else "DARK"
        config.set_option(THEME_CFG_KEY, self.theme)
        script.save_config()
        self.apply_theme(self.theme)

    def apply_theme(self, name):
        p = THEMES[name]
        r = self.win.Resources
        r["WinBg"] = self._brush(p["WinBg"])
        r["HeaderBg"] = self._brush(p["HeaderBg"])
        r["BarBg"] = self._brush(p["BarBg"])
        r["CardBg"] = self._brush(p["CardBg"])
        r["AltBg"] = self._brush(p["AltBg"])
        r["SelBg"] = self._brush(p["SelBg"])
        r["SelFg"] = self._brush(p["SelFg"])
        r["BorderBr"] = self._brush(p["Border"])
        r["TextBr"] = self._brush(p["Text"])
        r["MutedBr"] = self._brush(p["Muted"])
        r["AccentBr"] = self._brush(p["Accent"])
        r["AccentDarkBr"] = self._brush(p["AccentDark"])
        r["SuccessBr"] = self._brush(p["Success"])
        r["DangerBr"] = self._brush(p["Danger"])
        r["WarnBr"] = self._brush(p["Warn"])
        r["InputBg"] = self._brush(p["InputBg"])
        self.btn_theme.Content = u"Theme: Dark" if name == "DARK" else u"Theme: Light"

    # ------------------------------------------------------------------
    # Model Scanning & Filtering
    # ------------------------------------------------------------------
    def scan_model(self):
        self.records = []
        active_vid = eid_int(doc.ActiveView.Id) if doc.ActiveView else -1

        instances = list(
            DB.FilteredElementCollector(doc)
            .OfClass(DB.ImportInstance)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        cad_types = list(DB.FilteredElementCollector(doc).OfClass(DB.CADLinkType).ToElements())
        used_type_ids = set(eid_int(c.GetTypeId()) for c in instances)
        orphan_types = [t for t in cad_types if eid_int(t.Id) not in used_type_ids]

        import_patterns = [
            lp for lp in DB.FilteredElementCollector(doc).OfClass(DB.LinePatternElement)
            if elem_name(lp, u"").upper().startswith(u"IMPORT")
        ]

        dt = DataTable("CADItems")
        for col in (
            "ElementID", "Kind", "Name", "ViewName", "ViewType",
            "Pinned", "Workset", "Status", "Path", "OwnerViewID", "SearchBlob"
        ):
            dt.Columns.Add(col, System.String)

        imp_cnt = 0
        lnk_cnt = 0
        unloaded_cnt = 0
        for cad in instances:
            cid = eid_int(cad.Id)
            ws_name = workset_label(cad)
            name, kind, f_status, path_str = resolve_cad_info(cad, ws_name=ws_name)
            is_linked = (kind == u"CAD Link")
            if is_linked:
                lnk_cnt += 1
                if f_status in (u"Unloaded", u"Parked (Hidden)"):
                    unloaded_cnt += 1
            else:
                imp_cnt += 1

            owner_vid = eid_int(cad.OwnerViewId) if cad.OwnerViewId != DB.ElementId.InvalidElementId else -1
            v_name = u"Model-Wide (3D)"
            v_type = u"3D / All Views"
            if owner_vid != -1:
                vw = doc.GetElement(cad.OwnerViewId)
                if vw:
                    v_name = elem_name(vw, u"View")
                    v_type = to_text(vw.ViewType)

            pinned_str = u"Yes" if cad.Pinned else u"No"
            lock_by = checkout_owner(cad.Id)
            status_str = u"Locked ({})".format(lock_by) if lock_by else f_status

            rec = {
                "id": cid,
                "type_id": eid_int(cad.GetTypeId()),
                "is_linked": is_linked,
                "owner_vid": owner_vid,
                "in_active": (owner_vid == active_vid),
                "pinned": bool(cad.Pinned),
                "name": name,
                "kind": kind,
                "view_name": v_name,
                "view_type": v_type,
                "workset": ws_name,
                "status": status_str,
                "path": path_str,
            }
            self.records.append(rec)

            row = dt.NewRow()
            row["ElementID"] = str(cid)
            row["Kind"] = kind
            row["Name"] = name
            row["ViewName"] = v_name
            row["ViewType"] = v_name if owner_vid == -1 else v_type
            row["Pinned"] = pinned_str
            row["Workset"] = ws_name
            row["Status"] = status_str
            row["Path"] = path_str
            row["OwnerViewID"] = str(owner_vid)
            row["SearchBlob"] = u"{} | {} | {} | {} | {} | {} | {}".format(
                cid, kind, name, v_name, ws_name, status_str, path_str
            ).lower()
            dt.Rows.Add(row)

        self.dt = dt
        self.lbl_kpi.Text = (
            u"Total: {}  |  Embedded Imports: {}  |  CAD Links: {} (Unloaded/Parked: {})  "
            u"|  Orphan CAD Types: {}  |  IMPORT-* Patterns: {}".format(
                len(instances), imp_cnt, lnk_cnt, unloaded_cnt, len(orphan_types), len(import_patterns)
            )
        )
        self.apply_view_filter()

    def apply_view_filter(self):
        if self.dt is None:
            return
        q = to_text(self.txt_search.Text).strip().lower().replace(u"'", u"''")
        f_idx = self.cb_filter.SelectedIndex
        active_vid = str(eid_int(doc.ActiveView.Id)) if doc.ActiveView else "-999"

        clauses = []
        if q:
            clauses.append(u"SearchBlob LIKE '%{}%'".format(q))
        if f_idx == 1:
            clauses.append(u"Kind = 'Embedded Import'")
        elif f_idx == 2:
            clauses.append(u"Kind = 'CAD Link'")
        elif f_idx == 3:
            clauses.append(u"(Status = 'Unloaded' OR Status = 'Parked (Hidden)')")
        elif f_idx == 4:
            clauses.append(u"Status = 'Missing File'")
        elif f_idx == 5:
            clauses.append(u"OwnerViewID = '{}'".format(active_vid))
        elif f_idx == 6:
            clauses.append(u"OwnerViewID = '-1'")
        elif f_idx == 7:
            clauses.append(u"Pinned = 'Yes'")

        dv = self.dt.DefaultView
        dv.RowFilter = u" AND ".join(clauses)
        self.dg_cad.ItemsSource = dv
        self.update_status_counts()

    def update_status_counts(self):
        total = len(self.records)
        shown = self.dg_cad.Items.Count if self.dg_cad.Items else 0
        sel = self.dg_cad.SelectedItems.Count if self.dg_cad.SelectedItems else 0
        self.lbl_status.Text = u"Total: {}  |  Shown: {}  |  Selected: {}  (Double-click row to Zoom & Select)".format(
            total, shown, sel
        )

    def _selected_ids(self):
        ids = []
        for row_view in self.dg_cad.SelectedItems:
            try:
                ids.append(int(row_view["ElementID"]))
            except Exception:
                pass
        return ids

    # ------------------------------------------------------------------
    # Reload / Relink From / Unload (Live Park & Offline RVT)
    # ------------------------------------------------------------------
    def _run_reload_on_ids(self, id_list):
        cads = [doc.GetElement(make_eid(cid)) for cid in id_list]
        cads = [c for c in cads if c is not None]
        if not cads:
            forms.alert("No CAD Link instances found to reload.", title="Reload CAD Links")
            return

        views_cache = candidate_views_for_hide()
        tg = DB.TransactionGroup(doc, "P13 Reload CAD Links")
        tg.Start()
        t = DB.Transaction(doc, "Reload & Unpark CAD Links")
        t.Start()
        try:
            reloaded_cnt, unparked_cnt, errs = reload_and_unpark_cad_links(cads, views_cache)
            t.Commit()
            tg.Assimilate()
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            tg.RollBack()
            forms.alert("Reload failed:\n{}".format(ex), title="Reload CAD Links")
            return

        self.scan_model()
        msg = "Reloaded {} CAD Link type(s) and restored visibility on {} parked instance(s).".format(
            reloaded_cnt, unparked_cnt
        )
        if errs:
            msg += "\n\nNotes / Warnings:\n" + "\n".join(errs[:10])
        forms.alert(msg, title="Reload CAD Links")

    def reload_selected_links_click(self, _s, _a):
        ids = self._selected_ids()
        if not ids:
            forms.alert("Select one or more CAD Link rows to reload.", title="Reload CAD Links")
            return
        self._run_reload_on_ids(ids)

    def reload_all_links_click(self, _s, _a):
        link_ids = [r["id"] for r in self.records if r["is_linked"]]
        if not link_ids:
            forms.alert("No CAD Links exist in this model.", title="Reload CAD Links")
            return
        self._run_reload_on_ids(link_ids)

    def relink_from_click(self, _s, _a):
        ids = self._selected_ids()
        if not ids:
            forms.alert("Select a CAD Link row to relink to a new DWG file.", title="Relink CAD From...")
            return
        cad = doc.GetElement(make_eid(ids[0]))
        cad_type = doc.GetElement(cad.GetTypeId()) if cad else None
        if cad_type is None or not cad_type.IsExternalFileReference():
            forms.alert(
                "The selected item is an Embedded CAD Import, not a CAD Link.\n"
                "Only linked CAD files support 'Relink From...'.",
                title="Relink CAD From...",
            )
            return

        dlg = OpenFileDialog()
        dlg.Title = "Select Replacement CAD File for '{}'".format(elem_name(cad_type))
        dlg.Filter = "AutoCAD DWG Files (*.dwg)|*.dwg|All CAD Files (*.dwg;*.dxf;*.dgn)|*.dwg;*.dxf;*.dgn"
        prev_dir = to_text(config.get_option(LAST_DIR_CFG_KEY, u""))
        if prev_dir and os.path.isdir(prev_dir):
            dlg.InitialDirectory = prev_dir
        if not dlg.ShowDialog():
            return

        new_path = dlg.FileName
        with revit.Transaction("P13 Relink CAD From File"):
            try:
                res = cad_type.LoadFrom(new_path)
                ok = (res is None or res.LoadResult == DB.LinkLoadResultType.LinkLoaded)
            except Exception as ex:
                forms.alert("Could not relink CAD file:\n{}".format(ex), title="Relink Failed")
                return

        self.scan_model()
        if ok:
            forms.alert("Successfully relinked '{}' to:\n{}".format(elem_name(cad_type), new_path), title="Relink Complete")
        else:
            forms.alert("Relink finished with status: {}".format(res.LoadResult), title="Relink Status")

    def _run_unload_on_ids(self, id_list):
        cads = [doc.GetElement(make_eid(cid)) for cid in id_list]
        cads = [c for c in cads if c is not None]
        if not cads:
            forms.alert("No CAD Link instances found to unload/park.", title="Unload CAD Links")
            return

        mode_desc = (
            "• Move to non-visible Workset '{}' (remembers original Workset)\n"
            "• Hide instances in views while preserving coordinates & layer V/G overrides"
            if doc.IsWorkshared else
            "• Hide CAD Link instances across views while preserving coordinates & layer V/G overrides"
        ).format(UNLOADED_WORKSET_NAME)

        prompt = (
            "Unload / Park {} CAD Link instance(s) in the active session?\n\n"
            "{}\n\n"
            "(Click 'Reload Links' anytime to restore them in one click.)"
        ).format(len(cads), mode_desc)
        if not forms.alert(prompt, title="Unload / Park CAD Links", yes=True, no=True):
            return

        views_cache = candidate_views_for_hide()
        tg = DB.TransactionGroup(doc, "P13 Unload / Park CAD Links")
        tg.Start()
        t = DB.Transaction(doc, "Park & Hide CAD Links")
        t.Start()
        try:
            parked_cnt, skipped = park_unload_cad_instances(cads, views_cache)
            t.Commit()
            tg.Assimilate()
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            tg.RollBack()
            forms.alert("Unload / Park failed:\n{}".format(ex), title="Unload CAD Links")
            return

        self.scan_model()
        msg = "Parked / Unloaded {} CAD Link instance(s).".format(parked_cnt)
        if skipped:
            msg += "\n\nSkipped:\n" + "\n".join(skipped[:10])
        forms.alert(msg, title="Unload CAD Links")

    def unload_selected_links_click(self, _s, _a):
        ids = self._selected_ids()
        if not ids:
            forms.alert("Select one or more CAD Link rows to unload/park.", title="Unload CAD Links")
            return
        self._run_unload_on_ids(ids)

    def unload_all_links_click(self, _s, _a):
        link_ids = [r["id"] for r in self.records if r["is_linked"]]
        if not link_ids:
            forms.alert("No CAD Links exist in this model.", title="Unload CAD Links")
            return
        self._run_unload_on_ids(link_ids)

    def offline_unload_rvt_click(self, _s, _a):
        info = (
            "Offline CAD Unloader sets all CAD Links inside a CLOSED .RVT file to 'Unloaded' "
            "via Revit TransmissionData (without opening the model).\n\n"
            "Note: For workshared Central files, TransmissionData marks the file as transmitted "
            "until saved again. Use primarily on standalone or detached .RVT files.\n\n"
            "Select a closed .RVT file now?"
        )
        if not forms.alert(info, title="Offline Unload CAD Links (.RVT)", yes=True, no=True):
            return

        dlg = OpenFileDialog()
        dlg.Title = "Select Closed Revit Project (.RVT) to Unload All CAD Links"
        dlg.Filter = "Revit Project Files (*.rvt)|*.rvt"
        if not dlg.ShowDialog():
            return

        try:
            cnt, err = offline_unload_cads_in_rvt(dlg.FileName)
            if err:
                forms.alert(err, title="Offline Unload")
            elif cnt == 0:
                forms.alert("No external CAD Links were found in:\n{}".format(dlg.FileName), title="Offline Unload")
            else:
                forms.alert(
                    "Set {} CAD Link(s) to 'Unloaded' inside:\n{}\n\n"
                    "Next time you open this file in Revit, all CAD Links will remain unloaded for fast startup.".format(
                        cnt, dlg.FileName
                    ),
                    title="Offline Unload Complete",
                )
        except Exception as ex:
            forms.alert("Failed to update TransmissionData (ensure the .RVT file is closed):\n{}".format(ex), title="Error")

    # ------------------------------------------------------------------
    # Locate / Convert / Delete / Purge / Export CSV
    # ------------------------------------------------------------------
    def zoom_to_selected(self):
        ids = self._selected_ids()
        if not ids:
            forms.alert("Please select a CAD row first.", title="ImportCAD Manager")
            return
        target_eid = make_eid(ids[0])
        cad = doc.GetElement(target_eid)
        if cad is None:
            self.scan_model()
            return
        try:
            if cad.OwnerViewId != DB.ElementId.InvalidElementId:
                owner_vw = doc.GetElement(cad.OwnerViewId)
                if owner_vw is not None and eid_int(doc.ActiveView.Id) != eid_int(owner_vw.Id):
                    uidoc.ActiveView = owner_vw
            uidoc.Selection.SetElementIds(List[DB.ElementId]([target_eid]))
            uidoc.ShowElements(target_eid)
            self.lbl_status.Text = u"Located & selected CAD ID {} in Revit.".format(ids[0])
        except Exception as ex:
            forms.alert("Could not switch/zoom view automatically:\n{}".format(ex), title="ImportCAD Manager")

    def convert_selected_click(self, _s, _a):
        ids = self._selected_ids()
        if not ids:
            forms.alert("Select one or more CAD rows to convert.", title="ImportCAD Manager")
            return
        chosen_style_name = to_text(self.cb_linestyle.SelectedItem)
        target_gs = self.line_styles.get(chosen_style_name)
        unpin = bool(self.chk_auto_unpin.IsChecked)

        msg = (
            "Convert {} selected CAD item(s) into clean Revit Detail/Model Lines?\n\n"
            "• Target Line Style: {}\n"
            "• Original CAD instance will be removed after line creation.\n"
            "• Zero 'IMPORT-*' junk line styles will be added."
        ).format(len(ids), chosen_style_name)
        if not forms.alert(msg, title="Smart Convert CAD to Clean Lines", yes=True, no=True):
            return

        total_lines = 0
        converted_cads = 0
        skipped = []
        self.pb_main.Maximum = max(1, len(ids))
        self.pb_main.Value = 0

        tg = DB.TransactionGroup(doc, "P13 Convert CAD to Clean Lines")
        tg.Start()
        t = DB.Transaction(doc, "Convert CAD Geometry")
        opts = t.GetFailureHandlingOptions()
        try:
            opts.SetFailuresPreprocessor(SilentFailuresPreprocessor())
            t.SetFailureHandlingOptions(opts)
        except Exception:
            pass
        t.Start()
        try:
            for idx, cid in enumerate(ids, 1):
                cad = doc.GetElement(make_eid(cid))
                if cad is not None:
                    cnt, reason = convert_cad_to_clean_lines(
                        cad, line_style=target_gs, delete_original=True, unpin_if_needed=unpin
                    )
                    if cnt > 0:
                        total_lines += cnt
                        converted_cads += 1
                    else:
                        skipped.append(u"ID {}: {}".format(cid, reason))
                self.pb_main.Value = idx
            t.Commit()
            tg.Assimilate()
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            tg.RollBack()
            forms.alert("Conversion failed and was rolled back:\n{}".format(ex), title="ImportCAD Manager")
            return

        self.scan_model()
        summary = "Converted {} CAD item(s) into {} clean Revit line(s).".format(converted_cads, total_lines)
        if skipped:
            summary += "\n\nSkipped:\n" + "\n".join(skipped[:10])
        forms.alert(summary, title="ImportCAD Manager")

    def _delete_cad_ids(self, id_list, confirm_title):
        if not id_list:
            forms.alert("No CAD items matched for deletion.", title="ImportCAD Manager")
            return
        purge_types = bool(self.chk_purge_type.IsChecked)
        unpin = bool(self.chk_auto_unpin.IsChecked)
        prompt = "Delete {} CAD instance(s)?\n• Auto-Unpin: {}\n• Also Purge Unused CADLinkType: {}".format(
            len(id_list), "Yes" if unpin else "No", "Yes" if purge_types else "No"
        )
        if not forms.alert(prompt, title=confirm_title, yes=True, no=True):
            return

        deleted = 0
        skipped = []
        candidate_type_ids = set()
        self.pb_main.Maximum = max(1, len(id_list))
        self.pb_main.Value = 0

        tg = DB.TransactionGroup(doc, "P13 Delete CAD Imports")
        tg.Start()
        t = DB.Transaction(doc, "Delete CAD Instances")
        t.Start()
        try:
            for idx, cid in enumerate(id_list, 1):
                eid = make_eid(cid)
                cad = doc.GetElement(eid)
                if cad is None:
                    continue
                lock_by = checkout_owner(eid)
                if lock_by:
                    skipped.append(u"ID {} (Locked by {})".format(cid, lock_by))
                    continue
                if cad.Pinned:
                    if unpin:
                        cad.Pinned = False
                    else:
                        skipped.append(u"ID {} (Pinned)".format(cid))
                        continue
                tid = eid_int(cad.GetTypeId())
                if tid != -1:
                    candidate_type_ids.add(tid)
                doc.Delete(eid)
                deleted += 1
                self.pb_main.Value = idx

            purged_types = 0
            if purge_types and candidate_type_ids:
                remaining_type_ids = set(
                    eid_int(c.GetTypeId())
                    for c in DB.FilteredElementCollector(doc)
                    .OfClass(DB.ImportInstance)
                    .WhereElementIsNotElementType()
                )
                for tid in candidate_type_ids:
                    if tid not in remaining_type_ids:
                        t_eid = make_eid(tid)
                        if doc.GetElement(t_eid) is not None and not checkout_owner(t_eid):
                            try:
                                doc.Delete(t_eid)
                                purged_types += 1
                            except Exception:
                                pass
            t.Commit()
            tg.Assimilate()
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            tg.RollBack()
            forms.alert("Delete failed and was rolled back:\n{}".format(ex), title="ImportCAD Manager")
            return

        self.scan_model()
        msg = "Deleted {} CAD instance(s) and purged {} unused CADLinkType(s).".format(deleted, purged_types)
        if skipped:
            msg += "\n\nSkipped:\n" + "\n".join(skipped[:10])
        forms.alert(msg, title="ImportCAD Manager")

    def delete_selected_click(self, _s, _a):
        ids = self._selected_ids()
        if not ids:
            forms.alert("Select one or more CAD rows first.", title="ImportCAD Manager")
            return
        self._delete_cad_ids(ids, "Delete Selected CADs")

    def delete_all_embedded_imports_click(self, _s, _a):
        imp_ids = [r["id"] for r in self.records if not r["is_linked"]]
        if not imp_ids:
            forms.alert("Great news — zero Embedded CAD Imports exist in this model!", title="ImportCAD Manager")
            return
        self._delete_cad_ids(imp_ids, "Delete All Embedded CAD Imports")

    def purge_orphans_and_patterns(self, _s, _a):
        used_type_ids = set(
            eid_int(c.GetTypeId())
            for c in DB.FilteredElementCollector(doc)
            .OfClass(DB.ImportInstance)
            .WhereElementIsNotElementType()
        )
        orphan_types = [
            t for t in DB.FilteredElementCollector(doc).OfClass(DB.CADLinkType)
            if eid_int(t.Id) not in used_type_ids and not checkout_owner(t.Id)
        ]
        import_pats = [
            lp for lp in DB.FilteredElementCollector(doc).OfClass(DB.LinePatternElement)
            if elem_name(lp, u"").upper().startswith(u"IMPORT") and not checkout_owner(lp.Id)
        ]
        if not orphan_types and not import_pats:
            forms.alert("Model is already clean — 0 orphan CAD types and 0 IMPORT-* line patterns found.", title="Purge CAD Junk")
            return

        msg = (
            "Found CAD junk in project:\n"
            "• Orphan CADLinkTypes (0 instances): {}\n"
            "• 'IMPORT-*' Line Patterns: {}\n\n"
            "Purge all of them in a single Undoable step?"
        ).format(len(orphan_types), len(import_pats))
        if not forms.alert(msg, title="Purge Orphan CADs & IMPORT-* Patterns", yes=True, no=True):
            return

        del_types = 0
        del_pats = 0
        with revit.Transaction("P13 Purge Orphan CADs & IMPORT Patterns"):
            for ot in orphan_types:
                try:
                    doc.Delete(ot.Id)
                    del_types += 1
                except Exception:
                    pass
            for lp in import_pats:
                try:
                    doc.Delete(lp.Id)
                    del_pats += 1
                except Exception:
                    pass

        self.scan_model()
        forms.alert(
            "Purged {} orphan CADLinkType(s) and {} 'IMPORT-*' Line Pattern(s).".format(del_types, del_pats),
            title="Purge Complete",
        )

    def export_audit_csv(self, _s, _a):
        dlg = SaveFileDialog()
        dlg.Title = "Export CAD Audit Report (Excel UTF-8 CSV)"
        dlg.Filter = "CSV Files (*.csv)|*.csv"
        dlg.FileName = "P13_CAD_Audit_Report.csv"
        prev_dir = to_text(config.get_option(LAST_DIR_CFG_KEY, u""))
        if prev_dir and os.path.isdir(prev_dir):
            dlg.InitialDirectory = prev_dir
        if not dlg.ShowDialog():
            return

        headers = ["Element ID", "CAD Type", "CAD Name", "Owner View", "Scope", "Pinned", "Workset", "Status", "Source Path"]
        cols = ["ElementID", "Kind", "Name", "ViewName", "ViewType", "Pinned", "Workset", "Status", "Path"]
        lines = [u",".join(csv_escape(h) for h in headers)]
        for row_view in self.dg_cad.Items:
            lines.append(u",".join(csv_escape(row_view[c]) for c in cols))

        try:
            with io.open(dlg.FileName, "w", encoding="utf-8-sig") as f:
                f.write(u"\r\n".join(lines))
            out_dir = os.path.dirname(dlg.FileName)
            if out_dir:
                config.set_option(LAST_DIR_CFG_KEY, out_dir)
                script.save_config()
            forms.alert("Exported {} CAD record(s) to:\n{}".format(len(lines) - 1, dlg.FileName), title="Export Complete")
        except Exception as ex:
            forms.alert("Failed to save CSV:\n{}".format(ex), title="Export Error")


if __name__ == "__main__":
    ImportCADManagerPro().win.ShowDialog()
