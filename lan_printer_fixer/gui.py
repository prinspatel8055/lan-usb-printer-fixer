"""Modern Tkinter/ttk GUI for LAN Printer Fixer & Diagnostic Suite."""

from __future__ import annotations

import ctypes
import os
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from tkinter import messagebox, ttk
from typing import Callable

from .admin import is_admin, relaunch_as_admin
from .firewall_net import (
    enable_printer_firewall_rules,
    flush_network_caches,
    get_network_profiles,
    get_printer_firewall_status,
    set_profile_private,
)
from .i18n import tr
from .network_scanner import (
    DiscoveredDevice,
    NetworkInterfaceInfo,
    get_arp_neighbors,
    get_local_interfaces,
    parse_target_ips,
    ping_host,
    probe_device,
    scan_lan_for_printers,
)
from .printer_manager import (
    PrinterInfo,
    PrintJobInfo,
    SpoolerHealth,
    add_lan_printer_copy,
    bind_printer_to_lan_ip,
    cancel_all_jobs_for_printer,
    cancel_print_job,
    clear_printer_offline_and_pause,
    clear_stuck_spooler_queue,
    disable_snmp_on_port,
    get_spooler_health,
    list_print_jobs,
    list_printers,
    restart_spooler,
    run_auto_repair_all,
    send_test_page,
    set_default_printer,
)


def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class LanPrinterFixerApp:
    """Main desktop application window."""

    def __init__(self, root: tk.Tk, default_lang: str = "gu") -> None:
        self.root = root
        self.lang = default_lang
        self.admin_mode = is_admin()
        self.busy = False

        self.interfaces: list[NetworkInterfaceInfo] = []
        self.printers: list[PrinterInfo] = []
        self.jobs: list[PrintJobInfo] = []
        self.discovered: list[DiscoveredDevice] = []
        self.spooler_health = SpoolerHealth("Unknown", "Unknown", 0, "")

        self._configure_styles()
        self._build_ui()
        self._apply_language()
        self.refresh_all()

    def _configure_styles(self) -> None:
        self.root.geometry("1120x740")
        self.root.minsize(960, 640)
        self.root.configure(bg="#F3F5F9")

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure(".", font=("Segoe UI", 10))
        style.configure("TFrame", background="#F3F5F9")
        style.configure("Card.TFrame", background="#FFFFFF", relief="solid", borderwidth=1)
        style.configure("Header.TFrame", background="#1E293B")
        style.configure("HeaderTitle.TLabel", background="#1E293B", foreground="#FFFFFF", font=("Segoe UI", 15, "bold"))
        style.configure("HeaderSub.TLabel", background="#1E293B", foreground="#CBD5E1", font=("Segoe UI", 9))
        style.configure("CardTitle.TLabel", background="#FFFFFF", foreground="#0F172A", font=("Segoe UI", 11, "bold"))
        style.configure("CardBody.TLabel", background="#FFFFFF", foreground="#334155", font=("Segoe UI", 10))
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"), padding=(12, 7))
        style.configure("TButton", padding=(10, 6))
        style.configure("TNotebook.Tab", font=("Segoe UI", 10, "bold"), padding=(14, 8))
        style.configure("Treeview", rowheight=26, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

    def _t(self, key: str) -> str:
        return tr(self.lang, key)

    def _build_ui(self) -> None:
        # Top Header Bar
        header = ttk.Frame(self.root, style="Header.TFrame", padding=(16, 12))
        header.pack(fill="x")

        left_hdr = ttk.Frame(header, style="Header.TFrame")
        left_hdr.pack(side="left", fill="x", expand=True)

        self.lbl_title = ttk.Label(left_hdr, style="HeaderTitle.TLabel")
        self.lbl_title.pack(anchor="w")
        self.lbl_sub = ttk.Label(left_hdr, style="HeaderSub.TLabel")
        self.lbl_sub.pack(anchor="w", pady=(2, 0))

        right_hdr = ttk.Frame(header, style="Header.TFrame")
        right_hdr.pack(side="right")

        self.lbl_lang = ttk.Label(right_hdr, style="HeaderSub.TLabel")
        self.lbl_lang.pack(side="left", padx=(0, 6))

        self.lang_var = tk.StringVar(value="Gujarati (Gujlish)" if self.lang == "gu" else "English")
        self.cmb_lang = ttk.Combobox(
            right_hdr,
            textvariable=self.lang_var,
            values=["Gujarati (Gujlish)", "English"],
            state="readonly",
            width=18,
        )
        self.cmb_lang.pack(side="left", padx=(0, 12))
        self.cmb_lang.bind("<<ComboboxSelected>>", self._on_lang_change)

        self.lbl_admin = tk.Label(
            right_hdr,
            font=("Segoe UI", 9, "bold"),
            padx=10,
            pady=4,
            bg="#16A34A" if self.admin_mode else "#D97706",
            fg="#FFFFFF",
        )
        self.lbl_admin.pack(side="left", padx=(0, 8))

        self.btn_elevate = ttk.Button(right_hdr, command=self._on_elevate)
        if not self.admin_mode:
            self.btn_elevate.pack(side="left", padx=(0, 8))

        self.btn_refresh = ttk.Button(right_hdr, command=self.refresh_all)
        self.btn_refresh.pack(side="left")

        # Main Notebook
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(10, 6))

        self.tab_dash = ttk.Frame(self.notebook, padding=10)
        self.tab_scan = ttk.Frame(self.notebook, padding=10)
        self.tab_printers = ttk.Frame(self.notebook, padding=10)
        self.tab_network = ttk.Frame(self.notebook, padding=10)

        self.notebook.add(self.tab_dash, text="")
        self.notebook.add(self.tab_scan, text="")
        self.notebook.add(self.tab_printers, text="")
        self.notebook.add(self.tab_network, text="")

        self._build_dashboard_tab()
        self._build_scanner_tab()
        self._build_printers_tab()
        self._build_network_tab()

        # Status Bar
        status_bar = ttk.Frame(self.root, padding=(12, 4))
        status_bar.pack(fill="x", side="bottom")
        self.status_var = tk.StringVar(value="Ready.")
        self.lbl_status = ttk.Label(status_bar, textvariable=self.status_var, foreground="#475569")
        self.lbl_status.pack(side="left")
        self.progress = ttk.Progressbar(status_bar, mode="determinate", length=220)
        self.progress.pack(side="right")

    def _build_dashboard_tab(self) -> None:
        top_row = ttk.Frame(self.tab_dash)
        top_row.pack(fill="x", pady=(0, 10))

        # Health Card
        self.card_health = ttk.Frame(top_row, style="Card.TFrame", padding=14)
        self.card_health.pack(side="left", fill="both", expand=True, padx=(0, 8))
        self.lbl_health_title = ttk.Label(self.card_health, style="CardTitle.TLabel")
        self.lbl_health_title.pack(anchor="w", pady=(0, 8))

        grid = ttk.Frame(self.card_health)
        grid.pack(fill="x")
        grid.configure(style="Card.TFrame")

        self.val_spooler = tk.StringVar(value="Checking...")
        self.val_stuck = tk.StringVar(value="Checking...")
        self.val_lan = tk.StringVar(value="Checking...")
        self.val_printers = tk.StringVar(value="Checking...")

        self.lbl_spooler_k = ttk.Label(grid, style="CardBody.TLabel")
        self.lbl_stuck_k = ttk.Label(grid, style="CardBody.TLabel")
        self.lbl_lan_k = ttk.Label(grid, style="CardBody.TLabel")
        self.lbl_printers_k = ttk.Label(grid, style="CardBody.TLabel")

        rows = [
            (self.lbl_spooler_k, self.val_spooler),
            (self.lbl_stuck_k, self.val_stuck),
            (self.lbl_lan_k, self.val_lan),
            (self.lbl_printers_k, self.val_printers),
        ]
        for idx, (lbl_k, var_v) in enumerate(rows):
            lbl_k.grid(row=idx, column=0, sticky="w", pady=3, padx=(0, 12))
            ttk.Label(grid, textvariable=var_v, style="CardBody.TLabel", font=("Segoe UI", 10, "bold")).grid(
                row=idx, column=1, sticky="w", pady=3
            )

        # Advice Card
        self.card_advice = ttk.Frame(top_row, style="Card.TFrame", padding=14)
        self.card_advice.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self.lbl_advice_title = ttk.Label(self.card_advice, style="CardTitle.TLabel")
        self.lbl_advice_title.pack(anchor="w", pady=(0, 6))
        self.txt_advice = tk.Text(
            self.card_advice,
            height=6,
            wrap="word",
            relief="flat",
            bg="#F8FAFC",
            fg="#1E293B",
            font=("Segoe UI", 9),
            padx=8,
            pady=6,
        )
        self.txt_advice.pack(fill="both", expand=True)
        self.txt_advice.configure(state="disabled")

        # Action Buttons
        actions = ttk.Frame(self.tab_dash)
        actions.pack(fill="x", pady=(0, 10))
        self.btn_autofix = ttk.Button(actions, style="Primary.TButton", command=self._on_auto_fix)
        self.btn_autofix.pack(side="left", padx=(0, 8))
        self.btn_clear_spooler = ttk.Button(actions, command=self._on_clear_spooler)
        self.btn_clear_spooler.pack(side="left", padx=(0, 8))
        self.btn_scan_quick = ttk.Button(actions, command=self._on_quick_scan_jump)
        self.btn_scan_quick.pack(side="left")

        # Log Box
        log_frame = ttk.Frame(self.tab_dash, style="Card.TFrame", padding=10)
        log_frame.pack(fill="both", expand=True)
        self.lbl_log_title = ttk.Label(log_frame, style="CardTitle.TLabel")
        self.lbl_log_title.pack(anchor="w", pady=(0, 6))

        log_scroll = ttk.Scrollbar(log_frame)
        log_scroll.pack(side="right", fill="y")
        self.txt_log = tk.Text(
            log_frame,
            wrap="word",
            bg="#0F172A",
            fg="#E2E8F0",
            font=("Consolas", 9),
            yscrollcommand=log_scroll.set,
            padx=8,
            pady=8,
        )
        self.txt_log.pack(fill="both", expand=True)
        log_scroll.config(command=self.txt_log.yview)
        self.txt_log.configure(state="disabled")

    def _build_scanner_tab(self) -> None:
        ctrl = ttk.Frame(self.tab_scan, style="Card.TFrame", padding=12)
        ctrl.pack(fill="x", pady=(0, 8))

        row1 = ttk.Frame(ctrl, style="Card.TFrame")
        row1.pack(fill="x", pady=(0, 6))
        self.lbl_scan_target = ttk.Label(row1, style="CardBody.TLabel")
        self.lbl_scan_target.pack(side="left", padx=(0, 8))

        self.scan_target_var = tk.StringVar()
        self.cmb_scan_target = ttk.Combobox(row1, textvariable=self.scan_target_var, width=52)
        self.cmb_scan_target.pack(side="left", padx=(0, 8), fill="x", expand=True)

        self.btn_start_scan = ttk.Button(row1, style="Primary.TButton", command=self._on_scan_lan)
        self.btn_start_scan.pack(side="left")

        row2 = ttk.Frame(ctrl, style="Card.TFrame")
        row2.pack(fill="x")
        self.only_printers_var = tk.BooleanVar(value=True)
        self.chk_only_printers = ttk.Checkbutton(row2, variable=self.only_printers_var)
        self.chk_only_printers.pack(side="left")

        self.lbl_manual_ip = ttk.Label(row2, style="CardBody.TLabel")
        self.lbl_manual_ip.pack(side="left", padx=(18, 6))
        self.manual_ip_var = tk.StringVar()
        ttk.Entry(row2, textvariable=self.manual_ip_var, width=18).pack(side="left", padx=(0, 6))
        self.btn_test_ip = ttk.Button(row2, command=self._on_test_single_ip)
        self.btn_test_ip.pack(side="left")

        # Results Treeview
        tbl_frame = ttk.Frame(self.tab_scan, style="Card.TFrame", padding=8)
        tbl_frame.pack(fill="both", expand=True, pady=(0, 8))

        cols = ("ip", "name", "brand", "ports", "latency", "printer")
        self.tree_scan = ttk.Treeview(tbl_frame, columns=cols, show="headings", selectmode="browse")
        for col, title, width in (
            ("ip", "IP Address", 130),
            ("name", "Detected Device / Model", 280),
            ("brand", "Brand", 100),
            ("ports", "Open Ports", 170),
            ("latency", "Ping/TCP ms", 95),
            ("printer", "Printer?", 95),
        ):
            self.tree_scan.heading(col, text=title)
            self.tree_scan.column(col, width=width, anchor="w")

        sb = ttk.Scrollbar(tbl_frame, orient="vertical", command=self.tree_scan.yview)
        self.tree_scan.configure(yscrollcommand=sb.set)
        self.tree_scan.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # Bottom bind panel
        bind_card = ttk.Frame(self.tab_scan, style="Card.TFrame", padding=12)
        bind_card.pack(fill="x")

        b_row1 = ttk.Frame(bind_card, style="Card.TFrame")
        b_row1.pack(fill="x", pady=(0, 6))
        self.lbl_target_printer = ttk.Label(b_row1, style="CardBody.TLabel")
        self.lbl_target_printer.pack(side="left", padx=(0, 8))
        self.target_printer_var = tk.StringVar()
        self.cmb_target_printer = ttk.Combobox(b_row1, textvariable=self.target_printer_var, state="readonly", width=36)
        self.cmb_target_printer.pack(side="left", padx=(0, 12))

        self.lbl_port_num = ttk.Label(b_row1, style="CardBody.TLabel")
        self.lbl_port_num.pack(side="left", padx=(0, 4))
        self.port_num_var = tk.StringVar(value="9100")
        ttk.Combobox(b_row1, textvariable=self.port_num_var, values=["9100", "515", "631"], width=7, state="readonly").pack(
            side="left", padx=(0, 12)
        )

        self.disable_snmp_var = tk.BooleanVar(value=True)
        self.chk_disable_snmp = ttk.Checkbutton(b_row1, variable=self.disable_snmp_var)
        self.chk_disable_snmp.pack(side="left")

        b_row2 = ttk.Frame(bind_card, style="Card.TFrame")
        b_row2.pack(fill="x")
        self.btn_bind_existing = ttk.Button(b_row2, style="Primary.TButton", command=self._on_bind_existing_printer)
        self.btn_bind_existing.pack(side="left", padx=(0, 8))
        self.btn_add_lan_copy = ttk.Button(b_row2, command=self._on_add_lan_copy)
        self.btn_add_lan_copy.pack(side="left", padx=(0, 8))
        self.btn_open_web = ttk.Button(b_row2, command=self._on_open_printer_web)
        self.btn_open_web.pack(side="left")

    def _build_printers_tab(self) -> None:
        # Printers List
        p_card = ttk.Frame(self.tab_printers, style="Card.TFrame", padding=10)
        p_card.pack(fill="both", expand=True, pady=(0, 8))
        self.lbl_printers_list = ttk.Label(p_card, style="CardTitle.TLabel")
        self.lbl_printers_list.pack(anchor="w", pady=(0, 6))

        cols = ("name", "port", "ptype", "ip", "status", "offline", "snmp", "jobs", "default")
        self.tree_printers = ttk.Treeview(p_card, columns=cols, show="headings", selectmode="browse", height=8)
        for col, title, width in (
            ("name", "Printer Name", 210),
            ("port", "Port", 120),
            ("ptype", "Type", 105),
            ("ip", "Host IP", 115),
            ("status", "Status", 90),
            ("offline", "Offline?", 70),
            ("snmp", "SNMP Poll", 80),
            ("jobs", "Jobs", 50),
            ("default", "Default", 65),
        ):
            self.tree_printers.heading(col, text=title)
            self.tree_printers.column(col, width=width, anchor="w")

        psb = ttk.Scrollbar(p_card, orient="vertical", command=self.tree_printers.yview)
        self.tree_printers.configure(yscrollcommand=psb.set)
        self.tree_printers.pack(side="left", fill="both", expand=True)
        psb.pack(side="right", fill="y")

        p_btns = ttk.Frame(self.tab_printers)
        p_btns.pack(fill="x", pady=(0, 10))
        self.btn_online = ttk.Button(p_btns, style="Primary.TButton", command=self._on_fix_offline)
        self.btn_online.pack(side="left", padx=(0, 6))
        self.btn_fix_snmp = ttk.Button(p_btns, command=self._on_disable_snmp)
        self.btn_fix_snmp.pack(side="left", padx=(0, 6))
        self.btn_default = ttk.Button(p_btns, command=self._on_set_default)
        self.btn_default.pack(side="left", padx=(0, 6))
        self.btn_test_page = ttk.Button(p_btns, command=self._on_send_test_page)
        self.btn_test_page.pack(side="left", padx=(0, 6))
        self.btn_restart_spooler = ttk.Button(p_btns, command=self._on_restart_spooler)
        self.btn_restart_spooler.pack(side="right")

        # Jobs List
        j_card = ttk.Frame(self.tab_printers, style="Card.TFrame", padding=10)
        j_card.pack(fill="both", expand=True)
        self.lbl_jobs_list = ttk.Label(j_card, style="CardTitle.TLabel")
        self.lbl_jobs_list.pack(anchor="w", pady=(0, 6))

        jcols = ("id", "printer", "doc", "user", "status", "submitted")
        self.tree_jobs = ttk.Treeview(j_card, columns=jcols, show="headings", selectmode="browse", height=6)
        for col, title, width in (
            ("id", "Job ID", 65),
            ("printer", "Printer", 200),
            ("doc", "Document", 280),
            ("user", "User", 110),
            ("status", "Job Status", 130),
            ("submitted", "Submitted", 150),
        ):
            self.tree_jobs.heading(col, text=title)
            self.tree_jobs.column(col, width=width, anchor="w")

        jsb = ttk.Scrollbar(j_card, orient="vertical", command=self.tree_jobs.yview)
        self.tree_jobs.configure(yscrollcommand=jsb.set)
        self.tree_jobs.pack(side="left", fill="both", expand=True)
        jsb.pack(side="right", fill="y")

        j_btns = ttk.Frame(self.tab_printers)
        j_btns.pack(fill="x", pady=(6, 0))
        self.btn_cancel_job = ttk.Button(j_btns, command=self._on_cancel_job)
        self.btn_cancel_job.pack(side="left", padx=(0, 6))
        self.btn_cancel_all_jobs = ttk.Button(j_btns, command=self._on_cancel_all_jobs)
        self.btn_cancel_all_jobs.pack(side="left")

    def _build_network_tab(self) -> None:
        # Network Profiles
        n_card = ttk.Frame(self.tab_network, style="Card.TFrame", padding=12)
        n_card.pack(fill="x", pady=(0, 10))
        self.lbl_net_profiles = ttk.Label(n_card, style="CardTitle.TLabel")
        self.lbl_net_profiles.pack(anchor="w", pady=(0, 6))

        ncols = ("alias", "name", "category", "connectivity")
        self.tree_profiles = ttk.Treeview(n_card, columns=ncols, show="headings", selectmode="browse", height=5)
        for col, title, width in (
            ("alias", "Interface", 190),
            ("name", "Network Name", 240),
            ("category", "Profile (Public/Private)", 170),
            ("connectivity", "IPv4 Connectivity", 170),
        ):
            self.tree_profiles.heading(col, text=title)
            self.tree_profiles.column(col, width=width, anchor="w")
        self.tree_profiles.pack(fill="x", pady=(0, 8))

        self.btn_set_private = ttk.Button(n_card, style="Primary.TButton", command=self._on_set_private)
        self.btn_set_private.pack(anchor="w")

        # Firewall Card
        f_card = ttk.Frame(self.tab_network, style="Card.TFrame", padding=12)
        f_card.pack(fill="x", pady=(0, 10))
        self.lbl_fw_title = ttk.Label(f_card, style="CardTitle.TLabel")
        self.lbl_fw_title.pack(anchor="w", pady=(0, 6))
        self.fw_info_var = tk.StringVar(value="Checking firewall...")
        ttk.Label(f_card, textvariable=self.fw_info_var, style="CardBody.TLabel").pack(anchor="w", pady=(0, 8))

        fw_btns = ttk.Frame(f_card, style="Card.TFrame")
        fw_btns.pack(fill="x")
        self.btn_fix_fw = ttk.Button(fw_btns, style="Primary.TButton", command=self._on_fix_firewall)
        self.btn_fix_fw.pack(side="left", padx=(0, 8))
        self.btn_flush_cache = ttk.Button(fw_btns, command=self._on_flush_cache)
        self.btn_flush_cache.pack(side="left")

        # Direct Cable / APIPA Note Card
        a_card = ttk.Frame(self.tab_network, style="Card.TFrame", padding=12)
        a_card.pack(fill="both", expand=True)
        self.lbl_apipa_title = ttk.Label(a_card, style="CardTitle.TLabel")
        self.lbl_apipa_title.pack(anchor="w", pady=(0, 6))
        self.txt_apipa = tk.Text(
            a_card,
            height=6,
            wrap="word",
            relief="flat",
            bg="#F8FAFC",
            fg="#1E293B",
            font=("Segoe UI", 9),
            padx=8,
            pady=8,
        )
        self.txt_apipa.pack(fill="both", expand=True)
        self.txt_apipa.configure(state="disabled")

    def _apply_language(self) -> None:
        self.root.title(self._t("app_title"))
        self.lbl_title.config(text=self._t("app_title"))
        self.lbl_sub.config(text=self._t("subtitle"))
        self.lbl_lang.config(text=self._t("lang_label"))
        self.lbl_admin.config(text=self._t("admin_yes") if self.admin_mode else self._t("admin_no"))
        self.btn_elevate.config(text=self._t("btn_elevate"))
        self.btn_refresh.config(text=self._t("btn_refresh"))

        self.notebook.tab(0, text=self._t("tab_dashboard"))
        self.notebook.tab(1, text=self._t("tab_scanner"))
        self.notebook.tab(2, text=self._t("tab_printers"))
        self.notebook.tab(3, text=self._t("tab_network"))

        self.lbl_health_title.config(text=self._t("health_card"))
        self.lbl_spooler_k.config(text=self._t("spooler_lbl"))
        self.lbl_stuck_k.config(text=self._t("stuck_lbl"))
        self.lbl_lan_k.config(text=self._t("lan_lbl"))
        self.lbl_printers_k.config(text=self._t("printers_lbl"))
        self.lbl_advice_title.config(text=self._t("quick_guide_title"))
        self.btn_autofix.config(text=self._t("btn_autofix"))
        self.btn_clear_spooler.config(text=self._t("btn_clear_spooler"))
        self.btn_scan_quick.config(text=self._t("btn_scan_quick"))
        self.lbl_log_title.config(text=self._t("log_title"))

        self.lbl_scan_target.config(text=self._t("scan_target_lbl"))
        self.btn_start_scan.config(text=self._t("btn_start_scan"))
        self.chk_only_printers.config(text=self._t("only_printers_chk"))
        self.lbl_manual_ip.config(text=self._t("manual_ip_lbl"))
        self.btn_test_ip.config(text=self._t("btn_test_ip"))
        self.lbl_target_printer.config(text=self._t("target_printer_lbl"))
        self.lbl_port_num.config(text=self._t("port_num_lbl"))
        self.chk_disable_snmp.config(text=self._t("disable_snmp_chk"))
        self.btn_bind_existing.config(text=self._t("btn_bind_existing"))
        self.btn_add_lan_copy.config(text=self._t("btn_add_lan_copy"))
        self.btn_open_web.config(text=self._t("btn_open_web"))

        self.lbl_printers_list.config(text=self._t("printers_list_title"))
        self.lbl_jobs_list.config(text=self._t("jobs_list_title"))
        self.btn_online.config(text=self._t("btn_online"))
        self.btn_fix_snmp.config(text=self._t("btn_fix_snmp"))
        self.btn_default.config(text=self._t("btn_default"))
        self.btn_test_page.config(text=self._t("btn_test_page"))
        self.btn_restart_spooler.config(text=self._t("btn_restart_spooler"))
        self.btn_cancel_job.config(text=self._t("btn_cancel_job"))
        self.btn_cancel_all_jobs.config(text=self._t("btn_cancel_all_jobs"))

        self.lbl_net_profiles.config(text=self._t("net_profiles_title"))
        self.btn_set_private.config(text=self._t("btn_set_private"))
        self.lbl_fw_title.config(text=self._t("fw_title"))
        self.btn_fix_fw.config(text=self._t("btn_fix_fw"))
        self.btn_flush_cache.config(text=self._t("btn_flush_cache"))
        self.lbl_apipa_title.config(text=self._t("apipa_tip_title"))

        self._update_apipa_note()
        self._update_advice_box()

    def _on_lang_change(self, _event: object = None) -> None:
        self.lang = "gu" if "Gujarati" in self.lang_var.get() else "en"
        self._apply_language()

    def log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", f"[{ts}] {msg}\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _set_busy(self, busy: bool, status_text: str = "") -> None:
        self.busy = busy
        if status_text:
            self.status_var.set(status_text)
        if not busy:
            self.progress["value"] = 0

    def _run_async(self, status_text: str, work_fn: Callable[[], object], done_fn: Callable[[object], None]) -> None:
        if self.busy:
            messagebox.showinfo("Please Wait", "Another task is currently running.")
            return
        self._set_busy(True, status_text)

        def runner() -> None:
            try:
                result = work_fn()
                self.root.after(0, lambda: self._finish_async(result, done_fn, None))
            except Exception as exc:
                self.root.after(0, lambda e=exc: self._finish_async(None, done_fn, e))

        threading.Thread(target=runner, daemon=True).start()

    def _finish_async(self, result: object, done_fn: Callable[[object], None], error: Exception | None) -> None:
        self._set_busy(False, "Ready.")
        if error is not None:
            self.log(f"ERROR: {error}")
            messagebox.showerror("Error", str(error))
            return
        done_fn(result)

    def _on_elevate(self) -> None:
        if relaunch_as_admin():
            self.root.destroy()
        else:
            messagebox.showwarning("UAC Cancelled", "Administrator permission was not granted.")

    def refresh_all(self) -> None:
        def work() -> dict[str, object]:
            return {
                "spooler": get_spooler_health(),
                "printers": list_printers(),
                "jobs": list_print_jobs(),
                "interfaces": get_local_interfaces(),
                "profiles": get_network_profiles(),
                "firewall": get_printer_firewall_status(),
            }

        def done(res: object) -> None:
            assert isinstance(res, dict)
            self.spooler_health = res["spooler"]  # type: ignore[assignment]
            self.printers = res["printers"]  # type: ignore[assignment]
            self.jobs = res["jobs"]  # type: ignore[assignment]
            self.interfaces = res["interfaces"]  # type: ignore[assignment]
            profiles = res["profiles"]  # type: ignore[assignment]
            fw = res["firewall"]

            self.val_spooler.set(f"{self.spooler_health.service_status} ({self.spooler_health.start_type})")
            self.val_stuck.set(str(self.spooler_health.stuck_files_count))

            up_eth = [i for i in self.interfaces if i.status.lower() == "up"]
            if up_eth:
                self.val_lan.set(", ".join(f"{i.alias}: {i.ip_address}" for i in up_eth[:2]))
            else:
                self.val_lan.set("No active IPv4 adapter found")

            physical = [p for p in self.printers if not p.is_virtual]
            offline_cnt = sum(1 for p in physical if p.work_offline or p.status.lower() in ("offline", "error"))
            self.val_printers.set(f"{len(physical)} installed ({offline_cnt} offline/error)")

            # Populate scan target dropdown
            scan_opts = [f"{i.cidr}  ({i.alias} - {i.ip_address})" for i in self.interfaces]
            if scan_opts:
                self.cmb_scan_target["values"] = scan_opts
                if not self.scan_target_var.get():
                    self.scan_target_var.set(scan_opts[0])

            # Populate printer dropdown in scanner tab
            p_names = [p.name for p in physical] or [p.name for p in self.printers]
            self.cmb_target_printer["values"] = p_names
            if p_names and (self.target_printer_var.get() not in p_names):
                self.target_printer_var.set(p_names[0])

            # Populate printers tree
            self.tree_printers.delete(*self.tree_printers.get_children())
            for p in self.printers:
                snmp_str = "On (Risk)" if p.snmp_enabled is True else ("Off (OK)" if p.snmp_enabled is False else "-")
                self.tree_printers.insert(
                    "",
                    "end",
                    values=(
                        p.name,
                        p.port_name,
                        p.port_type,
                        p.port_host_address or "-",
                        p.status,
                        "YES" if p.work_offline else "No",
                        snmp_str,
                        p.job_count,
                        "YES" if p.is_default else "",
                    ),
                )

            # Populate jobs tree
            self.tree_jobs.delete(*self.tree_jobs.get_children())
            for j in self.jobs:
                self.tree_jobs.insert(
                    "",
                    "end",
                    values=(j.job_id, j.printer_name, j.document_name, j.user_name, j.job_status, j.submitted_time),
                )

            # Populate profiles tree
            self.tree_profiles.delete(*self.tree_profiles.get_children())
            for prof in profiles:
                self.tree_profiles.insert(
                    "",
                    "end",
                    values=(prof.interface_alias, prof.name, prof.network_category, prof.ipv4_connectivity),
                )

            self.fw_info_var.set(
                f"File & Printer Sharing rules enabled: {fw.enabled_rules}/{fw.total_rules} | "
                f"Active Firewall Profiles: {', '.join(fw.profiles_blocking) or 'None'}"
            )
            self._update_advice_box()
            self.log(f"Refreshed system state: {len(physical)} physical printer(s), {len(self.jobs)} queued job(s).")

        self._run_async("Refreshing printers & network state...", work, done)

    def _update_advice_box(self) -> None:
        physical = [p for p in self.printers if not p.is_virtual]
        usb_only = [p for p in physical if p.port_type == "USB"]
        wsd_printers = [p for p in physical if p.port_type == "WSD (Network)"]
        apipa_eth = [i for i in self.interfaces if i.is_apipa and i.status.lower() == "up"]

        lines: list[str] = []
        if self.lang == "gu":
            if usb_only and not any(p.port_type == "TCP/IP (LAN)" for p in physical):
                names = ", ".join(p.name for p in usb_only)
                lines.append(
                    f"• Tamaru printer ({names}) hal USB port par set chhe, LAN par nathi! "
                    "'2. LAN Printer Shodho' tab ma jai LAN scan karo ane tene TCP/IP (LAN) port par switch karo."
                )
            if wsd_printers:
                lines.append("• WSD port par printer varamvar 'Offline' thai jay chhe. Tene Standard TCP/IP port par badlo.")
            if apipa_eth:
                ips = ", ".join(f"{i.alias} ({i.ip_address})" for i in apipa_eth)
                lines.append(
                    f"• Direct LAN cable / APIPA IP maliyu chhe: {ips}. Jo printer direct PC sathe cable thi jodele hoy "
                    "(router vagar), to printer ma DHCP/Auto-IP ON hoy ke banne ma same range no static IP hoy te check karo."
                )
            if self.spooler_health.stuck_files_count > 0 or self.spooler_health.service_status.lower() != "running":
                lines.append("• Print Spooler ma atkel files chhe athva service bandh chhe — 'One-Click Auto-Fix' dabavo.")
            if not lines:
                lines.append("• System healthy dekhay chhe! Jo print na nikalti hoy to '2. LAN Printer Shodho' thi printer IP test karo.")
        else:
            if usb_only and not any(p.port_type == "TCP/IP (LAN)" for p in physical):
                names = ", ".join(p.name for p in usb_only)
                lines.append(
                    f"• Printer(s) [{names}] are still bound to USB instead of LAN. "
                    "Go to Tab 2 (LAN Printer Scanner), scan your network, and switch or add a Standard TCP/IP (LAN) port."
                )
            if wsd_printers:
                lines.append("• WSD ports frequently cause false 'Offline' errors. Switch them to Standard TCP/IP.")
            if apipa_eth:
                ips = ", ".join(f"{i.alias} ({i.ip_address})" for i in apipa_eth)
                lines.append(
                    f"• APIPA (169.254.x.x) detected on {ips}. If connected directly via LAN cable without a router, "
                    "ensure the printer also uses Auto-IP (169.254.x.x) or assign matching static IPs on both PC & printer."
                )
            if self.spooler_health.stuck_files_count > 0 or self.spooler_health.service_status.lower() != "running":
                lines.append("• Spooler issue or stuck spool files detected — click 'One-Click Auto-Fix'.")
            if not lines:
                lines.append("• Everything looks healthy! Use Tab 2 to verify your printer IP or send a Windows Test Page in Tab 3.")

        self.txt_advice.configure(state="normal")
        self.txt_advice.delete("1.0", "end")
        self.txt_advice.insert("1.0", "\n".join(lines))
        self.txt_advice.configure(state="disabled")

    def _update_apipa_note(self) -> None:
        if self.lang == "gu":
            msg = (
                "1) Jo tame LAN cable router/switch ma lagavyo chhe: PC ane Printer banne ne router mathi 192.168.x.x IP malse.\n"
                "2) Jo tame LAN cable DIRECT PC ane Printer vacche lagavyo chhe (router vagar): Windows PC ne 169.254.x.x (APIPA) IP male chhe. "
                "Printer ma Network Status sheet print karine teno IP check karo (e.g. 169.254.x.x ke 192.168.x.x).\n"
                "3) Jo printer no IP alag subnet ma hoy (e.g. printer 192.168.1.200 chhe pan PC 169.254.x.x par chhe), to PC na Ethernet IPv4 settings ma "
                "temporary 192.168.1.10 / 255.255.255.0 aapi printer nu web page kholi tene DHCP ke matching IP par set karo.\n"
                "4) Public network profile hoy to Windows printer ne block kari shake chhe — upar 'Set Private' dabavo."
            )
        else:
            msg = (
                "1) Router/Switch LAN: Both PC and Printer receive an IP in the same 192.168.x.x / 10.x.x.x subnet.\n"
                "2) Direct PC-to-Printer LAN Cable (no router): Windows assigns a 169.254.x.x (APIPA) address. "
                "Print a Network Status page on the printer to see its IP.\n"
                "3) Subnet mismatch: If the printer has a static IP like 192.168.1.200 while your PC is 169.254.x.x, "
                "set a matching IPv4 address (e.g., 192.168.1.10 / 255.255.255.0) on your Ethernet adapter or change the printer to Auto-IP/DHCP.\n"
                "4) Always keep your LAN profile set to 'Private' so Windows Firewall doesn't block printer discovery."
            )
        self.txt_apipa.configure(state="normal")
        self.txt_apipa.delete("1.0", "end")
        self.txt_apipa.insert("1.0", msg)
        self.txt_apipa.configure(state="disabled")

    def _on_auto_fix(self) -> None:
        sel_printer = self.target_printer_var.get() or None
        sel_ip = self._selected_scan_ip()

        def work() -> list[tuple[str, bool, str]]:
            return run_auto_repair_all(selected_printer=sel_printer, discovered_ip=sel_ip)

        def done(res: object) -> None:
            steps: list[tuple[str, bool, str]] = res  # type: ignore[assignment]
            summary = []
            for title, ok, msg in steps:
                prefix = "OK" if ok else "FAIL"
                self.log(f"[{prefix}] {title}: {msg}")
                summary.append(f"[{prefix}] {title}\n  {msg}")
            messagebox.showinfo("Auto-Fix Results", "\n\n".join(summary))
            self.refresh_all()

        self._run_async("Running One-Click Auto-Fix...", work, done)

    def _on_clear_spooler(self) -> None:
        def work() -> tuple[bool, str]:
            return clear_stuck_spooler_queue()

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Spooler Queue", msg)
            self.refresh_all()

        self._run_async("Clearing Print Spooler queue...", work, done)

    def _on_quick_scan_jump(self) -> None:
        self.notebook.select(1)
        self._on_scan_lan()

    def _on_scan_lan(self) -> None:
        raw_spec = self.scan_target_var.get().strip()
        cidr_part = raw_spec.split("(", 1)[0].strip()
        if not cidr_part:
            messagebox.showwarning("Missing Target", "Select a network interface or enter an IP range / CIDR.")
            return

        local_ip = None
        for iface in self.interfaces:
            if iface.cidr == cidr_part or iface.ip_address in raw_spec:
                local_ip = iface.ip_address
                break

        try:
            targets = parse_target_ips(cidr_part, local_ip=local_ip)
        except Exception as exc:
            messagebox.showerror("Invalid Range", f"Could not parse '{cidr_part}': {exc}")
            return

        # Always include ARP neighbors for APIPA / multi-subnet visibility
        for arp_ip in get_arp_neighbors():
            if arp_ip not in targets:
                targets.append(arp_ip)

        only_printers = self.only_printers_var.get()

        def progress(done_cnt: int, total_cnt: int) -> None:
            pct = int((done_cnt / max(1, total_cnt)) * 100)
            self.root.after(0, lambda p=pct, d=done_cnt, t=total_cnt: self._update_scan_progress(p, d, t))

        def work() -> list[DiscoveredDevice]:
            return scan_lan_for_printers(targets, max_workers=64, only_printers=only_printers, progress_cb=progress)

        def done(res: object) -> None:
            self.discovered = res  # type: ignore[assignment]
            self.tree_scan.delete(*self.tree_scan.get_children())
            for dev in self.discovered:
                self.tree_scan.insert(
                    "",
                    "end",
                    values=(
                        dev.ip,
                        dev.display_name,
                        dev.brand_hint or "-",
                        dev.ports_summary,
                        f"{dev.latency_ms} ms" if dev.latency_ms is not None else "-",
                        "YES" if dev.is_likely_printer else "Maybe",
                    ),
                )
            self.log(f"LAN scan of {cidr_part} finished: found {len(self.discovered)} device(s).")
            if not self.discovered:
                messagebox.showinfo(
                    "Scan Complete",
                    f"No printer ports (9100/631/515) found in {cidr_part}.\n"
                    "Check that the printer is powered ON, LAN cable link LED is blinking, and printer IP is in the same subnet.",
                )

        self.log(f"Scanning {len(targets)} IP(s) from {cidr_part}...")
        self._run_async(f"Scanning {len(targets)} hosts...", work, done)

    def _update_scan_progress(self, pct: int, done_cnt: int, total_cnt: int) -> None:
        self.progress["value"] = pct
        self.status_var.set(f"Scanning LAN... {done_cnt}/{total_cnt} ({pct}%)")

    def _on_test_single_ip(self) -> None:
        ip = self.manual_ip_var.get().strip()
        if not ip:
            messagebox.showwarning("Enter IP", "Please enter the printer's IP address (e.g., 192.168.1.50).")
            return

        def work() -> tuple[bool, float | None, DiscoveredDevice | None]:
            ping_ok, rtt = ping_host(ip)
            dev = probe_device(ip, tcp_timeout=0.8, deep_info=True)
            return ping_ok, rtt, dev

        def done(res: object) -> None:
            ping_ok, rtt, dev = res  # type: ignore[misc]
            if dev is not None:
                # Replace or insert at top
                self.discovered = [d for d in self.discovered if d.ip != dev.ip]
                self.discovered.insert(0, dev)
                self.tree_scan.delete(*self.tree_scan.get_children())
                for d in self.discovered:
                    self.tree_scan.insert(
                        "",
                        "end",
                        values=(
                            d.ip,
                            d.display_name,
                            d.brand_hint or "-",
                            d.ports_summary,
                            f"{d.latency_ms} ms" if d.latency_ms is not None else "-",
                            "YES" if d.is_likely_printer else "Maybe",
                        ),
                    )
                msg = (
                    f"IP {ip} is REACHABLE!\n"
                    f"Ping: {'OK' if ping_ok else 'Blocked/No reply'} ({rtt or '-'} ms)\n"
                    f"Open Ports: {dev.ports_summary}\n"
                    f"Model/Title: {dev.display_name}"
                )
                self.log(f"Direct IP test {ip}: open ports [{dev.ports_summary}], model='{dev.display_name}'")
                messagebox.showinfo("IP Test Passed", msg)
            else:
                msg = (
                    f"IP {ip} did NOT respond on printer ports (9100/631/515/80/443).\n"
                    f"Ping reply: {'Yes (' + str(rtt) + ' ms)' if ping_ok else 'No reply (Request timed out)'}"
                )
                self.log(f"Direct IP test {ip}: failed (ping={ping_ok}).")
                messagebox.showwarning("IP Unreachable", msg)

        self._run_async(f"Testing {ip}...", work, done)

    def _selected_scan_ip(self) -> str | None:
        sel = self.tree_scan.selection()
        if sel:
            vals = self.tree_scan.item(sel[0], "values")
            if vals:
                return str(vals[0])
        manual = self.manual_ip_var.get().strip()
        return manual or None

    def _on_open_printer_web(self) -> None:
        ip = self._selected_scan_ip()
        if not ip:
            p = self._selected_printer_obj()
            if p and p.port_host_address:
                ip = p.port_host_address
        if not ip:
            messagebox.showwarning("No IP Selected", "Select a discovered printer row or enter a Printer IP.")
            return
        url = f"http://{ip}/"
        self.log(f"Opening printer web config: {url}")
        webbrowser.open(url)

    def _on_bind_existing_printer(self) -> None:
        ip = self._selected_scan_ip()
        printer_name = self.target_printer_var.get().strip()
        if not ip:
            messagebox.showwarning("Select Printer IP", "Select a discovered printer from the table or enter its IP.")
            return
        if not printer_name:
            messagebox.showwarning("Select Windows Printer", "Choose a target Windows printer from the dropdown.")
            return

        port_num = int(self.port_num_var.get() or 9100)
        disable_snmp = self.disable_snmp_var.get()

        def work() -> tuple[bool, str]:
            return bind_printer_to_lan_ip(printer_name, ip, port_number=port_num, disable_snmp=disable_snmp)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Bind LAN Port", msg)
            self.refresh_all()

        self._run_async(f"Binding '{printer_name}' to {ip}:{port_num}...", work, done)

    def _on_add_lan_copy(self) -> None:
        ip = self._selected_scan_ip()
        printer_name = self.target_printer_var.get().strip()
        if not ip or not printer_name:
            messagebox.showwarning("Selection Required", "Select both a discovered IP and a source Windows printer driver.")
            return

        port_num = int(self.port_num_var.get() or 9100)
        disable_snmp = self.disable_snmp_var.get()

        def work() -> tuple[bool, str]:
            return add_lan_printer_copy(printer_name, ip, port_number=port_num, disable_snmp=disable_snmp)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Add LAN Printer", msg)
            self.refresh_all()

        self._run_async(f"Adding LAN printer for {ip}...", work, done)

    def _selected_printer_obj(self) -> PrinterInfo | None:
        sel = self.tree_printers.selection()
        if not sel:
            return None
        name = str(self.tree_printers.item(sel[0], "values")[0])
        return next((p for p in self.printers if p.name == name), None)

    def _on_fix_offline(self) -> None:
        p = self._selected_printer_obj()
        if not p:
            messagebox.showwarning("Select Printer", "Please select a printer from the list first.")
            return

        def work() -> tuple[bool, str]:
            return clear_printer_offline_and_pause(p.name)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Fix Offline / Pause", msg)
            self.refresh_all()

        self._run_async(f"Bringing '{p.name}' online...", work, done)

    def _on_disable_snmp(self) -> None:
        p = self._selected_printer_obj()
        if not p:
            messagebox.showwarning("Select Printer", "Please select a TCP/IP printer from the list first.")
            return
        if p.port_type != "TCP/IP (LAN)":
            messagebox.showinfo("Not a TCP/IP Port", f"'{p.name}' uses port '{p.port_name}' ({p.port_type}), not a TCP/IP port.")
            return

        def work() -> tuple[bool, str]:
            return disable_snmp_on_port(p.port_name)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Disable SNMP Status", msg)
            self.refresh_all()

        self._run_async(f"Disabling SNMP polling on {p.port_name}...", work, done)

    def _on_set_default(self) -> None:
        p = self._selected_printer_obj()
        if not p:
            messagebox.showwarning("Select Printer", "Please select a printer first.")
            return

        def work() -> tuple[bool, str]:
            return set_default_printer(p.name)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Default Printer", msg)
            self.refresh_all()

        self._run_async(f"Setting '{p.name}' as default...", work, done)

    def _on_send_test_page(self) -> None:
        p = self._selected_printer_obj()
        if not p:
            messagebox.showwarning("Select Printer", "Please select a printer first.")
            return

        def work() -> tuple[bool, str]:
            return send_test_page(p.name)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Test Page", msg)

        self._run_async(f"Sending test page to '{p.name}'...", work, done)

    def _on_restart_spooler(self) -> None:
        def work() -> tuple[bool, str]:
            return restart_spooler()

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Print Spooler", msg)
            self.refresh_all()

        self._run_async("Restarting Print Spooler...", work, done)

    def _on_cancel_job(self) -> None:
        sel = self.tree_jobs.selection()
        if not sel:
            messagebox.showwarning("Select Job", "Please select a print job first.")
            return
        vals = self.tree_jobs.item(sel[0], "values")
        job_id = int(vals[0])
        printer_name = str(vals[1])

        def work() -> tuple[bool, str]:
            return cancel_print_job(printer_name, job_id)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Cancel Job", msg)
            self.refresh_all()

        self._run_async(f"Cancelling job #{job_id}...", work, done)

    def _on_cancel_all_jobs(self) -> None:
        p = self._selected_printer_obj()
        if not p:
            messagebox.showwarning("Select Printer", "Select a printer in the top table to cancel all its jobs.")
            return

        def work() -> tuple[bool, str]:
            return cancel_all_jobs_for_printer(p.name)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Cancel All Jobs", msg)
            self.refresh_all()

        self._run_async(f"Cancelling all jobs on '{p.name}'...", work, done)

    def _on_set_private(self) -> None:
        sel = self.tree_profiles.selection()
        if not sel:
            messagebox.showwarning("Select Network", "Please select a network profile row first.")
            return
        alias = str(self.tree_profiles.item(sel[0], "values")[0])

        def work() -> tuple[bool, str]:
            return set_profile_private(alias)

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Network Profile", msg)
            self.refresh_all()

        self._run_async(f"Setting '{alias}' profile to Private...", work, done)

    def _on_fix_firewall(self) -> None:
        def work() -> tuple[bool, str]:
            return enable_printer_firewall_rules()

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Firewall Rules", msg)
            self.refresh_all()

        self._run_async("Updating Windows Firewall printer rules...", work, done)

    def _on_flush_cache(self) -> None:
        def work() -> tuple[bool, str]:
            return flush_network_caches()

        def done(res: object) -> None:
            ok, msg = res  # type: ignore[misc]
            self.log(msg)
            (messagebox.showinfo if ok else messagebox.showerror)("Network Cache", msg)

        self._run_async("Flushing DNS & ARP caches...", work, done)


def launch_gui(default_lang: str = "gu") -> None:
    """Start the Tkinter desktop GUI."""
    _enable_dpi_awareness()
    root = tk.Tk()
    LanPrinterFixerApp(root, default_lang=default_lang)
    root.mainloop()
