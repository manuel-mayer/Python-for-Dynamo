# Dynamo Python script - Revit 2027 IFC batch export
# Inputs:
# IN[0]  Output folder
# IN[1]  OPTIONAL: Revit 2027 Parameter Mapping template name; blank/unconnected = no custom Psets
# IN[2]  View names or View objects
# IN[3]  Output filenames (without .ifc extension)
# IN[4]  IFC version
# IN[5]  Project origin/site placement: 0-5 or enum name
# IN[6]  Export base quantities (Boolean)
# IN[7]  Export rooms per view (Boolean or list)
# IN[8]  Export each view (Boolean or list)

import clr
import os
import traceback
from System import Enum
from System.Reflection import BindingFlags

clr.AddReference("RevitServices")
from RevitServices.Persistence import DocumentManager
from RevitServices.Transactions import TransactionManager

clr.AddReference("RevitAPI")
from Autodesk.Revit.DB import (
    FilteredElementCollector,
    View,
    IFCExportOptions,
    IFCVersion,
    IFCParameterTemplate,
    Transaction
)

clr.AddReference("Revit.IFC.Export")
from Revit.IFC.Export.Utility import IFCExportConfiguration


def tolist(obj):
    if obj is None:
        return []
    if isinstance(obj, (str,)):
        return [obj]
    try:
        iter(obj)
        return list(obj)
    except:
        return [obj]


def as_bool(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "ja", "on"):
        return True
    if text in ("false", "0", "no", "nein", "off", "", "none", "null"):
        return False
    return bool(value)


def get_ifc_version(value):
    requested = str(value).strip()
    if requested == "" or requested.lower() in ("none", "null"):
        return IFCVersion.Default

    available = list(Enum.GetNames(IFCVersion))
    aliases = {
        "IFC4X3": ["IFC4x3", "IFC4x3_ADD2", "IFC4X3_ADD2"],
        "IFC4X3ADD2": ["IFC4x3_ADD2", "IFC4X3_ADD2", "IFC4x3"],
        "IFC4X3_ADD2": ["IFC4x3_ADD2", "IFC4x3"]
    }
    candidates = [requested]
    key = requested.replace(" ", "").upper()
    if key in aliases:
        candidates.extend(aliases[key])

    for candidate in candidates:
        for enum_name in available:
            if enum_name.lower() == candidate.lower():
                return getattr(IFCVersion, enum_name)

    raise Exception(
        "Unsupported IFC version: " + requested +
        "\nAvailable versions: " + ", ".join(available)
    )


def get_site_placement(value):
    text = str(value).strip()
    legacy_map = {
        "0": "Shared",
        "1": "Site",
        "2": "Project",
        "3": "Internal",
        "4": "ProjectInTN",
        "5": "InternalInTN"
    }
    if text in legacy_map:
        return legacy_map[text]

    valid_names = [
        "Shared", "Site", "Project", "Internal",
        "ProjectInTN", "InternalInTN"
    ]
    for name in valid_names:
        if text.lower() == name.lower():
            return name

    raise Exception(
        "Invalid project origin IN[5]: " + text +
        ". Use 0-5 or one of: " + ", ".join(valid_names)
    )


def get_mapping_input(raw_value):
    # Dynamo can pass a scalar, a one-item list, None, or no connected port.
    value = raw_value
    while isinstance(value, (list, tuple)) and len(value) == 1:
        value = value[0]

    if isinstance(value, (list, tuple)):
        raise Exception(
            "IN[1] must contain one template name, not a list: " + repr(value)
        )

    if value is None:
        return ""

    name = str(value).strip()
    if name.lower() in ("", "none", "null"):
        return ""
    return name


# ----------------------------------------------------------------------
# MAIN
# ----------------------------------------------------------------------
doc = DocumentManager.Instance.CurrentDBDocument
results = []
options_to_dispose = []

try:
    # Inputs (reordered to match the Dynamo node layout)
    folder = str(IN[0]).strip()

    # IN[1] is optional. Blank, None, or an unconnected port means:
    # export IFC without custom mapped property sets.
    raw_mapping_input = IN[1] if len(IN) > 1 else None
    mapping_name = get_mapping_input(raw_mapping_input)

    view_names = tolist(IN[2])
    names = tolist(IN[3])
    file_version_input = IN[4]
    site_placement_input = IN[5]
    export_base_quantities = as_bool(IN[6])
    export_rooms = tolist(IN[7])
    export_views = tolist(IN[8])
    use_in_session = mapping_name.lower() == "in-session"
    use_custom_mapping = bool(mapping_name) and not use_in_session
    export_user_defined_properties = use_custom_mapping or use_in_session

    if not os.path.isdir(folder):
        raise Exception("Output folder does not exist: " + folder)
    if not view_names or not names:
        raise Exception("Provide at least one view name and filename.")
    if len(view_names) != len(names):
        raise Exception(
            "The number of view names must match the number of filenames. "
            "Views: " + str(len(view_names)) + ", filenames: " + str(len(names))
        )

    file_version = get_ifc_version(file_version_input)
    site_placement = get_site_placement(site_placement_input)

    # Verify the requested Revit 2027 mapping template.
    available_mappings = list(IFCParameterTemplate.ListNames(doc) or [])
    mapping_template = None

    if use_custom_mapping:
        if mapping_name not in available_mappings:
            raise Exception(
                "IFC Parameter Mapping template not found: '" + mapping_name + "'." +
                "\nIN[1] raw value: " + repr(raw_mapping_input) +
                "\nAvailable templates in this document: " +
                (", ".join(available_mappings) if available_mappings else "(none)")
            )
        mapping_template = IFCParameterTemplate.FindByName(doc, mapping_name)
        if mapping_template is None:
            raise Exception(
                "ListNames returned the template but FindByName could not retrieve it: " +
                mapping_name
            )

    # Resolve views.
    all_views = list(
        FilteredElementCollector(doc).OfClass(View).ToElements()
    )
    resolved_views = []

    for item in view_names:
        if hasattr(item, "InternalElement"):
            item = item.InternalElement
        if hasattr(item, "Id") and hasattr(item, "Name"):
            resolved_views.append(item)
            continue

        requested_name = str(item).strip()
        matches = [
            v for v in all_views
            if v.Name == requested_name and not v.IsTemplate
        ]
        if len(matches) == 0:
            raise Exception("Revit view not found: " + requested_name)
        if len(matches) > 1:
            raise Exception(
                "Multiple views have the name: " + requested_name +
                ". Please pass a View object or use a unique name."
            )
        resolved_views.append(matches[0])

    # Close any Dynamo-managed transaction before changing the template.
    TransactionManager.Instance.ForceCloseTransaction()

    # IMPORTANT: The template activation modifies the Revit document.
    # Activate/reset it in its own transaction and COMMIT that transaction
    # BEFORE calling Document.Export. Do not export while a transaction is open.
    mapping_transaction = Transaction(doc, "Set IFC Parameter Mapping")
    mapping_transaction.Start()
    try:
        if use_custom_mapping:
            mapping_template.SetActiveTemplate()
            active_template_for_flags = mapping_template
        else:
            # No named mapping requested: clear any previously active template.
            IFCParameterTemplate.ResetActiveTemplate(doc)
            active_template_for_flags = IFCParameterTemplate.GetOrCreateInSessionTemplate(doc)

        # Keep all non-custom property categories disabled.
        active_template_for_flags.ExportIFCCommonPropertySets = False
        active_template_for_flags.ExportRevitElementParameters = False
        active_template_for_flags.ExportRevitMaterialParameters = False
        active_template_for_flags.ExportRevitSchedules = False
        active_template_for_flags.ExportUserDefinedPropertySets = export_user_defined_properties

        mapping_transaction.Commit()
    except:
        try:
            if mapping_transaction.GetStatus().ToString() == "Started":
                mapping_transaction.RollBack()
        except:
            pass
        raise
    finally:
        try:
            mapping_transaction.Dispose()
        except:
            pass

    # Confirm the active mapping after the transaction is committed.
    active_template = IFCParameterTemplate.GetActiveTemplate(doc)
    if use_in_session or not use_custom_mapping:
        if active_template is not None:
            raise Exception(
                "A named IFC mapping template is still active although none was requested: " +
                str(active_template.Name)
            )
        active_mapping_label = "In-Session" if use_in_session else "No custom mapping (IN[1] blank)"
    else:
        if active_template is None or active_template.Name != mapping_name:
            actual_name = "(none)" if active_template is None else str(active_template.Name)
            raise Exception(
                "Could not activate requested mapping. Requested: " + mapping_name +
                "; active template reported by Revit: " + actual_name
            )
        active_mapping_label = str(active_template.Name)

    active_template_check = IFCParameterTemplate.GetActiveTemplate(doc)
    if active_template_check is not None:
        template_flags = (
            " | Common=" + str(active_template_check.ExportIFCCommonPropertySets) +
            " | RevitElementParams=" + str(active_template_check.ExportRevitElementParameters) +
            " | RevitMaterialParams=" + str(active_template_check.ExportRevitMaterialParameters) +
            " | Schedules=" + str(active_template_check.ExportRevitSchedules) +
            " | CustomUserDefined=" + str(active_template_check.ExportUserDefinedPropertySets)
        )
    else:
        template_flags = " | In-Session active template (no named template object)"

    results.append(
        "ACTIVE PARAMETER MAPPING: " + active_mapping_label +
        " | IN[1] received: " + repr(raw_mapping_input) +
        " | Custom mapped properties: " + str(use_custom_mapping) +
        " | Base quantities (IN[6]): " + str(export_base_quantities) +
        template_flags
    )

    # Export each enabled view.
    for i, view in enumerate(resolved_views):
        if i < len(export_views) and not as_bool(export_views[i]):
            results.append("SKIPPED: " + view.Name + " (IN[8] disabled this view)")
            continue

        # Preserve dots that are part of the IFC filename.
        # Remove only a final .ifc extension if the user supplied one.
        filename = str(names[i]).strip()
        if filename.lower().endswith(".ifc"):
            filename = filename[:-4]
        if not filename:
            results.append("FAILED: Empty filename at list position " + str(i))
            continue

        options = None
        export_transaction = None
        try:
            results.append(
                "Starting export " + str(i + 1) + "/" +
                str(len(resolved_views)) + ": " + view.Name
            )

            config = IFCExportConfiguration.CreateDefaultConfiguration()
            config.VisibleElementsOfCurrentView = True
            config.ActiveViewId = view.Id

            # Explicitly disable the legacy/default property-set categories.
            # The Revit 2027 custom mappings are enabled on IFCParameterTemplate.
            config.ExportIFCCommonPropertySets = False
            config.ExportInternalRevitPropertySets = False
            config.ExportMaterialPsets = False
            config.ExportSchedulesAsPsets = False
            config.ExportUserDefinedPsets = export_user_defined_properties

            # This is the export-configuration selection shown in the Revit UI.
            # The document-level IFCParameterTemplate activation above is also
            # applied because the 2027 mapping API stores the active template
            # on the document.
            config.PropertyMapping = mapping_name if use_custom_mapping else None

            options = IFCExportOptions()
            # Base quantities are controlled by IN[6], not the UI checkbox.
            config.ExportBaseQuantities = export_base_quantities
            config.UpdateOptions(doc, options, view.Id, False)
            options.ExportBaseQuantities = export_base_quantities

            options.FileVersion = file_version
            options.FilterViewId = view.Id
            options.WallAndColumnSplitting = False
            options.SpaceBoundaryLevel = 1
            options.AddOption("SitePlacement", site_placement)

            export_rooms_bool = (
                as_bool(export_rooms[i]) if i < len(export_rooms) else False
            )
            options.AddOption(
                "ExportRoomsInView",
                "true" if export_rooms_bool else "false"
            )
            options.AddOption("VisibleElementsOfCurrentView", "true")
            options.AddOption("IncludeSteelElements", "true")
            options.AddOption("Export2DElements", "false")
            options.AddOption("ExportingLinks", "DontExport")
            options.AddOption("ExportLinkedFiles", "false")

            options.ExportBaseQuantities = export_base_quantities

            # Explicit IFCExportOptions overrides as a second guard against
            # IFC Common / Revit / schedule / legacy Pset export.
            options.AddOption("ExportIFCCommonPropertySets", "false")
            options.AddOption("ExportInternalRevitPropertySets", "false")
            options.AddOption("ExportMaterialPsets", "false")
            options.AddOption("ExportSchedulesAsPsets", "false")
            options.AddOption("ExportSpecificSchedules", "false")
            options.AddOption(
                "ExportUserDefinedPsets",
                "true" if export_user_defined_properties else "false"
            )

            # User-defined property export follows the optional IN[1] mapping.

            options.AddOption("ExportPartsAsBuildingElements", "true")
            options.AddOption("ExportSolidModelRep", "true")
            options.AddOption("UseActiveViewGeometry", "true")
            options.AddOption("UseFamilyAndTypeNameForReference", "false")
            options.AddOption("Use2DRoomBoundaryForVolume", "false")
            options.AddOption("IncludeSiteElevation", "false")
            options.AddOption("StoreIFCGUID", "true")
            options.AddOption("ExportBoundingBox", "false")
            options.AddOption("UseOnlyTriangulation", "false")
            options.AddOption("UseTypeNameOnlyForIfcType", "true")
            options.AddOption("UseVisibleRevitNameAsEntityName", "false")
            options.AddOption("TessellationLevelOfDetail", "0.5")

            # Revit 2027 export workaround retained from your script.
            # IMPORTANT: In this Revit 2027/Dynamo context, Document.Export
            # requires an open transaction (as shown by the reported
            # ModificationOutsideTransactionException). The mapping-template
            # activation transaction above is already committed; this is a
            # separate transaction for the actual export operation.
            export_transaction = Transaction(doc, "Export IFC - " + filename)
            export_transaction.Start()

            success = doc.GetType().InvokeMember(
                "Export",
                BindingFlags.InvokeMethod,
                None,
                doc,
                (folder, filename, options)
            )

            # Commit only after the export call returns successfully.
            if success:
                export_transaction.Commit()
            else:
                export_transaction.RollBack()

            export_transaction.Dispose()
            export_transaction = None

            expected_file = os.path.join(folder, filename + ".ifc")
            file_exists = os.path.exists(expected_file)

            if success and file_exists:
                results.append(
                    "SUCCESS: " + view.Name + " -> " + expected_file +
                    " | Parameter Mapping: " + active_mapping_label
                )
            else:
                results.append(
                    "CHECK: " + view.Name +
                    " | Export returned: " + str(success) +
                    " | File exists: " + str(file_exists) +
                    " | Parameter Mapping: " + active_mapping_label +
                    " | Expected: " + expected_file
                )

        except Exception:
            if export_transaction is not None:
                try:
                    if export_transaction.GetStatus().ToString() == "Started":
                        export_transaction.RollBack()
                    export_transaction.Dispose()
                except:
                    pass
                export_transaction = None

            results.append(
                "FAILED: " + view.Name + "\n" + traceback.format_exc()
            )
        finally:
            if options is not None:
                try:
                    options.Dispose()
                except:
                    pass
                options = None

    OUT = results

except Exception:
    OUT = [
        "PYTHON/API EXCEPTION",
        traceback.format_exc()
    ]   
