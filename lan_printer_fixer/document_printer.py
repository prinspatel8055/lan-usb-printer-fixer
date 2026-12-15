"""Direct PDF, Word (.docx/.doc), Text, and Image printing pipeline via Windows GDI."""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass

import fitz  # PyMuPDF
from PIL import Image, ImageWin

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".doc", ".txt", ".png", ".jpg", ".jpeg", ".bmp"}


@dataclass
class PreparedDocument:
    doc_id: str
    original_name: str
    pdf_path: str
    page_count: int
    converter_used: str


def parse_page_range(range_spec: str, total_pages: int) -> list[int]:
    """Parse 1-based page range string (e.g. '1-3, 5') into sorted 0-based page indices."""
    if total_pages <= 0:
        return []
    spec = (range_spec or "").strip().lower()
    if not spec or spec == "all":
        return list(range(total_pages))

    indices: list[int] = []
    seen: set[int] = set()
    for part in spec.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError(f"Invalid page range segment: '{token}'")
            start_p = int(bounds[0].strip())
            end_p = int(bounds[1].strip())
            if start_p < 1 or end_p < start_p or end_p > total_pages:
                raise ValueError(f"Page range '{token}' is out of bounds (1-{total_pages}).")
            for p in range(start_p - 1, end_p):
                if p not in seen:
                    seen.add(p)
                    indices.append(p)
        else:
            if not token.isdigit():
                raise ValueError(f"Invalid page number: '{token}'")
            p_num = int(token)
            if p_num < 1 or p_num > total_pages:
                raise ValueError(f"Page {p_num} is out of bounds (1-{total_pages}).")
            if (p_num - 1) not in seen:
                seen.add(p_num - 1)
                indices.append(p_num - 1)

    if not indices:
        raise ValueError("No valid pages selected.")
    return indices


def _convert_word_via_com(input_path: str, output_pdf_path: str) -> tuple[bool, str]:
    """Convert .doc/.docx to PDF using Microsoft Word COM automation if installed."""
    try:
        import pythoncom
        import win32com.client
    except Exception as exc:
        return False, f"COM unavailable: {exc}"

    word = None
    doc = None
    pythoncom.CoInitialize()
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(os.path.abspath(input_path), ReadOnly=True)
        # 17 = wdFormatPDF
        doc.SaveAs2(os.path.abspath(output_pdf_path), FileFormat=17)
        return True, "Microsoft Word COM"
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            if doc is not None:
                doc.Close(SaveChanges=False)
        except Exception:
            pass
        try:
            if word is not None:
                word.Quit()
        except Exception:
            pass
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass


def _convert_docx_via_reportlab(input_path: str, output_pdf_path: str) -> tuple[bool, str]:
    """Fallback pure-Python converter for .docx using python-docx + reportlab."""
    from docx import Document
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    document = Document(input_path)
    pdf = SimpleDocTemplate(
        output_pdf_path,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
    )
    styles = getSampleStyleSheet()
    body_style = ParagraphStyle(
        "DocxBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10.5,
        leading=14,
        spaceAfter=6,
    )
    h1_style = ParagraphStyle(
        "DocxH1",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=20,
        spaceAfter=8,
    )
    h2_style = ParagraphStyle(
        "DocxH2",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=13,
        leading=17,
        spaceAfter=6,
    )

    def _escape(txt: str) -> str:
        return txt.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    story = []
    for para in document.paragraphs:
        txt = para.text.strip()
        if not txt:
            story.append(Spacer(1, 5))
            continue
        style_name = (para.style.name or "").lower() if para.style else ""
        if "heading 1" in style_name or style_name == "title":
            story.append(Paragraph(_escape(txt), h1_style))
        elif "heading" in style_name:
            story.append(Paragraph(_escape(txt), h2_style))
        else:
            story.append(Paragraph(_escape(txt), body_style))

    for tbl in document.tables:
        rows = []
        for row in tbl.rows:
            rows.append([Paragraph(_escape(cell.text.strip()), body_style) for cell in row.cells])
        if rows:
            t = Table(rows, repeatRows=1)
            t.setStyle(
                TableStyle(
                    [
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F5F9")),
                    ]
                )
            )
            story.append(Spacer(1, 6))
            story.append(t)
            story.append(Spacer(1, 8))

    if not story:
        story.append(Paragraph("(Empty document)", body_style))

    pdf.build(story)
    return True, "python-docx + ReportLab"


def _convert_text_to_pdf(input_path: str, output_pdf_path: str) -> tuple[bool, str]:
    """Convert plain text file to clean A4 PDF."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    with open(input_path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()

    pdf = SimpleDocTemplate(
        output_pdf_path,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )
    style = getSampleStyleSheet()["Normal"]
    story = []
    for line in lines:
        safe = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if safe.strip():
            story.append(Paragraph(safe, style))
        else:
            story.append(Spacer(1, 6))
    if not story:
        story.append(Paragraph("(Empty file)", style))
    pdf.build(story)
    return True, "ReportLab Text->PDF"


def _convert_image_to_pdf(input_path: str, output_pdf_path: str) -> tuple[bool, str]:
    """Convert an image file into a single-page PDF using PyMuPDF."""
    with Image.open(input_path) as img:
        w, h = img.size
    doc = fitz.open()
    page = doc.new_page(width=w, height=h)
    page.insert_image(fitz.Rect(0, 0, w, h), filename=input_path)
    doc.save(output_pdf_path)
    doc.close()
    return True, "PyMuPDF Image->PDF"


def prepare_document(input_path: str, storage_dir: str, original_name: str | None = None) -> PreparedDocument:
    """Validate and convert an uploaded PDF/Word/Text/Image file into a printable PDF."""
    os.makedirs(storage_dir, exist_ok=True)
    display_name = original_name or os.path.basename(input_path)
    ext = os.path.splitext(display_name)[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file type '{ext}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}")

    doc_id = uuid.uuid4().hex[:12]
    pdf_path = os.path.join(storage_dir, f"{doc_id}.pdf")

    if ext == ".pdf":
        with fitz.open(input_path) as pdf:
            page_count = pdf.page_count
        if os.path.abspath(input_path) != os.path.abspath(pdf_path):
            with open(input_path, "rb") as src, open(pdf_path, "wb") as dst:
                dst.write(src.read())
        converter = "Direct PDF"
    elif ext in (".docx", ".doc"):
        ok, converter = _convert_word_via_com(input_path, pdf_path)
        if not ok:
            if ext == ".doc":
                raise RuntimeError(
                    "Legacy .doc file requires Microsoft Word installed to convert. Please save as .docx or .pdf."
                )
            ok2, converter = _convert_docx_via_reportlab(input_path, pdf_path)
            if not ok2:
                raise RuntimeError("Failed to convert .docx file to PDF.")
        with fitz.open(pdf_path) as pdf:
            page_count = pdf.page_count
    elif ext == ".txt":
        _, converter = _convert_text_to_pdf(input_path, pdf_path)
        with fitz.open(pdf_path) as pdf:
            page_count = pdf.page_count
    else:
        _, converter = _convert_image_to_pdf(input_path, pdf_path)
        with fitz.open(pdf_path) as pdf:
            page_count = pdf.page_count

    return PreparedDocument(
        doc_id=doc_id,
        original_name=display_name,
        pdf_path=pdf_path,
        page_count=page_count,
        converter_used=converter,
    )


def render_pdf_preview_png(pdf_path: str, page_index: int = 0, max_width: int = 900) -> bytes:
    """Render a PDF page to PNG bytes for live preview in the frontend."""
    with fitz.open(pdf_path) as doc:
        if doc.page_count == 0:
            raise ValueError("PDF has 0 pages.")
        idx = max(0, min(page_index, doc.page_count - 1))
        page = doc.load_page(idx)
        scale = min(2.0, max(0.5, max_width / max(1.0, page.rect.width)))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        return pix.tobytes("png")


def print_pdf_file(
    pdf_path: str,
    printer_name: str,
    copies: int = 1,
    page_range: str = "",
    grayscale: bool = False,
    job_title: str = "LAN Printer Fixer Document",
) -> tuple[bool, str]:
    """Print selected pages of a PDF directly to any Windows printer via GDI Device Context."""
    if not os.path.isfile(pdf_path):
        return False, "Prepared PDF file not found."
    if not printer_name:
        return False, "No printer selected."

    try:
        import win32con
        import win32print
        import win32ui
    except Exception as exc:
        return False, f"pywin32 print modules unavailable: {exc}"

    copies = max(1, min(int(copies or 1), 25))

    try:
        with fitz.open(pdf_path) as pdf_doc:
            total_pages = pdf_doc.page_count
            selected_indices = parse_page_range(page_range, total_pages)

            # Verify printer exists
            hprinter = win32print.OpenPrinter(printer_name)
            win32print.ClosePrinter(hprinter)

            hdc = win32ui.CreateDC()
            hdc.CreatePrinterDC(printer_name)
            try:
                printable_w = hdc.GetDeviceCaps(win32con.HORZRES)
                printable_h = hdc.GetDeviceCaps(win32con.VERTRES)
                dpi_x = hdc.GetDeviceCaps(win32con.LOGPIXELSX) or 300
                dpi_y = hdc.GetDeviceCaps(win32con.LOGPIXELSY) or 300

                render_dpi = min(240, max(150, min(dpi_x, dpi_y)))
                scale = render_dpi / 72.0

                safe_title = re.sub(r"[^\w\-. ()]+", "_", job_title)[:80]
                hdc.StartDoc(safe_title)
                try:
                    for _copy in range(copies):
                        for page_idx in selected_indices:
                            page = pdf_doc.load_page(page_idx)
                            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                            if grayscale:
                                img = img.convert("L").convert("RGB")

                            # Fit page inside printable area preserving aspect ratio
                            ratio = min(printable_w / img.width, printable_h / img.height)
                            draw_w = int(img.width * ratio)
                            draw_h = int(img.height * ratio)
                            x0 = (printable_w - draw_w) // 2
                            y0 = (printable_h - draw_h) // 2
                            x1 = x0 + draw_w
                            y1 = y0 + draw_h

                            hdc.StartPage()
                            dib = ImageWin.Dib(img)
                            dib.draw(hdc.GetHandleOutput(), (x0, y0, x1, y1))
                            hdc.EndPage()
                    hdc.EndDoc()
                except Exception:
                    try:
                        hdc.AbortDoc()
                    except Exception:
                        pass
                    raise
            finally:
                hdc.DeleteDC()

        return (
            True,
            f"Sent {len(selected_indices)} page(s) x {copies} copy/copies of '{job_title}' to '{printer_name}'.",
        )
    except Exception as exc:
        return False, f"Printing failed on '{printer_name}': {exc}"
