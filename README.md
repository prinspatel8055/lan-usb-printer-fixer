# Smart Printer Studio — LAN, USB Auto-Driver, Auto-Fix & Direct Print

Modern desktop & web frontend software to fix LAN/USB printer software issues, auto-detect plugged USB cables, auto-download drivers, and directly print PDF, Word (`.docx`), Text, and Image files.

## Key Capabilities
1. **Modern Web App Frontend (`web/` + FastAPI)**:
   - Opens as a clean standalone desktop app window (via Edge/Chrome `--app` mode) with **Gujarati (Gujlish)** and **English** toggle.
2. **Universal Printer Auto-Fix & Live Watchdog (`lan_printer_fixer/auto_fixer.py`)**:
   - Select any printer (LAN, WSD, or USB) and auto-fix offline/paused flags, stuck Print Spooler queue, SNMP false-offline polling, firewall ports, and USB PnP status.
   - Background **Auto-Watchdog** monitors USB plug-ins and Spooler health automatically.
3. **USB Printer Detection & Auto-Driver Installer (`lan_printer_fixer/usb_driver_manager.py`)**:
   - Detects `USBPRINT` / `Printer` PnP devices as soon as you plug in a USB cable.
   - Triggers `pnputil /scan-devices`, checks DriverStore, searches & downloads official WHQL drivers via **Windows Update**, provides direct official brand driver links, and supports local `.INF` installation.
4. **Direct PDF / Word / Image Printing (`lan_printer_fixer/document_printer.py`)**:
   - Drag & drop `.pdf`, `.docx`, `.doc`, `.txt`, `.png`, `.jpg`, `.bmp` files, preview pages live, pick target printer, copies, page range, grayscale, and optional auto-fix before printing.
5. **LAN Printer Scanner & TCP/IP Binding**:
   - Discovers printers on your LAN cable (ports `9100`, `631`, `515`, `80`, `443`) with SNMP/HTTP model detection and switches USB/WSD printers to stable Standard TCP/IP ports.

## How to Run
- **Easy Launcher**: Double-click [Launch_LAN_Printer_Fixer.bat](Launch_LAN_Printer_Fixer.bat) (auto-requests Administrator privileges).
- **Command line**:
  - Modern Web UI: `python main.py`
  - Classic Tkinter UI: `python main.py --tkinter`
  - JSON Diagnostics: `python main.py --diagnose`
  - Run tests: `python -m unittest discover -s tests -v`
