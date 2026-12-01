
# -*- coding: utf-8 -*-
# pylint: disable=import-error,invalid-name,broad-except,too-many-lines,too-many-locals,too-many-branches
"""P13 Change Phasing — Native Revit-Style Filter & Current Phase Inspector.

Compatible with Autodesk Revit 2024, 2025, and 2026+ (IronPython 2.7 & CPython 3 / .NET 8).
"""
from __future__ import print_function

__title__ = "Change\nPhasing"
__author__ = "Permpong Taweekul (P13)"
__doc__ = "Inspect current element phases and batch-update Phasing safely in a native Revit UI."

import codecs
import json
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
from System.Windows import (
    CornerRadius,
    FontWeights,
    HorizontalAlignment,
    Thickness,
    VerticalAlignment,
)
from System.Windows.Controls import (
    Border,
    CheckBox,
    ColumnDefinition,
    Grid,
    StackPanel,
    TextBlock,
    TreeViewItem,
    Orientation,
)
from System.Windows import GridLength, GridUnitType
from System.Windows.Input import Cursors, Key, Mouse
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Markup import XamlReader
from System.Windows.Media import Color as WpfColor, SolidColorBrush
from System.Windows.Threading import DispatcherTimer

from pyrevit import DB, forms, revit, script

try:
    from pyrevit import HOST_APP
except Exception:
    HOST_APP = None

doc = revit.doc
uidoc = revit.uidoc
logger = script.get_logger()
my_config = script.get_config()

PY2 = sys.version_info[0] < 3
TEXT_TYPE = unicode if PY2 else str  # noqa: F821

KEEP_CURRENT_TOKEN = u"<Keep Current>"
NONE_PHASE_TOKEN = u"<None>"
ALL_PHASES_FILTER = u"<All Phases>"
DEMO_ONLY_FILTER = u"<Demolished Elements Only>"

LEGACY_CONFIG_FILE = os.path.join(os.path.expanduser("~"), "pyrevit_superfilter_config.json")


# ==============================================================================
# 1. UNIVERSAL HELPERS (REVIT 2024–2026+ SAFE)
# ==============================================================================
def to_text(val):
    if val is None:
        return u""
    if isinstance(val, TEXT_TYPE):
        return val
    try:
        return val.decode("utf-8")
    except Exception:
        try:
            return TEXT_TYPE(val)
        except Exception:
            return u""


def eid_int(eid):
    if eid is None:
        return -1
    if hasattr(eid, "Value"):
        return int(eid.Value)
    if hasattr(eid, "IntegerValue"):
        return int(eid.IntegerValue)
    return int(eid)


def make_eid(val):
    try:
        return DB.ElementId(System.Int64(int(val)))
    except Exception:
        return DB.ElementId(int(val))


def safe_elem_name(el, fallback=u"Unnamed"):
    if el is None:
        return fallback
    try:
        nm = getattr(el, "Name", None)
        if nm:
            return to_text(nm)
    except Exception:
        pass
    try:
        nm = DB.Element.Name.GetValue(el)
        if nm:
            return to_text(nm)
    except Exception:
        pass
    return fallback


def make_brush(r, g, b):
    br = SolidColorBrush(WpfColor.FromRgb(r, g, b))
    if br.CanFreeze:
        br.Freeze()
    return br


BR_TEXT_MAIN = make_brush(34, 34, 34)
BR_TEXT_MUTED = make_brush(102, 102, 102)
BR_BADGE_BG = make_brush(238, 244, 249)
BR_BADGE_BORDER = make_brush(188, 212, 232)
BR_BADGE_TEXT = make_brush(0, 90, 158)
BR_DEMO_BG = make_brush(253, 237, 237)
BR_DEMO_BORDER = make_brush(229, 169, 169)
BR_DEMO_TEXT = make_brush(158, 28, 28)
BR_MIXED_BG = make_brush(243, 243, 243)
BR_MIXED_BORDER = make_brush(204, 204, 204)


# ==============================================================================
# 2. FAILURE PREPROCESSOR (PREVENTS FORCED UNGROUP DIALOGS!)
# ==============================================================================
class SafePhasingFailuresPreprocessor(DB.IFailuresPreprocessor):
    __namespace__ = "P13ChangePhasingPro"

    def __init__(self):
        self.had_group_or_error = False

    def PreprocessFailures(self, failuresAccessor):
        try:
            for fmsg in list(failuresAccessor.GetFailureMessages()):
                sev = fmsg.GetSeverity()
                desc = to_text(fmsg.GetDescriptionText()).lower()
                if "group" in desc and ("edit mode" in desc or "ungroup" in desc):
                    self.had_group_or_error = True
                    return DB.FailureProcessingResult.ProceedWithRollBack
                if sev == DB.FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(fmsg)
                elif sev == DB.FailureSeverity.Error:
                    self.had_group_or_error = True
                    return DB.FailureProcessingResult.ProceedWithRollBack
        except Exception:
            pass
        return DB.FailureProcessingResult.Continue


# ==============================================================================
# 3. PHASE & ELEMENT METADATA EXTRACTOR
# ==============================================================================
class ElementPhaseRecord(object):
    """Lightweight cached metadata for fast TreeView & Inspector rendering."""

    def __init__(
        self,
        key_uid,
        eid,
        is_linked,
        doc_title,
        cat_name,
        type_name,
        level_name,
        workset_name,
        created_name,
        demo_name,
        view_status,
        group_label,
        has_phasing,
    ):
        self.key_uid = key_uid
        self.eid = eid
        self.id_int = eid_int(eid)
        self.is_linked = is_linked
        self.doc_title = doc_title
        self.cat_name = cat_name
        self.type_name = type_name
        self.level_name = level_name
        self.workset_name = workset_name
        self.created_name = created_name
        self.demo_name = demo_name
        self.view_status = view_status
        self.group_label = group_label
        self.has_phasing = has_phasing

        if not has_phasing:
            self.phase_summary = u"No Phasing"
        elif demo_name and demo_name != u"None":
            self.phase_summary = u"{} -> Demo: {}".format(created_name, demo_name)
        else:
            self.phase_summary = created_name


def get_ordered_project_phases(target_doc):
    """Return project Phase elements in exact Revit chronological timeline order."""
    ordered = []
    try:
        for ph in target_doc.Phases:
            ordered.append(ph)
        if ordered:
            return ordered
    except Exception:
        pass
    return list(DB.FilteredElementCollector(target_doc).OfClass(DB.Phase).ToElements())


def get_active_view_phase_context(target_doc, view):
    """Read the active view's own Phase and Phase Filter names."""
    view_name = safe_elem_name(view, u"Unknown View")
    phase_name = u"N/A"
    filter_name = u"N/A"
    if view is None:
        return view_name, phase_name, filter_name

    try:
        p_ph = view.get_Parameter(DB.BuiltInParameter.VIEW_PHASE)
        if p_ph and p_ph.HasValue:
            ph_el = target_doc.GetElement(p_ph.AsElementId())
            if ph_el:
                phase_name = safe_elem_name(ph_el, u"N/A")
    except Exception:
        pass

    try:
        p_flt = view.get_Parameter(DB.BuiltInParameter.VIEW_PHASE_FILTER)
        if p_flt and p_flt.HasValue:
            flt_el = target_doc.GetElement(p_flt.AsElementId())
            if flt_el:
                filter_name = safe_elem_name(flt_el, u"None")
            else:
                filter_name = u"None (Show All)"
    except Exception:
        pass

    return view_name, phase_name, filter_name


def read_element_phase_names(el, phase_lookup):
    """Return (has_phasing, phase_created_name, phase_demolished_name)."""
    has_phasing = False
    created_name = u"No Phasing"
    demo_name = u"None"

    try:
        if hasattr(el, "HasPhases") and not el.HasPhases():
            return False, u"No Phasing", u"None"
    except Exception:
        pass

    try:
        p_cr = el.get_Parameter(DB.BuiltInParameter.PHASE_CREATED)
        if p_cr and p_cr.StorageType == DB.StorageType.ElementId:
            has_phasing = True
            cid = eid_int(p_cr.AsElementId())
            created_name = phase_lookup.get(cid, u"Unassigned")
    except Exception:
        pass

    try:
        p_dm = el.get_Parameter(DB.BuiltInParameter.PHASE_DEMOLISHED)
        if p_dm and p_dm.StorageType == DB.StorageType.ElementId:
            has_phasing = True
            did = eid_int(p_dm.AsElementId())
            if did != -1 and did in phase_lookup:
                demo_name = phase_lookup[did]
    except Exception:
        pass

    return has_phasing, created_name, demo_name


def read_view_phase_status(el, active_view_id, is_linked):
    """Return ElementOnPhaseStatus string ('New', 'Existing', 'Demolished', etc.)."""
    if is_linked or active_view_id is None:
        return u"-"
    try:
        st = el.GetPhaseStatus(active_view_id)
        st_txt = to_text(st)
        if st_txt == u"None":
            return u"-"
        return st_txt
    except Exception:
        return u"-"


def unpack_elements_recursive(target_doc, element_ids, visited=None):
    """Recursively unpack Group members while avoiding infinite loops."""
    if visited is None:
        visited = set()
    result = []
    for eid in element_ids:
        iv = eid_int(eid)
        if iv in visited:
            continue
        visited.add(iv)
        el = target_doc.GetElement(eid)
        if el is None:
            continue
        if isinstance(el, DB.Group):
            try:
                mem_ids = el.GetMemberIds()
                if mem_ids:
                    result.extend(unpack_elements_recursive(target_doc, mem_ids, visited))
            except Exception:
                pass
        else:
            result.append(el)
    return result


# ==============================================================================
# 4. MAIN REVIT-NATIVE WINDOW CONTROLLER
# ==============================================================================
class PhasingFilterController(object):
    def __init__(self, xaml_path):
        with codecs.open(xaml_path, "r", "utf-8") as xf:
            xaml_text = xf.read()
        self.win = XamlReader.Parse(xaml_text)

        try:
            hwnd = HOST_APP.uiapp.MainWindowHandle if HOST_APP else System.IntPtr.Zero
            if hwnd != System.IntPtr.Zero:
                WindowInteropHelper(self.win).Owner = hwnd
        except Exception:
            pass

        self.initial_selection_ids = list(uidoc.Selection.GetElementIds())
        self.ordered_phases = get_ordered_project_phases(doc)
        self.phase_by_name = {}
        self.phase_index_by_name = {}
        for idx, ph in enumerate(self.ordered_phases):
            pname = safe_elem_name(ph, u"Phase {}".format(idx + 1))
            self.phase_by_name[pname] = ph
            self.phase_index_by_name[pname] = idx

        self.records_by_uid = {}
        self.all_scanned_records = []
        self.node_children = {}
        self.node_records = {}
        self.leaf_checkboxes = []
        self._suppress_check_events = False

        self._search_timer = DispatcherTimer()
        self._search_timer.Interval = System.TimeSpan.FromMilliseconds(220)
        self._search_timer.Tick += self._on_search_tick

        self._bind_controls()
        self._populate_header_and_dropdowns()

        if self.initial_selection_ids:
            self.rad_current_sel.IsChecked = True
        else:
            self.rad_visible_view.IsChecked = True

        self.scan_model_elements()
        self.rebuild_tree()

    def _bind_controls(self):
        w = self.win
        self.lbl_active_view = w.FindName("lbl_active_view")
        self.lbl_view_phase = w.FindName("lbl_view_phase")
        self.lbl_phase_filter = w.FindName("lbl_phase_filter")
        self.btn_refresh = w.FindName("btn_refresh")

        self.txt_search = w.FindName("txt_search")
        self.btn_clear_search = w.FindName("btn_clear_search")
        self.btn_expand_all = w.FindName("btn_expand_all")
        self.btn_collapse_all = w.FindName("btn_collapse_all")
        self.ui_treeview = w.FindName("ui_treeview")

        self.btn_check_all = w.FindName("btn_check_all")
        self.btn_uncheck_all = w.FindName("btn_uncheck_all")
        self.btn_invert_all = w.FindName("btn_invert_all")
        self.btn_save_mem = w.FindName("btn_save_mem")
        self.btn_restore_mem = w.FindName("btn_restore_mem")

        self.rad_current_sel = w.FindName("rad_current_sel")
        self.rad_visible_view = w.FindName("rad_visible_view")
        self.rad_all_model = w.FindName("rad_all_model")
        self.cmb_grouping = w.FindName("cmb_grouping")
        self.cmb_filter_phase = w.FindName("cmb_filter_phase")
        self.chk_include_links = w.FindName("chk_include_links")
        self.chk_exp_host = w.FindName("chk_exp_host")
        self.chk_exp_level = w.FindName("chk_exp_level")

        self.lbl_inspector_summary = w.FindName("lbl_inspector_summary")
        self.dg_inspector = w.FindName("dg_inspector")

        self.cmb_phase_created = w.FindName("cmb_phase_created")
        self.cmb_phase_demolished = w.FindName("cmb_phase_demolished")
        self.chk_unpack_groups = w.FindName("chk_unpack_groups")
        self.btn_apply_phasing = w.FindName("btn_apply_phasing")

        self.lbl_status = w.FindName("lbl_status")
        self.btn_run = w.FindName("btn_run")
        self.btn_isolate = w.FindName("btn_isolate")
        self.btn_highlight = w.FindName("btn_highlight")
        self.btn_reset_hl = w.FindName("btn_reset_hl")
        self.btn_hide = w.FindName("btn_hide")
        self.btn_close = w.FindName("btn_close")

        # Wire events
        self.btn_refresh.Click += self._on_full_rescan
        self.txt_search.TextChanged += self._on_search_changed
        self.txt_search.KeyDown += self._on_search_keydown
        self.btn_clear_search.Click += self._on_clear_search
        self.btn_expand_all.Click += lambda _s, _a: self._set_expanded_all(True)
        self.btn_collapse_all.Click += lambda _s, _a: self._set_expanded_all(False)

        self.ui_treeview.SelectedItemChanged += self._on_tree_selection_changed
        self.dg_inspector.MouseDoubleClick += self._on_inspector_double_click

        self.btn_check_all.Click += lambda _s, _a: self._check_all(True)
        self.btn_uncheck_all.Click += lambda _s, _a: self._check_all(False)
        self.btn_invert_all.Click += self._on_invert_checks
        self.btn_save_mem.Click += self._on_save_memory
        self.btn_restore_mem.Click += self._on_restore_memory

        self.rad_current_sel.Click += self._on_full_rescan
        self.rad_visible_view.Click += self._on_full_rescan
        self.rad_all_model.Click += self._on_full_rescan
        self.chk_include_links.Click += self._on_full_rescan

        self.cmb_grouping.SelectionChanged += lambda _s, _a: self.rebuild_tree()
        self.cmb_filter_phase.SelectionChanged += lambda _s, _a: self.rebuild_tree()

        self.btn_apply_phasing.Click += self._on_apply_phasing
        self.btn_run.Click += self._on_select_in_model
        self.btn_isolate.Click += self._on_isolate
        self.btn_highlight.Click += self._on_highlight
        self.btn_reset_hl.Click += self._on_reset_highlight
        self.btn_hide.Click += self._on_hide
        self.btn_close.Click += lambda _s, _a: self.win.Close()

    def _populate_header_and_dropdowns(self):
        v_name, v_phase, v_filter = get_active_view_phase_context(doc, doc.ActiveView)
        self.lbl_active_view.Text = v_name
        self.lbl_view_phase.Text = v_phase
        self.lbl_phase_filter.Text = v_filter

        phase_names = [safe_elem_name(p) for p in self.ordered_phases]

        # Filter dropdown
        self.cmb_filter_phase.Items.Clear()
        self.cmb_filter_phase.Items.Add(ALL_PHASES_FILTER)
        self.cmb_filter_phase.Items.Add(DEMO_ONLY_FILTER)
        for pn in phase_names:
            self.cmb_filter_phase.Items.Add(pn)
        self.cmb_filter_phase.SelectedIndex = 0

        # Target Phase Created & Demolished dropdowns
        self.cmb_phase_created.Items.Clear()
        self.cmb_phase_created.Items.Add(KEEP_CURRENT_TOKEN)
        for pn in phase_names:
            self.cmb_phase_created.Items.Add(pn)
        # Default to active view phase if available, else first phase
        if v_phase in phase_names:
            self.cmb_phase_created.SelectedItem = v_phase
        elif phase_names:
            self.cmb_phase_created.SelectedIndex = 1
        else:
            self.cmb_phase_created.SelectedIndex = 0

        self.cmb_phase_demolished.Items.Clear()
        self.cmb_phase_demolished.Items.Add(KEEP_CURRENT_TOKEN)
        self.cmb_phase_demolished.Items.Add(NONE_PHASE_TOKEN)
        for pn in phase_names:
            self.cmb_phase_demolished.Items.Add(pn)
        self.cmb_phase_demolished.SelectedIndex = 0

    # ------------------------------------------------------------------
    # Model Scanning (Caches Current Phase per Element)
    # ------------------------------------------------------------------
    def scan_model_elements(self):
        Mouse.OverrideCursor = Cursors.Wait
        self.records_by_uid = {}
        self.all_scanned_records = []

        try:
            active_view = doc.ActiveView
            active_view_id = active_view.Id if active_view else None

            doc_entries = [(doc, False, u"Host Model")]
            if bool(self.chk_include_links.IsChecked):
                for lnk in DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance):
                    ldoc = lnk.GetLinkDocument()
                    if ldoc:
                        doc_entries.append((ldoc, True, safe_elem_name(lnk, ldoc.Title)))

            for t_doc, is_linked, doc_label in doc_entries:
                phase_lookup = {}
                for ph in get_ordered_project_phases(t_doc):
                    phase_lookup[eid_int(ph.Id)] = safe_elem_name(ph, u"Unnamed Phase")

                level_cache = {}
                ws_table = t_doc.GetWorksetTable() if t_doc.IsWorkshared else None

                raw_elems = []
                if bool(self.rad_current_sel.IsChecked):
                    if not is_linked and self.initial_selection_ids:
                        for sid in self.initial_selection_ids:
                            el = t_doc.GetElement(sid)
                            if el is not None:
                                raw_elems.append(el)
                elif bool(self.rad_visible_view.IsChecked):
                    if not is_linked and active_view_id is not None:
                        raw_elems = list(
                            DB.FilteredElementCollector(t_doc, active_view_id)
                            .WhereElementIsNotElementType()
                            .ToElements()
                        )
                    elif is_linked:
                        raw_elems = list(
                            DB.FilteredElementCollector(t_doc)
                            .WhereElementIsNotElementType()
                            .ToElements()
                        )
                else:
                    raw_elems = list(
                        DB.FilteredElementCollector(t_doc)
                        .WhereElementIsNotElementType()
                        .ToElements()
                    )

                for el in raw_elems:
                    try:
                        cat = el.Category
                        if cat is None or isinstance(el, DB.ElementType):
                            continue
                        # Skip internal helper categories without meaningful geometry/phasing
                        if cat.CategoryType == DB.CategoryType.Internal:
                            continue

                        cat_name = safe_elem_name(cat, u"Uncategorized")
                        if is_linked:
                            cat_name = u"[Link] {}".format(cat_name)

                        if isinstance(el, DB.FamilyInstance) and el.Symbol:
                            fam_nm = safe_elem_name(el.Symbol.Family, u"Family")
                            sym_nm = safe_elem_name(el.Symbol, u"Type")
                            type_name = u"{} : {}".format(fam_nm, sym_nm)
                        else:
                            tid = el.GetTypeId()
                            t_el = t_doc.GetElement(tid) if tid != DB.ElementId.InvalidElementId else None
                            type_name = safe_elem_name(t_el or el, type(el).__name__)

                        # Level lookup
                        lvl_name = u"No Level"
                        lid = getattr(el, "LevelId", DB.ElementId.InvalidElementId)
                        if lid and lid != DB.ElementId.InvalidElementId:
                            lid_i = eid_int(lid)
                            if lid_i not in level_cache:
                                l_obj = t_doc.GetElement(lid)
                                level_cache[lid_i] = safe_elem_name(l_obj, u"No Level")
                            lvl_name = level_cache[lid_i]

                        # Workset lookup
                        ws_name = u"No Workset"
                        if ws_table is not None:
                            try:
                                ws = ws_table.GetWorkset(el.WorksetId)
                                if ws:
                                    ws_name = to_text(ws.Name)
                            except Exception:
                                pass

                        # Group / Link label
                        grp_label = u"Link: {}".format(doc_label) if is_linked else u"Model"
                        if not is_linked:
                            if isinstance(el, DB.Group):
                                grp_label = u"Group Header ({})".format(safe_elem_name(el))
                            else:
                                gid = getattr(el, "GroupId", DB.ElementId.InvalidElementId)
                                if gid and gid != DB.ElementId.InvalidElementId:
                                    g_el = t_doc.GetElement(gid)
                                    grp_label = u"In Group: {}".format(safe_elem_name(g_el, u"Group"))

                        has_ph, cr_name, dm_name = read_element_phase_names(el, phase_lookup)
                        v_status = read_view_phase_status(el, active_view_id, is_linked)

                        uid = u"{}:{}".format(doc_label if is_linked else u"HOST", eid_int(el.Id))
                        rec = ElementPhaseRecord(
                            key_uid=uid,
                            eid=el.Id,
                            is_linked=is_linked,
                            doc_title=doc_label,
                            cat_name=cat_name,
                            type_name=type_name,
                            level_name=lvl_name,
                            workset_name=ws_name,
                            created_name=cr_name,
                            demo_name=dm_name,
                            view_status=v_status,
                            group_label=grp_label,
                            has_phasing=has_ph,
                        )
                        self.records_by_uid[uid] = rec
                        self.all_scanned_records.append(rec)
                    except Exception:
                        continue
        finally:
            Mouse.OverrideCursor = None

    # ------------------------------------------------------------------
    # Tree Building with Inline Current Phase Badges
    # ------------------------------------------------------------------
    def _summarize_records_phase(self, rec_list):
        """Compute concise phase badge text + badge style for any list of records."""
        summaries = set()
        has_demo = False
        for r in rec_list:
            summaries.add(r.phase_summary)
            if r.demo_name and r.demo_name != u"None":
                has_demo = True

        if not summaries:
            return u"-", False, False
        if len(summaries) == 1:
            only_val = next(iter(summaries))
            return only_val, has_demo, False
        # Summarize by distinct Phase Created if cleaner
        created_set = set(r.created_name for r in rec_list)
        if len(created_set) == 1 and has_demo:
            return u"{} (+Demolished)".format(next(iter(created_set))), True, True
        return u"Mixed ({} Phases)".format(len(summaries)), has_demo, True

    def _create_revit_tree_node(self, title_text, rec_list, is_bold=False):
        tvi = TreeViewItem()
        row_grid = Grid()
        row_grid.Margin = Thickness(0, 1, 4, 1)

        col_left = ColumnDefinition()
        col_left.Width = GridLength(1, GridUnitType.Star)
        col_right = ColumnDefinition()
        col_right.Width = GridLength.Auto
        row_grid.ColumnDefinitions.Add(col_left)
        row_grid.ColumnDefinitions.Add(col_right)

        left_sp = StackPanel()
        left_sp.Orientation = Orientation.Horizontal
        left_sp.VerticalAlignment = VerticalAlignment.Center

        chk = CheckBox()
        chk.IsChecked = False
        chk.VerticalAlignment = VerticalAlignment.Center
        chk.Margin = Thickness(0, 0, 6, 0)
        chk.Click += self._on_checkbox_clicked

        lbl_title = TextBlock()
        lbl_title.Text = title_text
        lbl_title.Foreground = BR_TEXT_MAIN
        lbl_title.VerticalAlignment = VerticalAlignment.Center
        if is_bold:
            lbl_title.FontWeight = FontWeights.SemiBold

        left_sp.Children.Add(chk)
        left_sp.Children.Add(lbl_title)
        Grid.SetColumn(left_sp, 0)
        row_grid.Children.Add(left_sp)

        # Right side: Current Phase Pill + Element Count
        right_sp = StackPanel()
        right_sp.Orientation = Orientation.Horizontal
        right_sp.VerticalAlignment = VerticalAlignment.Center
        right_sp.HorizontalAlignment = HorizontalAlignment.Right
        right_sp.Margin = Thickness(10, 0, 0, 0)

        phase_txt, has_demo, is_mixed = self._summarize_records_phase(rec_list)

        badge = Border()
        badge.CornerRadius = CornerRadius(2)
        badge.BorderThickness = Thickness(1)
        badge.Padding = Thickness(6, 1, 6, 1)
        badge.Margin = Thickness(0, 0, 6, 0)

        badge_lbl = TextBlock()
        badge_lbl.Text = phase_txt
        badge_lbl.FontSize = 11

        if has_demo and not is_mixed:
            badge.Background = BR_DEMO_BG
            badge.BorderBrush = BR_DEMO_BORDER
            badge_lbl.Foreground = BR_DEMO_TEXT
        elif is_mixed:
            badge.Background = BR_MIXED_BG
            badge.BorderBrush = BR_MIXED_BORDER
            badge_lbl.Foreground = BR_TEXT_MUTED
        else:
            badge.Background = BR_BADGE_BG
            badge.BorderBrush = BR_BADGE_BORDER
            badge_lbl.Foreground = BR_BADGE_TEXT

        badge.Child = badge_lbl
        right_sp.Children.Add(badge)

        lbl_cnt = TextBlock()
        lbl_cnt.Text = u"[{}]".format(len(rec_list))
        lbl_cnt.Foreground = BR_TEXT_MUTED
        lbl_cnt.Width = 44
        lbl_cnt.VerticalAlignment = VerticalAlignment.Center
        right_sp.Children.Add(lbl_cnt)

        Grid.SetColumn(right_sp, 1)
        row_grid.Children.Add(right_sp)

        tvi.Header = row_grid
        self.node_records[tvi] = rec_list
        return tvi, chk

    def rebuild_tree(self):
        if self.ui_treeview is None:
            return
        self.ui_treeview.Items.Clear()
        self.node_children = {}
        self.node_records = {}
        self.leaf_checkboxes = []

        search_q = to_text(self.txt_search.Text).strip().lower()
        phase_flt = to_text(self.cmb_filter_phase.SelectedItem or ALL_PHASES_FILTER)
        group_mode = self.cmb_grouping.SelectedIndex if self.cmb_grouping.SelectedIndex >= 0 else 0

        filtered = []
        for rec in self.all_scanned_records:
            if phase_flt == DEMO_ONLY_FILTER:
                if not rec.demo_name or rec.demo_name == u"None":
                    continue
            elif phase_flt != ALL_PHASES_FILTER:
                if rec.created_name != phase_flt and rec.demo_name != phase_flt:
                    continue

            if search_q:
                haystack = u"{} {} {} {} {}".format(
                    rec.cat_name, rec.type_name, rec.phase_summary, rec.level_name, rec.id_int
                ).lower()
                if search_q not in haystack:
                    continue

            filtered.append(rec)

        if not filtered:
            self._refresh_inspector_table([])
            self._update_status_bar()
            return

        # Build 3-level or 2-level hierarchy depending on group_mode
        # Mode 0: Current Phase > Category > Type
        # Mode 1: Category > Type > Current Phase (expands phase breakdown per Type!)
        # Mode 2: Level > Category > Type
        # Mode 3: Workset > Category > Type
        tree_map = {}
        for rec in filtered:
            if group_mode == 0:
                k1, k2, k3 = rec.phase_summary, rec.cat_name, rec.type_name
            elif group_mode == 1:
                k1, k2, k3 = rec.cat_name, rec.type_name, u"Phase: {}".format(rec.phase_summary)
            elif group_mode == 2:
                k1, k2, k3 = rec.level_name, rec.cat_name, rec.type_name
            else:
                k1, k2, k3 = rec.workset_name, rec.cat_name, rec.type_name

            tree_map.setdefault(k1, {}).setdefault(k2, {}).setdefault(k3, []).append(rec)

        def sort_phase_first_key(label):
            # Keep project chronological phase order when grouping by Phase!
            base_ph = label.split(u" -> ")[0]
            if base_ph in self.phase_index_by_name:
                return (0, self.phase_index_by_name[base_ph], label.lower())
            return (1, 999, label.lower())

        root_tvi, root_chk = self._create_revit_tree_node(
            u"All Filtered Elements", filtered, is_bold=True
        )
        self.root_item = root_tvi
        self.root_chk = root_chk
        self.node_children[root_chk] = []
        self.ui_treeview.Items.Add(root_tvi)

        k1_keys = sorted(
            tree_map.keys(),
            key=sort_phase_first_key if group_mode == 0 else lambda s: s.lower(),
        )

        for k1 in k1_keys:
            k1_recs = [r for d2 in tree_map[k1].values() for recs in d2.values() for r in recs]
            k1_tvi, k1_chk = self._create_revit_tree_node(k1, k1_recs, is_bold=True)
            self.node_children[root_chk].append(k1_chk)
            self.node_children[k1_chk] = []
            root_tvi.Items.Add(k1_tvi)

            for k2 in sorted(tree_map[k1].keys(), key=lambda s: s.lower()):
                d3 = tree_map[k1][k2]
                k2_recs = [r for recs in d3.values() for r in recs]

                # In Mode 1 (Category > Type > Current Phase), if a Type only exists in 1 Phase,
                # keep it clean as a leaf; if it spans multiple Phases, add sub-nodes per Phase!
                if group_mode == 1 and len(d3) == 1:
                    k2_tvi, k2_chk = self._create_revit_tree_node(k2, k2_recs)
                    self.node_children[k1_chk].append(k2_chk)
                    self.leaf_checkboxes.append((k2_chk, k2_recs))
                    k1_tvi.Items.Add(k2_tvi)
                else:
                    k2_tvi, k2_chk = self._create_revit_tree_node(k2, k2_recs)
                    self.node_children[k1_chk].append(k2_chk)
                    self.node_children[k2_chk] = []
                    k1_tvi.Items.Add(k2_tvi)

                    for k3 in sorted(d3.keys(), key=lambda s: s.lower()):
                        k3_recs = d3[k3]
                        k3_tvi, k3_chk = self._create_revit_tree_node(k3, k3_recs)
                        self.node_children[k2_chk].append(k3_chk)
                        self.leaf_checkboxes.append((k3_chk, k3_recs))
                        k2_tvi.Items.Add(k3_tvi)

        root_tvi.IsExpanded = True
        if len(k1_keys) <= 6:
            for item in root_tvi.Items:
                item.IsExpanded = True

        self._refresh_inspector_table(filtered[:300], context_title=u"Previewing filtered scope")
        self._update_status_bar()

    # ------------------------------------------------------------------
    # Inspector & Check Events
    # ------------------------------------------------------------------
    def _on_checkbox_clicked(self, sender, _args):
        if self._suppress_check_events:
            return
        state = bool(sender.IsChecked)
        self._suppress_check_events = True
        try:
            self._cascade_check(sender, state)
        finally:
            self._suppress_check_events = False
        self._sync_inspector_from_checked()
        self._update_status_bar()

    def _cascade_check(self, parent_chk, state):
        for child_chk in self.node_children.get(parent_chk, []):
            child_chk.IsChecked = state
            self._cascade_check(child_chk, state)

    def _get_checked_records(self):
        checked_map = {}
        for chk, recs in self.leaf_checkboxes:
            if bool(chk.IsChecked):
                for r in recs:
                    checked_map[r.key_uid] = r
        return list(checked_map.values())

    def _sync_inspector_from_checked(self):
        checked = self._get_checked_records()
        if checked:
            self._refresh_inspector_table(checked, context_title=u"Checked elements")
        elif self.ui_treeview.SelectedItem in self.node_records:
            recs = self.node_records[self.ui_treeview.SelectedItem]
            self._refresh_inspector_table(recs, context_title=u"Highlighted node")

    def _on_tree_selection_changed(self, _s, _a):
        sel_item = self.ui_treeview.SelectedItem
        if sel_item in self.node_records:
            recs = self.node_records[sel_item]
            self._refresh_inspector_table(recs, context_title=u"Selected tree node")

    def _refresh_inspector_table(self, rec_list, context_title=u"Elements"):
        dt = DataTable("PhaseInspector")
        for col_name in ("ID", "ElementName", "PhaseCreated", "PhaseDemolished", "ViewStatus", "Container", "IsLinked"):
            dt.Columns.Add(col_name, System.String)

        # Summarize breakdown by Phase Created
        counts_by_ph = {}
        demo_total = 0
        for r in rec_list:
            counts_by_ph[r.created_name] = counts_by_ph.get(r.created_name, 0) + 1
            if r.demo_name and r.demo_name != u"None":
                demo_total += 1

        # Cap UI DataTable rows to 500 for instant 60fps scrolling on huge projects
        display_slice = rec_list[:500]
        for r in display_slice:
            row = dt.NewRow()
            row["ID"] = str(r.id_int)
            row["ElementName"] = u"{} | {}".format(r.cat_name, r.type_name)
            row["PhaseCreated"] = r.created_name
            row["PhaseDemolished"] = r.demo_name
            row["ViewStatus"] = r.view_status
            row["Container"] = r.group_label
            row["IsLinked"] = "1" if r.is_linked else "0"
            dt.Rows.Add(row)

        self.dg_inspector.ItemsSource = dt.DefaultView

        if not rec_list:
            self.lbl_inspector_summary.Text = u"No elements match the current filter."
        else:
            breakdown = u", ".join(
                u"{}: {}".format(k, v) for k, v in sorted(counts_by_ph.items())
            )
            extra = u"  |  Demolished: {}".format(demo_total) if demo_total else u""
            capped = u" (showing first 500)" if len(rec_list) > 500 else u""
            self.lbl_inspector_summary.Text = u"{} ({}{}) — {}{}".format(
                context_title, len(rec_list), capped, breakdown, extra
            )

    def _on_inspector_double_click(self, _s, _a):
        row_view = self.dg_inspector.SelectedItem
        if row_view is None:
            return
        try:
            if to_text(row_view["IsLinked"]) == "1":
                forms.alert("Linked model elements cannot be zoomed directly.", title="Linked Element")
                return
            eid = make_eid(int(row_view["ID"]))
            el = doc.GetElement(eid)
            if el is None:
                return
            sel_list = List[DB.ElementId]()
            sel_list.Add(eid)
            uidoc.Selection.SetElementIds(sel_list)
            uidoc.ShowElements(eid)
        except Exception:
            pass

    def _update_status_bar(self):
        checked = self._get_checked_records()
        host_cnt = sum(1 for r in checked if not r.is_linked)
        link_cnt = sum(1 for r in checked if r.is_linked)
        grp_cnt = sum(1 for r in checked if u"Group" in r.group_label)
        self.lbl_status.Text = (
            u"Scanned: {}   |   Checked: {} (Editable Host: {}, In Groups: {}, Linked: {})".format(
                len(self.all_scanned_records), len(checked), host_cnt, grp_cnt, link_cnt
            )
        )

    # ------------------------------------------------------------------
    # Search, Expand, Check & Memory Helpers
    # ------------------------------------------------------------------
    def _on_search_changed(self, _s, _a):
        self._search_timer.Stop()
        self._search_timer.Start()

    def _on_search_tick(self, _s, _a):
        self._search_timer.Stop()
        self.rebuild_tree()

    def _on_search_keydown(self, _s, args):
        if args.Key == Key.Enter:
            self._search_timer.Stop()
            self.rebuild_tree()
        elif args.Key == Key.Escape:
            self._on_clear_search(None, None)

    def _on_clear_search(self, _s, _a):
        self.txt_search.Text = u""
        self.rebuild_tree()

    def _on_full_rescan(self, _s, _a):
        self._populate_header_and_dropdowns()
        self.scan_model_elements()
        self.rebuild_tree()

    def _set_expanded_recursive(self, items, state):
        for item in items:
            item.IsExpanded = state
            self._set_expanded_recursive(item.Items, state)

    def _set_expanded_all(self, state):
        self._set_expanded_recursive(self.ui_treeview.Items, state)
        if not state and hasattr(self, "root_item") and self.root_item:
            self.root_item.IsExpanded = True

    def _check_all(self, state):
        if hasattr(self, "root_chk") and self.root_chk:
            self._suppress_check_events = True
            try:
                self.root_chk.IsChecked = state
                self._cascade_check(self.root_chk, state)
            finally:
                self._suppress_check_events = False
            self._sync_inspector_from_checked()
            self._update_status_bar()

    def _on_invert_checks(self, _s, _a):
        self._suppress_check_events = True
        try:
            for chk, _ in self.leaf_checkboxes:
                chk.IsChecked = not bool(chk.IsChecked)
        finally:
            self._suppress_check_events = False
        self._sync_inspector_from_checked()
        self._update_status_bar()

    def _collect_target_host_eids(self):
        """Return List[ElementId] of checked host elements, applying Host/Level expansion."""
        checked = self._get_checked_records()
        eid_map = {}
        for r in checked:
            if not r.is_linked:
                eid_map[r.id_int] = r.eid

        if not eid_map:
            return List[DB.ElementId]()

        exp_host = bool(self.chk_exp_host.IsChecked)
        exp_lvl = bool(self.chk_exp_level.IsChecked)

        if exp_host or exp_lvl:
            for iv in list(eid_map.keys()):
                el = doc.GetElement(eid_map[iv])
                if el is None:
                    continue
                if exp_host and hasattr(el, "Host") and el.Host is not None:
                    eid_map[eid_int(el.Host.Id)] = el.Host.Id
                if exp_lvl and el.Category and el.LevelId != DB.ElementId.InvalidElementId:
                    same_cat = (
                        DB.FilteredElementCollector(doc)
                        .WhereElementIsNotElementType()
                        .OfCategoryId(el.Category.Id)
                        .ToElements()
                    )
                    for sc in same_cat:
                        if sc.LevelId == el.LevelId:
                            eid_map[eid_int(sc.Id)] = sc.Id

        out = List[DB.ElementId]()
        for eid in eid_map.values():
            out.Add(eid)
        return out

    def _on_save_memory(self, _s, _a):
        eids = self._collect_target_host_eids()
        if eids.Count == 0:
            forms.alert("Please check at least one host element to save.", title="Save Selection")
            return
        saved_ints = [eid_int(x) for x in eids]
        my_config.set_option("saved_selection_ids", saved_ints)
        script.save_config()
        forms.alert("Saved {} element(s) to selection memory.".format(len(saved_ints)), title="Selection Saved")

    def _on_restore_memory(self, _s, _a):
        saved_ints = list(my_config.get_option("saved_selection_ids", []) or [])
        if not saved_ints and os.path.isfile(LEGACY_CONFIG_FILE):
            try:
                with open(LEGACY_CONFIG_FILE, "r") as lf:
                    saved_ints = json.load(lf).get("saved_selection", [])
            except Exception:
                saved_ints = []

        if not saved_ints:
            forms.alert("No saved selection found in memory.", title="Load Selection")
            return

        restore_list = List[DB.ElementId]()
        for val in saved_ints:
            eid = make_eid(val)
            if doc.GetElement(eid) is not None:
                restore_list.Add(eid)

        if restore_list.Count == 0:
            forms.alert("Saved elements no longer exist in this model.", title="Load Selection")
            return

        uidoc.Selection.SetElementIds(restore_list)
        self.initial_selection_ids = list(restore_list)
        self.rad_current_sel.IsChecked = True
        self._on_full_rescan(None, None)

    # ------------------------------------------------------------------
    # Batch Phasing Update (Safe SubTransaction + Timeline Validation)
    # ------------------------------------------------------------------
    def _on_apply_phasing(self, _s, _a):
        host_eids = self._collect_target_host_eids()
        if host_eids.Count == 0:
            forms.alert(
                "Please check one or more editable host model elements in the TreeView.",
                title="Phasing Assignment",
            )
            return

        sel_created = to_text(self.cmb_phase_created.SelectedItem)
        sel_demo = to_text(self.cmb_phase_demolished.SelectedItem)

        if sel_created == KEEP_CURRENT_TOKEN and sel_demo == KEEP_CURRENT_TOKEN:
            forms.alert(
                "Both Phase Created and Phase Demolished are set to <Keep Current>.\n"
                "Choose at least one target phase to update.",
                title="Phasing Assignment",
            )
            return

        # Chronological timeline validation when both Created & Demolished are explicitly selected
        if (
            sel_created != KEEP_CURRENT_TOKEN
            and sel_demo not in (KEEP_CURRENT_TOKEN, NONE_PHASE_TOKEN)
            and sel_created in self.phase_index_by_name
            and sel_demo in self.phase_index_by_name
        ):
            if self.phase_index_by_name[sel_demo] < self.phase_index_by_name[sel_created]:
                forms.alert(
                    "Invalid Phase Timeline:\n"
                    "'Phase Demolished' ({}) cannot occur before 'Phase Created' ({}).".format(
                        sel_demo, sel_created
                    ),
                    title="Timeline Validation",
                )
                return

        if bool(self.chk_unpack_groups.IsChecked):
            target_elements = unpack_elements_recursive(doc, host_eids)
        else:
            target_elements = []
            for eid in host_eids:
                el = doc.GetElement(eid)
                if el is not None and not isinstance(el, DB.Group):
                    gid = getattr(el, "GroupId", DB.ElementId.InvalidElementId)
                    if not gid or gid == DB.ElementId.InvalidElementId:
                        target_elements.append(el)

        if not target_elements:
            forms.alert("No eligible elements found to update.", title="Phasing Assignment")
            return

        new_created_id = self.phase_by_name[sel_created].Id if sel_created in self.phase_by_name else None
        if sel_demo == NONE_PHASE_TOKEN:
            new_demo_id = DB.ElementId.InvalidElementId
        elif sel_demo in self.phase_by_name:
            new_demo_id = self.phase_by_name[sel_demo].Id
        else:
            new_demo_id = None

        updated_cnt = 0
        skipped_locked = 0
        skipped_constraints = 0
        is_workshared = doc.IsWorkshared

        t = DB.Transaction(doc, "P13 Batch Update Phasing")
        t.Start()
        try:
            f_opt = t.GetFailureHandlingOptions()
            guard = SafePhasingFailuresPreprocessor()
            f_opt.SetFailuresPreprocessor(guard)
            t.SetFailureHandlingOptions(f_opt)
        except Exception:
            pass

        try:
            for el in target_elements:
                if is_workshared:
                    try:
                        cst = DB.WorksharingUtils.GetCheckoutStatus(doc, el.Id)
                        if cst == DB.CheckoutStatus.OwnedByOtherUser:
                            skipped_locked += 1
                            continue
                    except Exception:
                        pass

                p_cr = el.get_Parameter(DB.BuiltInParameter.PHASE_CREATED)
                p_dm = el.get_Parameter(DB.BuiltInParameter.PHASE_DEMOLISHED)
                if p_cr is None and p_dm is None:
                    continue

                sub = DB.SubTransaction(doc)
                sub.Start()
                try:
                    changed_any = False

                    # Validate per-element timeline before setting
                    cur_cr_id = p_cr.AsElementId() if p_cr else DB.ElementId.InvalidElementId
                    cur_dm_id = p_dm.AsElementId() if p_dm else DB.ElementId.InvalidElementId

                    final_cr_id = new_created_id if new_created_id is not None else cur_cr_id
                    final_dm_id = new_demo_id if new_demo_id is not None else cur_dm_id

                    # Order operations so Revit never sees Created > Demolished mid-step:
                    # If clearing Demolished or moving Demolished later, set Demolished FIRST when needed!
                    if new_demo_id == DB.ElementId.InvalidElementId and p_dm and not p_dm.IsReadOnly:
                        p_dm.Set(DB.ElementId.InvalidElementId)
                        changed_any = True

                    if new_created_id is not None and p_cr and not p_cr.IsReadOnly:
                        # Temporarily clear demolished if current demolished is earlier than new created
                        if (
                            final_dm_id != DB.ElementId.InvalidElementId
                            and p_dm
                            and not p_dm.IsReadOnly
                        ):
                            p_dm.Set(DB.ElementId.InvalidElementId)
                        p_cr.Set(new_created_id)
                        changed_any = True

                    if (
                        final_dm_id != DB.ElementId.InvalidElementId
                        and p_dm
                        and not p_dm.IsReadOnly
                        and (new_demo_id is not None or new_created_id is not None)
                    ):
                        p_dm.Set(final_dm_id)
                        changed_any = True

                    if changed_any:
                        sub.Commit()
                        updated_cnt += 1
                    else:
                        sub.RollBack()
                        skipped_constraints += 1
                except Exception:
                    if sub.HasStarted():
                        sub.RollBack()
                    skipped_constraints += 1

            t.Commit()
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            forms.alert("Phasing transaction rolled back safely:\n{}".format(ex), title="Phasing Error")
            return

        # Live refresh so user immediately sees updated Current Phase in TreeView & Inspector!
        self.scan_model_elements()
        self.rebuild_tree()

        summary = "Updated phasing for {} element(s).".format(updated_cnt)
        if skipped_locked:
            summary += "\nSkipped {} element(s) checked out by another user.".format(skipped_locked)
        if skipped_constraints:
            summary += "\nSkipped {} read-only / constrained sub-element(s).".format(skipped_constraints)
        forms.alert(summary, title="Phasing Update Complete")

    # ------------------------------------------------------------------
    # Bottom View & Selection Actions
    # ------------------------------------------------------------------
    def _on_select_in_model(self, _s, _a):
        eids = self._collect_target_host_eids()
        if eids.Count == 0:
            forms.alert("Check one or more host elements first.", title="Select")
            return
        uidoc.Selection.SetElementIds(eids)
        self.win.Close()

    def _on_isolate(self, _s, _a):
        eids = self._collect_target_host_eids()
        if eids.Count == 0:
            forms.alert("Check one or more host elements first.", title="Isolate")
            return
        with revit.Transaction("P13 Isolate Filtered Elements"):
            doc.ActiveView.IsolateElementsTemporary(eids)
        uidoc.Selection.SetElementIds(eids)
        self.win.Close()

    def _on_hide(self, _s, _a):
        eids = self._collect_target_host_eids()
        if eids.Count == 0:
            forms.alert("Check one or more host elements first.", title="Hide")
            return
        with revit.Transaction("P13 Hide Filtered Elements"):
            doc.ActiveView.HideElementsTemporary(eids)
        self.win.Close()

    def _on_highlight(self, _s, _a):
        eids = self._collect_target_host_eids()
        if eids.Count == 0:
            forms.alert("Check one or more host elements first.", title="Highlight")
            return
        hl_color = DB.Color(255, 210, 0)
        ogs = DB.OverrideGraphicSettings()
        ogs.SetProjectionLineColor(hl_color)
        ogs.SetProjectionLineWeight(7)
        ogs.SetCutLineColor(hl_color)
        ogs.SetSurfaceTransparency(25)
        with revit.Transaction("P13 Highlight Filtered Elements"):
            for eid in eids:
                try:
                    doc.ActiveView.SetElementOverrides(eid, ogs)
                except Exception:
                    pass
        self.lbl_status.Text = u"Applied yellow graphic highlight to {} element(s).".format(eids.Count)

    def _on_reset_highlight(self, _s, _a):
        eids = self._collect_target_host_eids()
        if eids.Count == 0:
            forms.alert("Check the elements whose color overrides you want to reset.", title="Reset Color")
            return
        clean_ogs = DB.OverrideGraphicSettings()
        with revit.Transaction("P13 Reset Element Color Overrides"):
            for eid in eids:
                try:
                    doc.ActiveView.SetElementOverrides(eid, clean_ogs)
                except Exception:
                    pass
        self.lbl_status.Text = u"Reset graphic overrides on {} element(s).".format(eids.Count)


def main():
    xaml_path = script.get_bundle_file("ui.xaml")
    if not xaml_path or not os.path.isfile(xaml_path):
        xaml_path = script.get_bundle_file("UI.xaml")
    if not xaml_path or not os.path.isfile(xaml_path):
        forms.alert("Could not find 'ui.xaml' in the command bundle folder.", title="Change Phasing")
        return

    ctrl = PhasingFilterController(xaml_path)
    ctrl.win.ShowDialog()


if __name__ == "__main__":
    main()
