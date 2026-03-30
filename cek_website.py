"""
╔══════════════════════════════════════════════════════════════════╗
║         CEK WEBSITE AKTIF / TIDAK AKTIF  v2.0                  ║
║         Support: TXT, CSV | Concurrent | Smart Retry            ║
╚══════════════════════════════════════════════════════════════════╝
"""

import csv
import os
import re
import sys
import ssl
import socket
import time
import json
import datetime
from html import unescape
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, urljoin
from urllib.request import Request, build_opener, HTTPRedirectHandler, HTTPSHandler
from urllib.error import URLError, HTTPError

# ──────────────────────────────────────────────
# KONFIGURASI
# ──────────────────────────────────────────────
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:124.0) Gecko/20100101 Firefox/124.0",
]

TIMEOUT         = 10          # detik per request
CONNECT_TIMEOUT = 6           # detik untuk koneksi awal
MAX_WORKERS     = 20          # thread paralel
MAX_RETRIES     = 2           # retry per URL jika gagal
RETRY_DELAY     = 1.5         # detik antar retry
MAX_REDIRECTS   = 10          # batas redirect
READ_SIZE       = 200_000     # byte HTML yang dibaca

# ──────────────────────────────────────────────
# ANSI COLOR
# ──────────────────────────────────────────────
RED     = "\033[91m"
YELLOW  = "\033[93m"
GREEN   = "\033[92m"
CYAN    = "\033[96m"
BLUE    = "\033[94m"
MAGENTA = "\033[95m"
RESET   = "\033[0m"
BOLD    = "\033[1m"
DIM     = "\033[2m"

def c(text, color): return f"{color}{text}{RESET}"


# ──────────────────────────────────────────────
# FILE INPUT
# ──────────────────────────────────────────────
def clean_path(text):
    return (text or "").strip().strip('"').strip("'")


def pilih_file_gui():
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        fp = filedialog.askopenfilename(
            title="Pilih file list website",
            filetypes=[("Supported", "*.txt *.csv"), ("All", "*.*")],
        )
        root.destroy()
        return fp or ""
    except Exception:
        return ""


def read_urls_from_txt(file_path):
    urls = []
    with open(file_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)
    return urls


def read_urls_from_csv(file_path):
    urls = []
    with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        rows = list(reader)
    if not rows:
        return urls

    header = [str(col).strip().lower() for col in rows[0]]
    candidates = ["url", "website", "domain", "link", "site", "host"]
    col_index = next((header.index(n) for n in candidates if n in header), None)

    start_row = 1 if col_index is not None else 0
    idx = col_index if col_index is not None else 0
    for row in rows[start_row:]:
        if len(row) > idx:
            v = str(row[idx]).strip()
            if v:
                urls.append(v)
    return urls


def read_urls(file_path):
    lower = file_path.lower()
    if lower.endswith(".txt"):
        return read_urls_from_txt(file_path)
    if lower.endswith(".csv"):
        return read_urls_from_csv(file_path)
    raise ValueError("Format file harus .txt atau .csv")


def deduplicate_urls(urls):
    seen, result = set(), []
    for url in urls:
        key = str(url).strip().lower()
        if key and key not in seen:
            seen.add(key)
            result.append(url)
    return result


# ──────────────────────────────────────────────
# URL / DNS UTILITIES
# ──────────────────────────────────────────────
def normalize_url(raw):
    raw = str(raw).strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    # hapus trailing slash ganda
    return re.sub(r"/{2,}$", "/", raw)


def extract_host(url):
    parsed = urlparse(normalize_url(url))
    return (parsed.netloc or "").split(":")[0].strip()


def build_candidate_urls(raw_url):
    raw = str(raw_url).strip()
    if not raw:
        return []
    if raw.startswith(("http://", "https://")):
        return [raw]
    return [f"https://{raw}", f"http://{raw}"]


def resolve_ip(hostname):
    try:
        return socket.gethostbyname(hostname)
    except Exception:
        return ""


def dns_resolves(hostname):
    try:
        socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
        return True
    except Exception:
        return False


def is_valid_hostname(hostname):
    if not hostname or len(hostname) > 253:
        return False
    labels = hostname.rstrip(".").split(".")
    if len(labels) < 2:
        return False
    allowed = re.compile(r"^(?!-)[A-Z\d\-]{1,63}(?<!-)$", re.IGNORECASE)
    return all(allowed.match(lbl) for lbl in labels)


# ──────────────────────────────────────────────
# HTML PARSING
# ──────────────────────────────────────────────
def extract_title(html_text):
    if not html_text:
        return ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.IGNORECASE | re.DOTALL)
    if not m:
        return ""
    title = unescape(m.group(1))
    title = re.sub(r"\s+", " ", title).strip()
    return title[:150]


def extract_meta_description(html_text):
    if not html_text:
        return ""
    m = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']{0,200})',
        html_text, re.IGNORECASE
    )
    if not m:
        m = re.search(
            r'<meta[^>]+content=["\']([^"\']{0,200})["\'][^>]+name=["\']description["\']',
            html_text, re.IGNORECASE
        )
    return m.group(1).strip() if m else ""


def detect_parked_domain(html_text, title):
    if not html_text:
        return False
    parked_signals = [
        "this domain is for sale",
        "domain for sale",
        "buy this domain",
        "parked domain",
        "domain parking",
        "this domain may be for sale",
        "sedang dijual",
        "domain ini dijual",
        "coming soon",
        "under construction",
    ]
    combined = (html_text[:5000] + " " + title).lower()
    return any(sig in combined for sig in parked_signals)


def detect_cloudflare_block(html_text, status_code):
    if status_code in (403, 429, 503) and html_text:
        sigs = ["cloudflare", "attention required", "ray id:", "cf-ray"]
        text_lower = html_text[:3000].lower()
        return sum(1 for s in sigs if s in text_lower) >= 2
    return False


# ──────────────────────────────────────────────
# HTTP ENGINE
# ──────────────────────────────────────────────
def get_user_agent(index=0):
    return USER_AGENTS[index % len(USER_AGENTS)]


def make_ssl_context(verify=True):
    if verify:
        ctx = ssl.create_default_context()
    else:
        ctx = ssl._create_unverified_context()
    ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
    return ctx


def make_opener(ignore_ssl=False, max_redirects=MAX_REDIRECTS):
    class LimitedRedirectHandler(HTTPRedirectHandler):
        redirect_count = 0

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            self.__class__.redirect_count += 1
            if self.__class__.redirect_count > max_redirects:
                raise URLError("Too many redirects")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    ctx = make_ssl_context(verify=not ignore_ssl)
    return build_opener(LimitedRedirectHandler(), HTTPSHandler(context=ctx))


def http_request(url, method="GET", ignore_ssl=False, ua_index=0, extra_headers=None):
    """
    Buat HTTP request dan kembalikan dict hasil.
    """
    opener = make_opener(ignore_ssl=ignore_ssl)
    req = Request(url)
    req.add_header("User-Agent", get_user_agent(ua_index))
    req.add_header("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
    req.add_header("Accept-Language", "en-US,en;q=0.5")
    req.add_header("Accept-Encoding", "identity")
    req.add_header("Connection", "keep-alive")
    req.add_header("Cache-Control", "no-cache")
    if extra_headers:
        for k, v in extra_headers.items():
            req.add_header(k, v)
    req.get_method = lambda: method

    try:
        with opener.open(req, timeout=TIMEOUT) as resp:
            code        = resp.getcode()
            final_url   = resp.geturl()
            ct          = resp.headers.get("Content-Type", "")
            server      = resp.headers.get("Server", "")
            powered_by  = resp.headers.get("X-Powered-By", "")
            title       = ""
            description = ""
            parked      = False
            cf_block    = False

            if method == "GET" and "text/html" in ct.lower():
                try:
                    html   = resp.read(READ_SIZE).decode("utf-8", errors="ignore")
                    title  = extract_title(html)
                    description = extract_meta_description(html)
                    parked = detect_parked_domain(html, title)
                    cf_block = detect_cloudflare_block(html, code)
                except Exception:
                    pass

            return {
                "ok": True,
                "status_code": code,
                "message": f"{method} {code}",
                "final_url": final_url,
                "title": title,
                "description": description,
                "parked": parked,
                "cf_block": cf_block,
                "server": server,
                "powered_by": powered_by,
                "error_type": None,
            }

    except HTTPError as e:
        code      = e.code
        final_url = getattr(e, "url", url)
        title     = ""
        description = ""
        parked    = False
        cf_block  = False
        try:
            body = e.read(100_000).decode("utf-8", errors="ignore")
            title   = extract_title(body)
            parked  = detect_parked_domain(body, title)
            cf_block = detect_cloudflare_block(body, code)
        except Exception:
            pass

        # HEAD tidak reliable untuk beberapa kode → paksa ulang sebagai GET
        if method == "HEAD" and code in (400, 403, 405, 406, 409, 429, 500, 501, 502, 503):
            return {
                "ok": False,
                "status_code": code,
                "message": f"HEAD tidak reliable ({code}) — perlu GET",
                "final_url": final_url,
                "title": title,
                "description": description,
                "parked": parked,
                "cf_block": cf_block,
                "server": "",
                "powered_by": "",
                "error_type": "HEAD_UNRELIABLE",
            }

        ok = (200 <= code < 400) or code in (401, 403)
        return {
            "ok": ok,
            "status_code": code,
            "message": f"{method} {code}",
            "final_url": final_url,
            "title": title,
            "description": description,
            "parked": parked,
            "cf_block": cf_block,
            "server": "",
            "powered_by": "",
            "error_type": "HTTP_ERROR",
        }

    except ssl.SSLCertVerificationError as e:
        return _err(method, url, f"SSL Cert Error: {e}", "SSL_CERT")
    except ssl.SSLError as e:
        return _err(method, url, f"SSL Error: {e}", "SSL")
    except socket.timeout:
        return _err(method, url, "Timeout", "TIMEOUT")
    except URLError as e:
        reason = str(e.reason)
        if "timed out" in reason.lower():
            etype = "TIMEOUT"
        elif "refused" in reason.lower():
            etype = "CONN_REFUSED"
        elif "name" in reason.lower():
            etype = "DNS"
        else:
            etype = "URL_ERROR"
        return _err(method, url, f"URLError: {reason}", etype)
    except Exception as e:
        return _err(method, url, f"Error: {e}", "UNKNOWN")


def _err(method, url, msg, etype):
    return {
        "ok": False,
        "status_code": "",
        "message": f"{method} {msg}",
        "final_url": url,
        "title": "",
        "description": "",
        "parked": False,
        "cf_block": False,
        "server": "",
        "powered_by": "",
        "error_type": etype,
    }


# ──────────────────────────────────────────────
# CLASSIFY / REASON
# ──────────────────────────────────────────────
def classify_reason(result, dns_ok=True):
    if not dns_ok:
        return "DNS tidak bisa di-resolve"
    etype = result.get("error_type", "")
    msg   = (result.get("message") or "").lower()
    code  = str(result.get("status_code", "")).strip()

    if etype == "SSL_CERT":   return "SSL: Sertifikat tidak valid"
    if etype == "SSL":        return "SSL Error"
    if etype == "TIMEOUT":    return "Timeout"
    if etype == "CONN_REFUSED": return "Koneksi ditolak server"
    if etype == "DNS":        return "DNS Error"
    if result.get("cf_block"): return "Diblokir Cloudflare / WAF"
    if result.get("parked"):  return "Domain diparkir / dijual"
    if code.startswith("5"):  return f"HTTP Server Error ({code})"
    if code.startswith("4"):  return f"HTTP Client Error ({code})"
    if "too many redirects" in msg: return "Terlalu banyak redirect (loop?)"
    if "timeout" in msg:      return "Timeout"
    return "Tidak dapat diakses"


# ──────────────────────────────────────────────
# CORE CHECKER  (logika utama)
# ──────────────────────────────────────────────
def check_website(raw_url):
    original = str(raw_url).strip()
    start_ts = time.time()

    def base():
        return {
            "url": original,
            "active": False,
            "status_code": "",
            "ip_address": "",
            "title": "",
            "description": "",
            "reason": "",
            "checked_url": "",
            "parked": False,
            "cf_block": False,
            "server": "",
            "powered_by": "",
            "response_time_ms": 0,
        }

    if not original:
        r = base(); r["reason"] = "URL kosong"; return r

    hostname = extract_host(original)
    if not is_valid_hostname(hostname):
        r = base(); r["reason"] = "Hostname tidak valid"; return r

    ip_address = resolve_ip(hostname)
    dns_ok     = dns_resolves(hostname)

    if not dns_ok:
        r = base()
        r["ip_address"] = ip_address
        r["reason"]     = "DNS tidak bisa di-resolve"
        r["response_time_ms"] = int((time.time() - start_ts) * 1000)
        return r

    candidates   = build_candidate_urls(original)
    last_result  = None
    attempt      = 0

    for candidate in candidates:
        # ── Tahap 1: HEAD request ──
        head = http_request(candidate, "HEAD", ignore_ssl=False, ua_index=attempt)

        # Jika HEAD ok, lanjut GET ke final_url untuk ambil title
        if head["ok"]:
            get = http_request(head["final_url"], "GET", ignore_ssl=False, ua_index=attempt)
            elapsed = int((time.time() - start_ts) * 1000)
            r = base()
            r.update({
                "url":             get["final_url"] or head["final_url"],
                "active":          True,
                "status_code":     get["status_code"] or head["status_code"],
                "ip_address":      ip_address,
                "title":           get["title"],
                "description":     get["description"],
                "parked":          get["parked"],
                "cf_block":        get["cf_block"],
                "server":          get["server"],
                "powered_by":      get["powered_by"],
                "checked_url":     get["final_url"] or head["final_url"],
                "response_time_ms": elapsed,
            })
            return r

        # HEAD tidak reliable → langsung GET
        # ── Tahap 2: GET request ──
        get = http_request(candidate, "GET", ignore_ssl=False, ua_index=attempt)

        if get["ok"]:
            elapsed = int((time.time() - start_ts) * 1000)
            r = base()
            r.update({
                "url":             get["final_url"],
                "active":          True,
                "status_code":     get["status_code"],
                "ip_address":      ip_address,
                "title":           get["title"],
                "description":     get["description"],
                "parked":          get["parked"],
                "cf_block":        get["cf_block"],
                "server":          get["server"],
                "powered_by":      get["powered_by"],
                "checked_url":     get["final_url"],
                "response_time_ms": elapsed,
            })
            return r

        # ── Tahap 3: Retry SSL diabaikan ──
        if get["error_type"] in ("SSL", "SSL_CERT"):
            retry = http_request(candidate, "GET", ignore_ssl=True, ua_index=attempt)
            if retry["ok"]:
                elapsed = int((time.time() - start_ts) * 1000)
                r = base()
                r.update({
                    "url":             retry["final_url"],
                    "active":          True,
                    "status_code":     retry["status_code"],
                    "ip_address":      ip_address,
                    "title":           retry["title"],
                    "description":     retry["description"],
                    "parked":          retry["parked"],
                    "cf_block":        retry["cf_block"],
                    "server":          retry["server"],
                    "powered_by":      retry["powered_by"],
                    "checked_url":     retry["final_url"],
                    "response_time_ms": elapsed,
                    "reason":          "SSL tidak valid (dilewati)",
                })
                return r
            last_result = retry
            continue

        # ── Tahap 4: Retry dengan UA berbeda (anti-bot bypass) ──
        if get["error_type"] in ("TIMEOUT", "CONN_REFUSED", "URL_ERROR", "UNKNOWN") or \
                (isinstance(get["status_code"], int) and get["status_code"] in (403, 429, 503)):
            for retry_num in range(1, MAX_RETRIES + 1):
                time.sleep(RETRY_DELAY * retry_num)
                retry = http_request(
                    candidate, "GET", ignore_ssl=False,
                    ua_index=attempt + retry_num,
                    extra_headers={"Referer": "https://www.google.com/"}
                )
                if retry["ok"]:
                    elapsed = int((time.time() - start_ts) * 1000)
                    r = base()
                    r.update({
                        "url":             retry["final_url"],
                        "active":          True,
                        "status_code":     retry["status_code"],
                        "ip_address":      ip_address,
                        "title":           retry["title"],
                        "description":     retry["description"],
                        "parked":          retry["parked"],
                        "cf_block":        retry["cf_block"],
                        "server":          retry["server"],
                        "powered_by":      retry["powered_by"],
                        "checked_url":     retry["final_url"],
                        "response_time_ms": elapsed,
                    })
                    return r
                last_result = retry
            # retry habis, lanjut ke kandidat berikutnya
        else:
            last_result = get

        attempt += 1

    # ── Semua kandidat gagal ──
    elapsed = int((time.time() - start_ts) * 1000)
    reason  = classify_reason(last_result or {}, dns_ok=dns_ok)
    r = base()
    r.update({
        "ip_address":       ip_address,
        "status_code":      last_result["status_code"] if last_result else "",
        "title":            last_result["title"] if last_result else "",
        "description":      last_result.get("description", "") if last_result else "",
        "parked":           last_result.get("parked", False) if last_result else False,
        "cf_block":         last_result.get("cf_block", False) if last_result else False,
        "server":           last_result.get("server", "") if last_result else "",
        "checked_url":      last_result["final_url"] if last_result else "",
        "reason":           reason,
        "response_time_ms": elapsed,
    })
    return r


# ──────────────────────────────────────────────
# OUTPUT / DISPLAY
# ──────────────────────────────────────────────
SEP_MAJOR = "═" * 110
SEP_MINOR = "─" * 110


def status_label(item):
    code = item["status_code"]
    if not item["active"]:
        return c(f"[{code or 'ERR'}]", RED)
    if code in (301, 302, 303, 307, 308):
        return c(f"[{code} REDIRECT]", YELLOW)
    if code in (401, 403):
        return c(f"[{code} AUTH]", YELLOW)
    if isinstance(code, int) and 200 <= code < 300:
        return c(f"[{code} OK]", GREEN)
    return c(f"[{code}]", YELLOW)


def format_active_line(item, index):
    title_str  = f" | {item['title'][:60]}" if item["title"] else ""
    ip_str     = item["ip_address"] or "-"
    rt_str     = c(f"{item['response_time_ms']}ms", DIM)
    cf_str     = c(" [CF-BLOCK]", YELLOW) if item["cf_block"] else ""
    return (
        f"  {c(str(index).rjust(4), DIM)}.  {status_label(item)}  "
        f"{item['url'][:70]}  [{ip_str}]  {rt_str}{title_str}{cf_str}"
    )


def format_inactive_line(item, index):
    ip_str     = item["ip_address"] or "-"
    code_str   = str(item["status_code"]) if item["status_code"] != "" else "N/A"
    return (
        f"  {c(str(index).rjust(4), DIM)}.  "
        f"{c('[' + code_str + ']', RED)}  "
        f"{item['url'][:65]}  [{ip_str}]  "
        f"{c('[' + item['reason'] + ']', RED)}"
    )


def print_active_results(results):
    active = sorted(
        [r for r in results if r["active"]],
        key=lambda x: x["url"].lower()
    )
    print(SEP_MAJOR)
    print(BOLD + f"  WEBSITE AKTIF  ({len(active)} total)" + RESET)
    print(SEP_MAJOR)
    if not active:
        print(c("  Tidak ada website aktif.", RED))
        return
    for i, item in enumerate(active, 1):
        print(format_active_line(item, i))


def print_inactive_results(results):
    inactive = sorted(
        [r for r in results if not r["active"]],
        key=lambda x: x["url"].lower()
    )
    print()
    print(SEP_MAJOR)
    print(BOLD + f"  WEBSITE TIDAK AKTIF  ({len(inactive)} total)" + RESET)
    print(SEP_MAJOR)
    if not inactive:
        print(c("  Tidak ada website tidak aktif.", GREEN))
        return
    for i, item in enumerate(inactive, 1):
        print(format_inactive_line(item, i))


def print_statistics(results):
    total          = len(results)
    active_count   = sum(1 for r in results if r["active"])
    inactive_count = total - active_count

    cf_count       = sum(1 for r in results if r.get("cf_block"))
    redirect_count = sum(1 for r in results if r["active"] and isinstance(r["status_code"], int) and r["status_code"] in (301, 302, 303, 307, 308))
    auth_count     = sum(1 for r in results if r["active"] and r["status_code"] in (401, 403))

    active_times = [r["response_time_ms"] for r in results if r["active"] and r["response_time_ms"] > 0]
    avg_rt = int(sum(active_times) / len(active_times)) if active_times else 0
    fast   = sum(1 for t in active_times if t < 1000)
    slow   = sum(1 for t in active_times if t >= 3000)

    active_pct   = active_count   / total * 100 if total else 0
    inactive_pct = inactive_count / total * 100 if total else 0

    print()
    print(SEP_MAJOR)
    print(BOLD + "  STATISTIK HASIL" + RESET)
    print(SEP_MAJOR)
    print(f"  {'Total URL diproses':<30}: {c(str(total), BOLD)}")
    print(SEP_MINOR)
    print(f"  {'Website Aktif':<30}: {c(str(active_count), GREEN)}  ({active_pct:.1f}%)")
    print(f"  {'Website Tidak Aktif':<30}: {c(str(inactive_count), RED)}  ({inactive_pct:.1f}%)")
    print(SEP_MINOR)
    print(f"  {'Redirect (3xx)':<30}: {c(str(redirect_count), YELLOW)}")
    print(f"  {'Auth / Perlu Login (401/403)':<30}: {c(str(auth_count), YELLOW)}")
    print(f"  {'Diblokir Cloudflare/WAF':<30}: {c(str(cf_count), YELLOW)}")
    print(SEP_MINOR)
    print(f"  {'Rata-rata Response Time':<30}: {c(str(avg_rt) + 'ms', CYAN)}")
    print(f"  {'Respon Cepat (<1 detik)':<30}: {c(str(fast), GREEN)}")
    print(f"  {'Respon Lambat (≥3 detik)':<30}: {c(str(slow), RED)}")


def print_legend():
    print()
    print(SEP_MAJOR)
    print(BOLD + "  KETERANGAN" + RESET)
    print(SEP_MAJOR)
    print(f"  {c('Hijau  ', GREEN)} : Aktif normal (2xx)")
    print(f"  {c('Kuning ', YELLOW)} : Redirect / 401 / 403 / Cloudflare")
    print(f"  {c('Merah  ', RED)}  : Tidak aktif / Error")


# ──────────────────────────────────────────────
# EXPORT HASIL
# ──────────────────────────────────────────────
def export_csv(results, output_path):
    fieldnames = [
        "url", "active", "status_code", "ip_address",
        "response_time_ms", "title", "description",
        "server", "powered_by", "parked", "cf_block",
        "reason", "checked_url"
    ]
    with open(output_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in sorted(results, key=lambda x: (not x["active"], x["url"].lower())):
            row = {k: r.get(k, "") for k in fieldnames}
            row["active"] = "Ya" if r["active"] else "Tidak"
            writer.writerow(row)
    print(f"\n  {c('✔', GREEN)} Hasil diekspor ke: {c(output_path, CYAN)}")


def export_json(results, output_path):
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    print(f"  {c('✔', GREEN)} JSON diekspor ke: {c(output_path, CYAN)}")


def ask_export(results, input_path):
    print()
    print(SEP_MINOR)
    try:
        ans = input("  Export hasil? [C=CSV / J=JSON / B=Keduanya / Enter=Skip]: ").strip().upper()
    except (EOFError, KeyboardInterrupt):
        return

    if not ans:
        return

    base_name = os.path.splitext(input_path)[0]
    ts        = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    if "C" in ans or "B" in ans:
        export_csv(results, f"{base_name}_hasil_{ts}.csv")
    if "J" in ans or "B" in ans:
        export_json(results, f"{base_name}_hasil_{ts}.json")


# ──────────────────────────────────────────────
# PROGRESS PRINTER
# ──────────────────────────────────────────────
class ProgressPrinter:
    def __init__(self, total):
        self.total    = total
        self.done     = 0
        self.active   = 0
        self.inactive = 0
        self._lock    = __import__("threading").Lock()

    def update(self, result):
        with self._lock:
            self.done += 1
            if result["active"]:
                self.active += 1
            else:
                self.inactive += 1
            pct   = self.done / self.total * 100
            bar   = int(pct / 2)
            bar_s = c("█" * bar, GREEN) + c("░" * (50 - bar), DIM)
            line  = (
                f"\r  [{bar_s}] "
                f"{c(str(self.done), BOLD)}/{self.total} "
                f"| {c(str(self.active), GREEN)} aktif "
                f"| {c(str(self.inactive), RED)} tidak aktif"
            )
            sys.stdout.write(line)
            sys.stdout.flush()
            if self.done == self.total:
                print()


# ──────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────
def main():
    print(SEP_MAJOR)
    print(BOLD + "  CEK WEBSITE AKTIF / TIDAK AKTIF  v2.0" + RESET)
    print(SEP_MAJOR)
    print("  Support : TXT, CSV")
    print("  Fitur   : Smart Retry · SSL Bypass · Parked Detection · CF Detection · Export CSV/JSON")
    print("  Thread  : " + str(MAX_WORKERS))
    print()

    # ── Pilih file ──
    if len(sys.argv) > 1:
        file_path = clean_path(sys.argv[1])
    else:
        raw = clean_path(input("  Masukkan path file (Enter = pilih via Explorer): "))
        file_path = raw if raw else pilih_file_gui()

    if not file_path:
        print(c("  Tidak ada file yang dipilih.", RED)); sys.exit(1)
    if not os.path.exists(file_path):
        print(c(f"  File tidak ditemukan: {file_path}", RED)); sys.exit(1)

    try:
        urls = read_urls(file_path)
    except Exception as e:
        print(c(f"  Gagal membaca file: {e}", RED)); sys.exit(1)

    urls = deduplicate_urls([u.strip() for u in urls if str(u).strip()])
    if not urls:
        print(c("  Tidak ada URL valid di file.", RED)); sys.exit(0)

    print(f"  File input      : {c(file_path, CYAN)}")
    print(f"  URL unik        : {c(str(len(urls)), BOLD)}")
    print(f"  Max threads     : {MAX_WORKERS}")
    print(f"  Timeout         : {TIMEOUT}s  |  Max retry: {MAX_RETRIES}")
    print()

    # ── Proses paralel ──
    results  = []
    progress = ProgressPrinter(len(urls))

    print(f"  Memulai pengecekan…\n")
    t0 = time.time()

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(check_website, url): url for url in urls}
        for future in as_completed(futures):
            try:
                result = future.result()
            except Exception as e:
                url = futures[future]
                result = {
                    "url": url, "active": False, "status_code": "",
                    "ip_address": "", "title": "", "description": "",
                    "reason": f"Exception: {e}", "checked_url": "",
                    "parked": False, "cf_block": False,
                    "server": "", "powered_by": "",
                    "response_time_ms": 0,
                }
            results.append(result)
            progress.update(result)

    elapsed_total = time.time() - t0
    print(f"\n  {c('Selesai dalam', DIM)} {c(f'{elapsed_total:.1f}s', BOLD)}\n")

    # ── Tampilkan hasil ──
    print_active_results(results)
    print_inactive_results(results)
    print_statistics(results)
    print_legend()

    # ── Export ──
    ask_export(results, file_path)

    print()
    print(SEP_MAJOR)
    print(BOLD + "  Selesai." + RESET)
    print(SEP_MAJOR)


if __name__ == "__main__":
    main()
