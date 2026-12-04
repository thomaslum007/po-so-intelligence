"""MasterDataAdapter (§6.2, §14.1): product master import. Format: docs/MASTER_DATA_FORMAT.md (synthetic v1)."""

from po_core.masterdata.importer import (
    MAX_ROWS,
    ImportProblem,
    MasterImport,
    build_master,
    override_conflicts,
    read_csv_dir,
    read_master,
    read_workbook,
)

__all__ = [
    "MAX_ROWS",
    "ImportProblem",
    "MasterImport",
    "build_master",
    "override_conflicts",
    "read_csv_dir",
    "read_master",
    "read_workbook",
]
