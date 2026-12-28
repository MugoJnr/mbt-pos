"""
MBT POS - 80mm Thermal Invoice Printer Engine
Handles USB thermal printing with auto-cutter support.
Works offline; queues jobs when printer unavailable.
"""
import os
import sys
import time
import json
import queue
import threading
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

# ESC/POS Command constants
ESC = b'\x1b'
GS  = b'\x1d'

# Initialize
INIT         = ESC + b'@'
# Alignment
ALIGN_LEFT   = ESC + b'a\x00'
ALIGN_CENTER = ESC + b'a\x01'
ALIGN_RIGHT  = ESC + b'a\x02'
# Text style
BOLD_ON      = ESC + b'E\x01'
BOLD_OFF     = ESC + b'E\x00'
DOUBLE_ON    = ESC + b'!\x11'   # double height + width
DOUBLE_OFF   = ESC + b'!\x00'
UNDERLINE_ON = ESC + b'-\x01'
UNDERLINE_OFF= ESC + b'-\x00'
# Feed & cut
LF           = b'\n'
FEED_LINES   = lambda n: ESC + b'd' + bytes([n])
FULL_CUT     = GS + b'V\x00'      # full cut (some printers)
PARTIAL_CUT  = GS + b'V\x01'      # partial cut
# Paper width (80mm ≈ 48 chars at 80col, typically 32 at 12pt)
PAPER_CHARS  = 48

# Encoding for Thai/EN — most 80mm printers use cp437 or cp850
ENCODING = 'cp437'


def center_text(text, width=PAPER_CHARS):
    return text.center(width)[:width]


def left_right(left, right, width=PAPER_CHARS):
    space = width - len(left) - len(right)
    if space < 1:
        space = 1
    return left + ' ' * space + right


def divider(char='-', width=PAPER_CHARS):
    return char * width


def format_currency(amount, symbol='KES'):
    return f"{symbol} {amount:,.2f}"


class ReceiptBuilder:
    """Builds ESC/POS byte stream for 80mm thermal printer."""

    def __init__(self, shop_name='Shop name not set', currency='KES',
                 shop_address='', shop_phone=''):
        self.shop_name = shop_name
        self.currency = currency
        self.shop_address = (shop_address or '').strip()
        self.shop_phone = (shop_phone or '').strip()
        self._buf = bytearray()

    def _write(self, data):
        if isinstance(data, str):
            self._buf.extend(data.encode(ENCODING, errors='replace'))
        else:
            self._buf.extend(data)

    def _line(self, text=''):
        self._write(text + '\n')

    def init(self):
        self._write(INIT)
        return self

    def align(self, a='left'):
        self._write({'left': ALIGN_LEFT, 'center': ALIGN_CENTER, 'right': ALIGN_RIGHT}.get(a, ALIGN_LEFT))
        return self

    def bold(self, on=True):
        self._write(BOLD_ON if on else BOLD_OFF)
        return self

    def double(self, on=True):
        self._write(DOUBLE_ON if on else DOUBLE_OFF)
        return self

    def text(self, text):
        self._line(text)
        return self

    def divider(self, char='─'):
        self._line(divider(char))
        return self

    def feed(self, n=2):
        self._write(FEED_LINES(n))
        return self

    def cut(self, partial=True):
        self._write(PARTIAL_CUT if partial else FULL_CUT)
        return self

    def header(self, invoice_number, date_str, cashier):
        self.init()
        self.align('center')
        self.double(True)
        self.bold(True)
        self._line(self.shop_name[:PAPER_CHARS])
        self.double(False)
        self.bold(False)
        if self.shop_address:
            self._line(self.shop_address[:PAPER_CHARS])
        if self.shop_phone:
            self._line(self.shop_phone[:PAPER_CHARS])
        self._line('INVOICE')
        self.divider('=')
        self.align('left')
        self._line(f"Invoice #: {invoice_number}")
        self._line(f"Date:      {date_str}")
        self._line(f"Cashier:   {cashier}")
        self.divider()
        return self

    def items(self, items):
        # Column widths for 80mm paper: item(20), qty(6), price(9), total(9)
        # Kept plain and high-contrast for white paper output.
        header = f"{'ITEM':<20} {'QTY':>6} {'PRICE':>9} {'TOTAL':>9}"
        self._line(header)
        self.divider()
        for item in items:
            raw_name = str(item.get('product_name', '') or '')
            qty_val  = float(item.get('quantity', 1) or 1)
            qty = f"{qty_val:g}" if qty_val % 1 else f"{int(qty_val)}"
            price = f"{float(item.get('unit_price', 0) or 0):,.2f}"
            total = f"{float(item.get('total', 0) or 0):,.2f}"

            # Wrap long names to avoid truncating critical words on white paper slips.
            chunks = [raw_name[i:i+20] for i in range(0, len(raw_name), 20)] or ['']
            first = chunks[0]
            row = f"{first:<20} {qty:>6} {price:>9} {total:>9}"
            self._line(row[:PAPER_CHARS])
            for cont in chunks[1:3]:
                self._line(f"{cont:<20}")
            disc = float(item.get('discount') or 0)
            if disc > 0:
                self._line(f"  Disc: -{disc:,.2f}")
        self.divider()
        return self

    def totals(self, subtotal, discount, tax, total, payment_method, amount_paid, change,
               credit_applied=0, variance=None, wallet_balance=None,
               original_total=None, cash_rounding_adj=0,
               electronic_paid=0, electronic_method='', cash_paid=0):
        sym = self.currency
        from printing.sale_documents import receipt_total_rows
        for label, amount in receipt_total_rows(subtotal, discount, tax, total):
            if label in ("Tax", "Total"):
                continue
            shown = format_currency(abs(amount) if label == "Discount" else amount, sym)
            if label == "Discount":
                shown = f"-{shown}"
            self._line(left_right(f"{label}:", shown))
        if tax > 0:
            self._line(left_right(f"Tax:", format_currency(tax, sym)))
        adj = float(cash_rounding_adj or 0)
        orig = original_total
        if (orig is None or float(orig or 0) <= 0) and abs(adj) > 0.009:
            orig = float(total) - adj
        pm = str(payment_method or '').lower()
        is_electronic = any(x in pm for x in ('mpesa', 'm-pesa', 'card', 'bank', 'cheque', 'eft'))
        is_mixed = 'mixed' in pm or float(electronic_paid or 0) > 0.009
        # Show cash rounding only when applied and not pure electronic receipt
        if abs(adj) > 0.009 and (not is_electronic or is_mixed):
            if orig is not None:
                self._line(left_right("Original Total:", format_currency(orig, sym)))
            sign = '+' if adj >= 0 else ''
            self._line(left_right("Cash Rounding:", f"{sign}{format_currency(abs(adj), sym)}"))
        self.bold(True)
        self._line(left_right(f"TOTAL:", format_currency(total, sym)))
        self.bold(False)
        if credit_applied and float(credit_applied) > 0:
            self._line(left_right("Store Credit:", f"-{format_currency(credit_applied, sym)}"))
        elec = float(electronic_paid or 0)
        if elec > 0.009:
            em = (electronic_method or 'Electronic').strip() or 'Electronic'
            cash_amt = float(cash_paid or 0)
            if cash_amt < 0.009:
                cash_amt = max(0.0, round(float(amount_paid or 0) - elec, 2))
            self._line(left_right(f"{em}:", format_currency(elec, sym)))
            self._line(left_right("Cash:", format_currency(cash_amt, sym)))
        else:
            self._line(left_right(f"Payment ({payment_method}):", format_currency(amount_paid, sym)))
        if change > 0:
            self._line(left_right(f"Change Returned:", format_currency(change, sym)))
        var = variance or {}
        handling = (var.get('handling') or '').strip().lower()
        # Additional customer payment is internal-only — never print on customer receipt
        if handling == 'additional_payment':
            return self
        if var and float(var.get('excess_amount') or 0) > 0:
            self.divider()
            if float(var.get('tip_amount') or 0) > 0:
                self._line(left_right("Tip:", format_currency(var.get('tip_amount'), sym)))
            if float(var.get('transport_amount') or 0) > 0:
                self._line(left_right("Transport:", format_currency(var.get('transport_amount'), sym)))
            if float(var.get('deposit_amount') or 0) > 0:
                self._line(left_right("Deposit:", format_currency(var.get('deposit_amount'), sym)))
            if float(var.get('advance_amount') or 0) > 0:
                self._line(left_right("Advance:", format_currency(var.get('advance_amount'), sym)))
            if float(var.get('misc_amount') or 0) > 0:
                cat = var.get('misc_category') or 'Misc'
                self._line(left_right(f"Misc ({cat}):", format_currency(var.get('misc_amount'), sym)))
            if wallet_balance is not None and float(var.get('deposit_amount') or 0) + float(var.get('advance_amount') or 0) > 0:
                self._line(left_right("Credit Bal:", format_currency(wallet_balance, sym)))
        return self

    def footer(self, custom_footer='Thank you for shopping with us!'):
        self.divider()
        self.align('center')
        self._line(custom_footer)
        self._line('')
        self._line('Powered by MugoByte Technologies')
        self.divider('=')
        self.feed(3)
        self.cut(partial=True)
        return self

    def build(self):
        return bytes(self._buf)


def build_receipt(sale_data, shop_name='Shop name not set', currency='KES',
                  footer='Thank you for shopping with us!',
                  shop_address='', shop_phone=''):
    """
    sale_data: dict with keys:
        receipt_number, created_at, cashier_name,
        subtotal, discount, tax, total,
        payment_method, amount_paid, change_amount,
        items: list of {product_name, quantity, unit_price, total}
    Returns: bytes (ESC/POS stream)
    """
    date_str = sale_data.get('created_at', datetime.now().isoformat())[:19]
    try:
        from desktop.utils.shop_time import receipt_date_label
        date_str, _not_today = receipt_date_label(sale_data)
    except Exception:
        pass
    cashier  = sale_data.get('cashier_name', 'Staff')
    invoice  = sale_data.get('receipt_number', 'N/A')

    b = ReceiptBuilder(
        shop_name=shop_name, currency=currency,
        shop_address=shop_address, shop_phone=shop_phone,
    )
    b.header(invoice, date_str, cashier)
    b.items(sale_data.get('items', []))
    b.totals(
        sale_data.get('subtotal', sale_data.get('total', 0)),
        sale_data.get('discount', 0),
        sale_data.get('tax', 0),
        sale_data.get('total', 0),
        sale_data.get('payment_method', 'cash'),
        sale_data.get('amount_paid', sale_data.get('total', 0)),
        sale_data.get('change_amount', 0),
        credit_applied=sale_data.get('credit_applied', 0),
        variance=sale_data.get('variance'),
        wallet_balance=sale_data.get('wallet_balance'),
        original_total=sale_data.get('original_total'),
        cash_rounding_adj=sale_data.get('cash_rounding_adj', 0),
        electronic_paid=sale_data.get('electronic_paid', 0),
        electronic_method=sale_data.get('electronic_method', ''),
        cash_paid=sale_data.get('cash_paid', 0),
    )
    payment_lines = mpesa_receipt_lines(sale_data)
    for line in payment_lines:
        b.align('center')
        b._line(line)
    if payment_lines:
        b.align('left')
    b.footer(footer)
    return b.build()


def _mentions_mpesa(value) -> bool:
    compact = str(value or "").lower().replace("-", "").replace(" ", "")
    return "mpesa" in compact


def mpesa_receipt_lines(sale_data) -> list:
    """Customer-facing M-Pesa lines. A simulation never uses the verified wording."""
    method = str(sale_data.get('payment_method') or '')
    electronic = str(sale_data.get('electronic_method') or '')
    relevant = _mentions_mpesa(method) or _mentions_mpesa(electronic)
    if not relevant:
        return []
    lines = []
    ref = str(sale_data.get('mpesa_ref') or '').strip()
    if ref:
        lines.append(left_right('M-Pesa Ref:', ref))
    verification = str(sale_data.get('mpesa_verification') or '')
    if verification == 'verified_mock':
        lines.append('Simulated. Safaricom was not contacted.')
    elif verification == 'verified_daraja':
        lines.append('Verified with Safaricom.')
    elif verification == 'manual':
        lines.append('Manually recorded. Not verified.')
    return lines


class PrintQueue(threading.Thread):
    """Background print jobs. A failed printer never creates a sale."""

    def __init__(self, printer_getter, retry_waits=(0.2, 0.5, 1.0)):
        super().__init__(daemon=True, name="PrintQueue")
        self._q = queue.Queue()
        self.printer_getter = printer_getter
        self.retry_waits = tuple(retry_waits)
        self.status = "idle"
        self.jobs = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def enqueue(self, data: bytes, label='receipt', job_id=None, reprint=False):
        jid = str(job_id or label or 'receipt')
        with self._lock:
            current = self.jobs.get(jid)
            if current and current['status'] in ('queued', 'printing'):
                return dict(current)
            if current and current['status'] == 'printed' and not reprint:
                return dict(current)
            job = {
                'id': jid,
                'data': data,
                'label': label,
                'queued_at': datetime.now().isoformat(timespec='seconds'),
                'attempts': 0,
                'status': 'queued',
                'error': '',
            }
            self.jobs[jid] = job
        self._q.put(jid)
        logger.info("Print job queued: %s", label)
        return dict(job)

    def job(self, job_id):
        with self._lock:
            current = self.jobs.get(str(job_id))
            return dict(current) if current else None

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            try:
                jid = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            with self._lock:
                job = self.jobs.get(jid)
            if not job:
                self._q.task_done()
                continue
            last_error = 'Printer unavailable'
            for attempt, wait in enumerate(self.retry_waits, start=1):
                with self._lock:
                    job['attempts'] = attempt
                    job['status'] = 'printing'
                self.status = 'printing'
                printer = None
                try:
                    printer = self.printer_getter()
                except Exception as exc:
                    last_error = str(exc)[:180]
                    printer = None
                if printer is None:
                    self.status = 'error'
                    last_error = last_error or 'Printer unavailable'
                else:
                    try:
                        printer.write(job['data'])
                        flush = getattr(printer, 'flush', None)
                        if flush:
                            flush()
                        close = getattr(printer, 'close', None)
                        if close:
                            close()
                        with self._lock:
                            job['status'] = 'printed'
                            job['error'] = ''
                        self.status = 'idle'
                        break
                    except Exception as exc:
                        last_error = str(exc)[:180]
                        self.status = 'error'
                if attempt < len(self.retry_waits) and wait:
                    time.sleep(wait)
            else:
                with self._lock:
                    job['status'] = 'failed'
                    job['error'] = last_error
                self.status = 'error'
                logger.error("Print job failed: %s", job['label'])
            self._q.task_done()


def list_installed_printers():
    """Windows printers the spooler can see. Empty when the spooler or pywin32 is absent."""
    if sys.platform != 'win32':
        return []
    try:
        import win32print
    except Exception:
        return []
    found = []
    try:
        for flags, description, name, comment in win32print.EnumPrinters(
            win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        ):
            found.append({'name': name, 'description': description or '', 'comment': comment or ''})
    except Exception:
        logger.warning("Installed printer list is unavailable")
        return []
    return found


def get_usb_printer(vendor_id=None, product_id=None, port=None):
    """
    Returns a file-like printer object.
    Tries: USB raw device (Linux /dev/usb/lp*), then serial port.
    """
    # Linux: /dev/usb/lp0, /dev/usb/lp1, ...
    if sys.platform.startswith('linux'):
        for lp in ['/dev/usb/lp0', '/dev/usb/lp1', '/dev/usb/lp2']:
            if os.path.exists(lp):
                try:
                    return open(lp, 'wb')
                except Exception:
                    pass

    # Windows: try to open LPT or COM port
    if sys.platform == 'win32':
        if port:
            try:
                import serial
                return serial.Serial(port, 9600, timeout=1)
            except Exception:
                pass
        # Direct LPT write
        try:
            return open('LPT1', 'wb')
        except Exception:
            pass

    # Try usb.core
    try:
        import usb.core
        kwargs = {}
        if vendor_id:
            kwargs['idVendor'] = int(vendor_id, 16) if isinstance(vendor_id, str) else vendor_id
        if product_id:
            kwargs['idProduct'] = int(product_id, 16) if isinstance(product_id, str) else product_id
        dev = usb.core.find(**kwargs) if kwargs else usb.core.find(find_all=True)
        if dev:
            if isinstance(dev, list):
                dev = next(iter(dev), None)
            if dev:
                dev.reset()
                dev.set_configuration()
                cfg = dev.get_active_configuration()
                intf = cfg[(0, 0)]
                ep = next(
                    (e for e in intf if usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT),
                    None
                )
                if ep:
                    class UsbPrinterWrapper:
                        def write(self, data):
                            ep.write(data)
                        def flush(self):
                            pass
                    return UsbPrinterWrapper()
    except Exception:
        pass

    return None


class PrinterManager:
    """
    High-level printer manager.
    Maintains PrintQueue and provides print_receipt().
    """

    def __init__(self, config_getter):
        self.config_getter = config_getter
        self._queue = PrintQueue(self._get_printer)
        self._queue.start()
        self._printer = None
        self._printer_lock = threading.Lock()

    def _get_printer(self):
        from printing.transport import open_printer
        return open_printer(self.config_getter() or {})

    def print_receipt(self, sale_data):
        cfg = self.config_getter()
        shop = str(cfg.get('shop_name') or '').strip() or 'Shop name not set'
        cur   = cfg.get('currency_symbol', 'KES')
        foot  = cfg.get('receipt_footer', 'Thank you for shopping with us!')
        data  = build_receipt(
            sale_data, shop_name=shop, currency=cur, footer=foot,
            shop_address=cfg.get('shop_address', ''),
            shop_phone=cfg.get('shop_phone', ''),
        )
        label = sale_data.get('receipt_number', 'receipt')
        self._queue.enqueue(data, label=label, job_id=label, reprint=bool(sale_data.get('reprint')))

    def print_raw(self, data: bytes, label='raw'):
        self._queue.enqueue(data, label)

    def test_print(self):
        cfg = self.config_getter()
        shop = str(cfg.get('shop_name') or '').strip() or 'Shop name not set'
        addr = (cfg.get('shop_address') or '').strip()
        phone = (cfg.get('shop_phone') or '').strip()
        b = ReceiptBuilder(shop_name=shop, shop_address=addr, shop_phone=phone)
        b.init()
        b.align('center')
        b.bold(True)
        b.text('TEST PRINT')
        b.bold(False)
        b.text(shop)
        if addr:
            b.text(addr)
        if phone:
            b.text(phone)
        b.text('MugoByte Technologies')
        b.text('mugobyte.com')
        b.divider()
        b.text(datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        b.feed(3)
        b.cut()
        self._queue.enqueue(b.build(), 'test')

    @property
    def queue_size(self):
        return self._queue._q.qsize()

    @property
    def status(self):
        return self._queue.status

    def is_printer_available(self):
        p = self._get_printer()
        if p:
            try:
                p.close()
            except Exception:
                pass
            return True
        return False


class _MemoryPrinter:
    """Test double. It accepts bytes and does not touch a device."""

    def write(self, data):
        logger.info("Simulated printer accepted %s bytes", len(data or b""))

    def flush(self):
        return None

    def close(self):
        return None


def text_to_escpos(text: str, reference: str = "", paper: str = "80") -> bytes:
    """Plain document text as one ESC/POS job. The text is already formatted.

    Characters the printer's code page cannot store are replaced. The rest of
    the receipt is still sent. A short CODE39 barcode is added when the
    reference is plain ASCII and the bars fit the paper. The bar width is set
    for the paper, because the printer default (usually 3 dots) makes a
    receipt number wider than 80mm paper and many printers then drop it.
    """
    import re
    out = bytearray()
    out.extend(INIT)
    out.extend(ALIGN_LEFT)
    for line in str(text or "").splitlines():
        out.extend(line.encode(ENCODING, errors="replace"))
        out.extend(LF)
    code = str(reference or "").upper()
    if re.fullmatch(r"[A-Z0-9 $%+\-./]{1,20}", code):
        dots = 384 if str(paper or "80").strip().startswith("58") else 576
        # Each CODE39 character is 16 narrow units with a 2:1 wide bar,
        # plus the start and stop characters.
        module = min(3, dots // ((len(code) + 2) * 16))
        if module >= 1:
            out.extend(ALIGN_CENTER)
            out.extend(GS + b"w" + bytes([module]))
            out.extend(GS + b"h" + bytes([60]))
            out.extend(GS + b"H" + bytes([2]))
            out.extend(GS + b"k" + bytes([4]) + code.encode("ascii") + b"\x00")
            out.extend(LF)
            out.extend(ALIGN_LEFT)
    out.extend(FEED_LINES(4))
    out.extend(PARTIAL_CUT)
    return bytes(out)


def probe_printer(cfg=None) -> dict:
    """Fast availability check. A missing device is a normal result, not a sale error."""
    cfg = cfg or {}
    simulated = os.environ.get("MBT_PRINTER_SIMULATE", "").strip().lower()
    if simulated in ("fail", "error", "unavailable"):
        return {"available": False, "reason": "simulated failure"}
    if simulated in ("off", "poweroff", "unreachable"):
        return {"available": False, "reason": "printer powered off or unreachable"}
    if simulated in ("none", "noprinter", "missing"):
        return {"available": False, "reason": "no printer"}
    if simulated in ("ok", "ready"):
        return {"available": True, "reason": "simulated printer"}

    connection = str(cfg.get("printer_connection") or "").strip().upper()
    port = str(cfg.get("printer_port") or "").strip()
    host = str(cfg.get("printer_host") or "").strip()
    name = str(cfg.get("printer_name") or "").strip()
    if not connection:
        if host:
            connection = "LAN"
        elif name:
            connection = "WINDOWS"
        else:
            connection = "USB"
    if connection == "LAN":
        return _probe_lan(host or port)
    if connection == "WINDOWS":
        return _probe_windows(name)
    if port.upper() in ("", "USB", "NONE") and not name:
        return {"available": False, "reason": "no printer"}
    if name:
        return _probe_windows(name)
    # Do not open LPT1 or scan the USB bus during a sale. That search can
    # stall the till for seconds when no printer is actually configured.
    if port.upper().startswith("COM"):
        try:
            import serial
            handle = serial.Serial(port, 9600, timeout=0.2, write_timeout=0.2)
            handle.close()
            return {"available": True, "reason": "serial"}
        except Exception:
            return {"available": False, "reason": "usb printer not found"}
    return {"available": False, "reason": "usb printer not found"}


def _probe_lan(host: str) -> dict:
    target = (host or "").strip()
    if not target or target.upper() in ("USB", "LAN", "WINDOWS", "NONE"):
        return {"available": False, "reason": "no printer"}
    if ":" in target:
        host_name, _, port_text = target.rpartition(":")
        try:
            port_number = int(port_text)
        except ValueError:
            host_name, port_number = target, 9100
    else:
        host_name, port_number = target, 9100
    import socket
    try:
        sock = socket.create_connection((host_name, port_number), timeout=0.4)
        sock.close()
        return {"available": True, "reason": "lan"}
    except Exception:
        logger.info("LAN printer %s:%s was not reachable", host_name, port_number)
        return {"available": False, "reason": "printer powered off or unreachable"}


def _probe_windows(name: str) -> dict:
    if not (name or "").strip():
        return {"available": False, "reason": "no printer"}
    try:
        import win32print
    except Exception:
        return {"available": False, "reason": "windows printer support is not installed"}
    try:
        handle = win32print.OpenPrinter(name)
        win32print.ClosePrinter(handle)
        return {"available": True, "reason": "windows"}
    except Exception:
        logger.info("Windows printer was not opened")
        return {"available": False, "reason": "printer powered off or unreachable"}


def print_document_bytes(cfg, payload: bytes, label: str = "document", text: str = "", unavailable: str = "") -> dict:
    """Send one already-built job. The caller must not resubmit the sale.

    The spooler accepting the job is not the same as paper leaving the printer.
    """
    from printing.sale_documents import PRINTER_UNAVAILABLE
    from printing.transport import open_printer, print_driver_text, printer_language

    sink = os.environ.get("MBT_PRINTER_SINK", "").strip()
    probe = {"available": True, "reason": "file"} if sink else probe_printer(cfg)
    if not probe.get("available"):
        logger.warning("Printer unavailable for %s (%s). The sale was not sent again.", label, probe.get("reason"))
        return {
            "printed": False,
            "queued": False,
            "status": "failed",
            "sale_saved": True,
            "message": unavailable or PRINTER_UNAVAILABLE,
            "reason": probe.get("reason") or "unavailable",
        }
    try:
        connection = str((cfg or {}).get("printer_connection") or "").strip().upper()
        name = str((cfg or {}).get("printer_name") or "").strip()
        if printer_language(cfg) == "driver" and connection == "WINDOWS" and not sink:
            print_driver_text(name, text or "")
        else:
            simulated = os.environ.get("MBT_PRINTER_SIMULATE", "").strip().lower()
            printer = _MemoryPrinter() if simulated in ("ok", "ready") else open_printer(cfg)
            if printer is None:
                return {
                    "printed": False,
                    "queued": False,
                    "status": "failed",
                    "sale_saved": True,
                    "message": unavailable or PRINTER_UNAVAILABLE,
                    "reason": "printer did not open",
                }
            printer.write(payload)
            printer.flush()
            try:
                printer.close()
            except Exception:
                pass
    except Exception as exc:
        logger.warning("Print failed for %s: %s", label, exc.__class__.__name__)
        return {
            "printed": False,
            "queued": False,
            "status": "failed",
            "sale_saved": True,
            "message": "The printer did not accept the receipt. Check that it is on, then try again.",
            "reason": exc.__class__.__name__,
        }
    logger.info("Print job handed to the printer for %s", label)
    return {
        "printed": True,
        "queued": True,
        "status": "submitted",
        "sale_saved": True,
        "message": "Receipt sent to the configured printer. The printer did not confirm that paper came out.",
        "reason": probe.get("reason") or "",
    }


def _open_configured_printer(cfg):
    from printing.transport import open_printer
    return open_printer(cfg)


def generate_receipt_text(sale_data, shop_name='Shop name not set', currency='KES'):
    """Plain-text fallback invoice (for preview / non-printer output)."""
    lines = []
    W = PAPER_CHARS
    lines.append('=' * W)
    lines.append(center_text(shop_name))
    lines.append(center_text('MugoByte Technologies'))
    lines.append(center_text('mugobyte.com'))
    lines.append('=' * W)
    lines.append(f"Invoice #: {sale_data.get('receipt_number','N/A')}")
    try:
        from desktop.utils.shop_time import receipt_date_label
        date_line, _ = receipt_date_label(sale_data)
    except Exception:
        date_line = sale_data.get('created_at', '')[:19]
    lines.append(f"Date:      {date_line}")
    lines.append(f"Cashier:   {sale_data.get('cashier_name','Staff')}")
    lines.append('-' * W)
    header = f"{'ITEM':<20} {'QTY':>6} {'PRICE':>9} {'TOTAL':>9}"
    lines.append(header)
    lines.append('-' * W)
    for item in sale_data.get('items', []):
        raw_name = str(item.get('product_name','') or '')
        qty_val = float(item.get('quantity', 1) or 1)
        qty = f"{qty_val:g}" if qty_val % 1 else f"{int(qty_val)}"
        price = f"{float(item.get('unit_price',0) or 0):>9.2f}"
        total = f"{float(item.get('total',0) or 0):>9.2f}"
        chunks = [raw_name[i:i+20] for i in range(0, len(raw_name), 20)] or ['']
        lines.append(f"{chunks[0]:<20} {qty:>6} {price} {total}")
        for cont in chunks[1:3]:
            lines.append(f"{cont:<20}")
    lines.append('-' * W)
    from printing.sale_documents import receipt_total_rows
    for label, amount in receipt_total_rows(
        sale_data.get('subtotal', 0), sale_data.get('discount', 0),
        sale_data.get('tax', 0), sale_data.get('total', 0),
    ):
        if label in ("Tax", "Total"):
            continue
        shown = f"-{abs(amount):.2f}" if label == "Discount" else f"{amount:.2f}"
        lines.append(left_right(f"{label}:", shown))
    if sale_data.get('tax', 0) > 0:
        lines.append(left_right('Tax:', f"{sale_data.get('tax',0):.2f}"))
    adj = float(sale_data.get('cash_rounding_adj') or 0)
    orig = sale_data.get('original_total')
    if (orig is None or float(orig or 0) <= 0) and abs(adj) > 0.009:
        orig = float(sale_data.get('total') or 0) - adj
    pm_check = str(sale_data.get('payment_method', 'cash')).lower()
    is_electronic = any(x in pm_check for x in ('mpesa', 'm-pesa', 'card', 'bank', 'cheque', 'eft'))
    elec = float(sale_data.get('electronic_paid') or 0)
    is_mixed = 'mixed' in pm_check or elec > 0.009
    if abs(adj) > 0.009 and (not is_electronic or is_mixed):
        if orig is not None:
            lines.append(left_right('Original Total:', f"{float(orig):,.2f}"))
        sign = '+' if adj >= 0 else '-'
        lines.append(left_right('Cash Rounding:', f"{sign}{abs(adj):,.2f}"))
    lines.append(left_right('TOTAL:', f"{currency} {sale_data.get('total',0):,.2f}"))
    credit_applied = float(sale_data.get('credit_applied') or 0)
    if credit_applied > 0:
        lines.append(left_right('Store Credit Applied:', f"-{credit_applied:,.2f}"))
    pm = str(sale_data.get('payment_method', 'cash'))
    if 'mpesa' in pm.lower() or pm.lower() == 'm-pesa':
        till = sale_data.get('mpesa_till', '')
        pb   = sale_data.get('mpesa_paybill', '')
        if till:
            lines.append(left_right('M-Pesa Till:', till))
        if pb:
            lines.append(left_right('Paybill:', pb))
        lines.extend(mpesa_receipt_lines(sale_data))
    elif _mentions_mpesa(sale_data.get('electronic_method')):
        lines.extend(mpesa_receipt_lines(sale_data))
    if elec > 0.009:
        em = (sale_data.get('electronic_method') or 'Electronic').strip() or 'Electronic'
        cash_amt = float(sale_data.get('cash_paid') or 0)
        if cash_amt < 0.009:
            cash_amt = max(0.0, round(float(sale_data.get('amount_paid') or 0) - elec, 2))
        lines.append(left_right(f'{em}:', f"{elec:,.2f}"))
        lines.append(left_right('Cash:', f"{cash_amt:,.2f}"))
    else:
        lines.append(left_right(f"Paid ({pm}):",
                                 f"{sale_data.get('amount_paid',0):,.2f}"))
    if sale_data.get('change_amount', 0) > 0:
        lines.append(left_right('Change Returned:', f"{sale_data.get('change_amount',0):,.2f}"))
    # Payment variance split (excess Till / M-Pesa)
    # Additional customer payment is internal-only — omit from customer receipt text
    var = sale_data.get('variance') or {}
    handling = (var.get('handling') or '').strip().lower()
    if handling != 'additional_payment' and var and float(var.get('excess_amount') or 0) > 0:
        lines.append('-' * W)
        lines.append(center_text('*** PAYMENT VARIANCE ***'))
        excess = float(var.get('excess_amount') or 0)
        if float(var.get('tip_amount') or 0) > 0:
            lines.append(left_right('Tip:', f"{var.get('tip_amount'):,.2f}"))
        if float(var.get('transport_amount') or 0) > 0:
            lines.append(left_right('Transport/Delivery:', f"{var.get('transport_amount'):,.2f}"))
        if float(var.get('deposit_amount') or 0) > 0:
            lines.append(left_right('Customer Deposit:', f"{var.get('deposit_amount'):,.2f}"))
        if float(var.get('advance_amount') or 0) > 0:
            lines.append(left_right('Advance Payment:', f"{var.get('advance_amount'):,.2f}"))
        if float(var.get('misc_amount') or 0) > 0:
            cat = var.get('misc_category') or 'Misc'
            lines.append(left_right(f'Misc ({cat}):', f"{var.get('misc_amount'):,.2f}"))
        if float(var.get('change_returned') or 0) > 0 and not sale_data.get('change_amount'):
            lines.append(left_right('Change Returned:', f"{var.get('change_returned'):,.2f}"))
        if handling in ('deposit', 'advance') and sale_data.get('wallet_balance') is not None:
            lines.append(left_right('Credit Balance:',
                                    f"{currency} {float(sale_data.get('wallet_balance')):,.2f}"))
        if var.get('reason'):
            lines.append(left_right('Note:', str(var.get('reason'))[:28]))
    # ── Part payment / credit sale (debt) block ──────────────────────────────
    pm_low = pm.lower()
    if pm_low in ('part payment', 'credit sale', 'credit'):
        balance = round(float(sale_data.get('total', 0) or 0)
                        - float(sale_data.get('amount_paid', 0) or 0)
                        - credit_applied, 2)
        if balance > 0:
            lines.append('-' * W)
            lines.append(center_text('*** CREDIT SALE ***' if pm_low != 'part payment'
                                     else '*** PART PAYMENT ***'))
            if sale_data.get('customer_name'):
                lines.append(left_right('Customer:', str(sale_data.get('customer_name'))))
            if sale_data.get('debt_invoice_number'):
                lines.append(left_right('Debt Invoice:', str(sale_data.get('debt_invoice_number'))))
            if sale_data.get('due_date'):
                lines.append(left_right('Due Date:', str(sale_data.get('due_date'))))
            lines.append(left_right('Outstanding Balance:', f"{currency} {balance:,.2f}"))
    lines.append('=' * W)
    lines.append(center_text(sale_data.get('receipt_footer', 'Thank you!')))
    lines.append(center_text('Powered by MugoByte Technologies'))
    lines.append(center_text('mugobyte.com'))
    lines.append('=' * W)
    return '\n'.join(lines)
