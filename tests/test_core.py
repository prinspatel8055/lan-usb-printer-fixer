"""Unit and integration tests for Smart Printer Studio."""

from __future__ import annotations

import os
import tempfile
import unittest

from docx import Document
from fastapi.testclient import TestClient

from lan_printer_fixer.document_printer import (
    _convert_docx_via_reportlab,
    parse_page_range,
    prepare_document,
    render_pdf_preview_png,
)
from lan_printer_fixer.i18n import TEXTS, tr
from lan_printer_fixer.network_scanner import (
    _detect_brand,
    build_snmp_v1_get,
    extract_snmp_strings,
    parse_target_ips,
)
from lan_printer_fixer.printer_manager import PrinterInfo
from lan_printer_fixer.usb_driver_manager import UsbPrinterDevice, parse_page_or_vid_pid
from lan_printer_fixer.web_server import create_app


class TestNetworkScannerHelpers(unittest.TestCase):
    def test_parse_target_ips_cidr_24(self) -> None:
        ips = parse_target_ips("192.168.15.0/24")
        self.assertEqual(len(ips), 254)
        self.assertEqual(ips[0], "192.168.15.1")
        self.assertEqual(ips[-1], "192.168.15.254")

    def test_parse_target_ips_range_shorthand(self) -> None:
        ips = parse_target_ips("192.168.1.10-15")
        self.assertEqual(
            ips,
            [
                "192.168.1.10",
                "192.168.1.11",
                "192.168.1.12",
                "192.168.1.13",
                "192.168.1.14",
                "192.168.1.15",
            ],
        )

    def test_parse_target_ips_single(self) -> None:
        self.assertEqual(parse_target_ips("192.168.15.55"), ["192.168.15.55"])

    def test_snmp_packet_and_string_extraction(self) -> None:
        pkt = build_snmp_v1_get("1.3.6.1.2.1.25.3.2.1.3.1", community="public", request_id=42)
        self.assertTrue(pkt.startswith(b"\x30"))
        self.assertIn(b"public", pkt)

        fake_resp = b"\x30\x22\x02\x01\x00\x04\x06public\xa2\x15\x04\x11EPSON M200 Series"
        extracted = extract_snmp_strings(fake_resp)
        self.assertEqual(extracted, ["EPSON M200 Series"])

    def test_brand_detection(self) -> None:
        self.assertEqual(_detect_brand("EPSON M200 Series Network Printer"), "Epson")
        self.assertEqual(_detect_brand("HP LaserJet Pro MFP"), "Hp")
        self.assertEqual(_detect_brand("Unknown Router"), "")


class TestPrinterMetadata(unittest.TestCase):
    def test_port_type_classification(self) -> None:
        p_usb = PrinterInfo("EPSON M200", "EPSON M200", "USB001", "", "Dynamic Print Monitor", "Normal", False, True, False, 0)
        self.assertEqual(p_usb.port_type, "USB")
        self.assertFalse(p_usb.is_virtual)

        p_lan = PrinterInfo("EPSON M200 (LAN)", "EPSON M200", "IP_192.168.15.50", "192.168.15.50", "TCPMON", "Normal", False, False, False, 0)
        self.assertEqual(p_lan.port_type, "TCP/IP (LAN)")

        p_wsd = PrinterInfo("HP", "HP", "WSD-1234", "", "WSD Port", "Offline", True, False, False, 1)
        self.assertEqual(p_wsd.port_type, "WSD (Network)")

        p_pdf = PrinterInfo("Microsoft Print to PDF", "Microsoft Print To PDF", "PORTPROMPT:", "", "Local Monitor", "Normal", False, False, False, 0)
        self.assertTrue(p_pdf.is_virtual)


class TestUsbDriverHelpers(unittest.TestCase):
    def test_usb_device_driver_status_and_url(self) -> None:
        dev = UsbPrinterDevice(
            friendly_name="EPSON M200 Series",
            instance_id=r"USB\VID_04B8&PID_089E\12345",
            pnp_class="Unknown",
            status="Error",
            manufacturer="EPSON",
            hardware_ids=[r"USB\VID_04B8&PID_089E"],
            error_code=28,
            driver_installed=False,
            service="",
        )
        self.assertTrue(dev.needs_driver)
        self.assertIn("epson.com", dev.support_url)
        self.assertEqual(parse_page_or_vid_pid(dev.instance_id), ("04B8", "089E"))


class TestDocumentPrintingPipeline(unittest.TestCase):
    def test_parse_page_range(self) -> None:
        self.assertEqual(parse_page_range("", 5), [0, 1, 2, 3, 4])
        self.assertEqual(parse_page_range("all", 3), [0, 1, 2])
        self.assertEqual(parse_page_range("1-3, 5, 2", 6), [0, 1, 2, 4])
        with self.assertRaises(ValueError):
            parse_page_range("1-10", 5)

    def test_docx_and_txt_prepare_and_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            docx_path = os.path.join(tmp, "sample.docx")
            doc = Document()
            doc.add_heading("Test Invoice", level=1)
            doc.add_paragraph("Printer test paragraph for EPSON M200.")
            tbl = doc.add_table(rows=2, cols=2)
            tbl.cell(0, 0).text = "Item"
            tbl.cell(0, 1).text = "Qty"
            tbl.cell(1, 0).text = "Paper"
            tbl.cell(1, 1).text = "10"
            doc.save(docx_path)

            out_pdf = os.path.join(tmp, "fallback.pdf")
            ok, conv = _convert_docx_via_reportlab(docx_path, out_pdf)
            self.assertTrue(ok)
            self.assertTrue(os.path.isfile(out_pdf))
            self.assertIn("ReportLab", conv)

            prep = prepare_document(docx_path, tmp)
            self.assertGreaterEqual(prep.page_count, 1)
            png = render_pdf_preview_png(prep.pdf_path, page_index=0)
            self.assertTrue(png.startswith(b"\x89PNG"))

            txt_path = os.path.join(tmp, "note.txt")
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write("Hello LAN Printer!")
            prep_txt = prepare_document(txt_path, tmp)
            self.assertEqual(prep_txt.page_count, 1)


class TestWebApiEndpoints(unittest.TestCase):
    def test_index_state_and_document_upload_preview(self) -> None:
        app = create_app()
        with TestClient(app) as client:
            r_home = client.get("/")
            self.assertEqual(r_home.status_code, 200)
            self.assertIn("Smart Printer", r_home.text)

            r_state = client.get("/api/state")
            self.assertEqual(r_state.status_code, 200)
            data = r_state.json()
            self.assertIn("printers", data)
            self.assertIn("usb_devices", data)
            self.assertIn("watchdog", data)

            with tempfile.TemporaryDirectory() as tmp:
                docx_path = os.path.join(tmp, "upload_test.docx")
                doc = Document()
                doc.add_paragraph("Upload print preview check")
                doc.save(docx_path)

                with open(docx_path, "rb") as f:
                    r_up = client.post(
                        "/api/print/upload",
                        files={"file": ("upload_test.docx", f, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
                    )
                self.assertEqual(r_up.status_code, 200)
                up_json = r_up.json()
                self.assertGreaterEqual(up_json["page_count"], 1)

                r_prev = client.get(up_json["preview_url"])
                self.assertEqual(r_prev.status_code, 200)
                self.assertTrue(r_prev.content.startswith(b"\x89PNG"))

                # Pre-print validation should prevent jamming an unplugged USB printer
                r_send = client.post(
                    "/api/print/send",
                    json={
                        "doc_id": up_json["doc_id"],
                        "printer_name": "EPSON M200 Series",
                        "copies": 1,
                        "page_range": "1",
                        "grayscale": False,
                        "auto_fix_first": False,
                    },
                )
                self.assertEqual(r_send.status_code, 200)
                send_json = r_send.json()
                self.assertFalse(send_json["ok"])
                self.assertEqual(send_json["reason"], "usb_unplugged")


class TestTranslations(unittest.TestCase):
    def test_all_english_keys_exist_in_gujarati(self) -> None:
        self.assertEqual(set(TEXTS["en"].keys()), set(TEXTS["gu"].keys()))
        for key in TEXTS["en"]:
            self.assertTrue(tr("gu", key))
            self.assertTrue(tr("en", key))


if __name__ == "__main__":
    unittest.main()
