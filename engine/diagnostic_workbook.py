"""诊断参数 Excel 往返。例 import_workbook(export_workbook(setup()["diagnostics"]["rows"]))。

导出当前已保存的三组参数，导入按测点 ID 对齐。文件只在内存中处理，
返回 rows 供浏览器预览，用户保存前不改变计算参数。
"""

import math
import re
from io import BytesIO
from zipfile import BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from .data import read

GROUPS = ("MPT", "MPN", "FLUX")
FIELDS = ("channel", "unit", "RC", "k", "database", "id")
UNITS = {
    "MPT": ("T_V", "mT_V", "G_V"),
    "MPN": ("T_V", "mT_V", "G_V"),
    "FLUX": ("Web_V", "Wb_V", "mWb_V"),
}


def headings(group):
    """前四列可编辑。RC 沿用源表单位，磁通环的 RC 原表未标单位。"""
    rc = "RC（原表）" if group == "FLUX" else "RC / ms"
    return ("原始电压通道", "unit", rc, "系数 k", "数据库通道", "测点 ID")


def checked_rows(rows):
    """校验整表并恢复装置顺序，防止 Excel 排序后行号与物理测点错位。"""
    source = {r["id"]: r for r in read("diagnostics")["rows"]}
    mapping = read("result_channels")["sensors"]
    result, channels = {}, set()
    for row in rows:
        name = row["id"]
        group = row["group"]
        if name not in source or source[name]["group"] != group:
            raise ValueError(f"{group} 中的测点 ID「{name}」与装置表不符")
        if name in result:
            raise ValueError(f"{group} 的测点 ID {name} 重复")
        if row["database"] != mapping[name]["database"]:
            raise ValueError(f"{name} 的数据库通道应为 {mapping[name]['database']}，请检查整行对应关系")
        channel = row["channel"].strip() if isinstance(row["channel"], str) else ""
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", channel):
            raise ValueError(f"{name} 的原始电压通道为空或格式不正确")
        if channel.upper() in channels:
            raise ValueError(f"原始电压通道 {channel} 重复，请核对 {name}")
        channels.add(channel.upper())
        if row["unit"] not in UNITS[group]:
            raise ValueError(f"{name} 的 unit 应为 {'、'.join(UNITS[group])} 之一")
        # 旧表部分 RC 非正或等于 k，在页面保留核对标记，不擅自修正。
        for key in ("RC", "k"):
            if type(row[key]) not in (int, float) or not math.isfinite(row[key]):
                raise ValueError(f"{name} 的 {key} 需要填写数值。公式请先复制并粘贴为值")
        result[name] = {
            **source[name],
            **mapping[name],
            "channel": channel,
            "unit": row["unit"],
            "RC": row["RC"],
            "k": row["k"],
        }
    missing = [name for name in source if name not in result]
    if missing:
        raise ValueError(f"缺少 {len(missing)} 个测点，请检查 {'、'.join(missing[:5])}")
    return [result[name] for name in source]


def export_workbook(rows):
    """输入当前三组参数，输出 .xlsx 字节。RC 与 k 保留数值本身，不使用页面显示值。"""
    rows = checked_rows(rows)
    book = Workbook()
    book.remove(book.active)
    for group in GROUPS:
        sheet = book.create_sheet(group)
        sheet.freeze_panes = "B2"
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.print_title_rows = "1:1"
        sheet.append(headings(group))
        sheet.row_dimensions[1].height = 28
        for j, width in enumerate((21, 15, 25, 26, 21, 17), 1):
            cell = sheet.cell(1, j)
            sheet.column_dimensions[cell.column_letter].width = width
            cell.font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="215BAB" if j <= 4 else "495E75")
            cell.alignment = Alignment(horizontal="center", vertical="center")
        sheet["A1"].comment = Comment("可修改前四列，排序请选中整张表。三张工作表均需保留。", "EXL-50U")
        sheet["C1"].comment = Comment("RC 只作积分器参数记录，不参与增益换算。", "EXL-50U")
        sheet["D1"].comment = Comment("去漂移并扣除 TF 拾取后，电压乘 k 得物理量。", "EXL-50U")
        sheet["E1"].comment = Comment("数据库和测点 ID 用于核对通道映射，请保留原值。", "EXL-50U")
        for row in rows:
            if row["group"] != group:
                continue
            sheet.append([row[key] for key in FIELDS])
            for cell in sheet[sheet.max_row]:
                editable = cell.column <= 4
                cell.font = Font(name="Consolas", size=11, color="134D98" if editable else "495E75")
                color = ("F1F6FD" if cell.row % 2 == 0 else "FFFFFF") if editable else "E8EEF5"
                cell.fill = PatternFill("solid", fgColor=color)
                if cell.column in (3, 4):
                    cell.number_format = "0.0################"
        sheet.auto_filter.ref = sheet.dimensions
        allowed = DataValidation(
            type="list",
            formula1='"' + ",".join(UNITS[group]) + '"',
            showErrorMessage=True,
            error="请从下拉列表选择本组单位",
        )
        sheet.add_data_validation(allowed)
        allowed.add(f"B2:B{sheet.max_row}")
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def import_workbook(data):
    """输入用户选取的 xlsx 文件字节，输出通过校验的全表。任一工作表错误时不导入。"""
    try:
        book = load_workbook(BytesIO(data), read_only=True, data_only=False)
    except (BadZipFile, KeyError, OSError, ValueError) as exc:
        raise ValueError("无法读取工作簿，请使用本页导出的 .xlsx 格式") from exc
    rows = []
    try:
        for group in GROUPS:
            if group not in book.sheetnames:
                raise ValueError(f"缺少工作表 {group}，请保留 MPT、MPN、FLUX 三张表")
            records = book[group].iter_rows(max_col=len(FIELDS), values_only=True)
            if next(records, None) != headings(group):
                raise ValueError(f"{group} 表头与导出格式不一致，请保留列名和列顺序")
            for record in records:
                if any(v is not None for v in record):
                    rows.append({"group": group, **dict(zip(FIELDS, record))})
    finally:
        book.close()
    return {"rows": checked_rows(rows)}
