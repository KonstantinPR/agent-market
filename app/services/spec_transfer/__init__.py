# -*- coding: utf-8 -*-
"""T-106: перенос спецификации Wildberries в шаблон Ozon.

Пакет не зависит от openpyxl: WB-выгрузки и шаблоны Ozon читаются собственным
ридером на zip+XML, а результат пишется точечной правкой двух XML внутри
копии шаблона — стили, data validation и defined names не переписываются.
"""
from .ozon_template import OzonTemplate, TemplateError, load_template
from .service import SpecTransferError, list_profiles, output_paths, resolve_folder, run, scan
from .transfer import TransferError, build_rows, load_profile
from .wb_spec import WbSpecError, load_wb_spec
from .writer import WriterError, write_filled
from .xlsx_lite import XlsxError, read_workbook

__all__ = [
    "OzonTemplate",
    "SpecTransferError",
    "TemplateError",
    "TransferError",
    "WbSpecError",
    "WriterError",
    "XlsxError",
    "build_rows",
    "list_profiles",
    "load_profile",
    "load_template",
    "load_wb_spec",
    "output_paths",
    "read_workbook",
    "resolve_folder",
    "run",
    "scan",
    "write_filled",
]
