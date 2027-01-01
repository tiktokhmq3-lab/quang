#!/usr/bin/env python3
"""Tải Video cho iPhone. Chạy trong app miễn phí a-Shell mini hoặc a-Shell.

Cài, làm một lần: mở a-Shell mini rồi dán dòng này
    curl -L https://raw.githubusercontent.com/tiktokhmq3-lab/quang/main/iphone/taivideo.py -o tv.py && python3 tv.py
Các lần sau chỉ cần gõ: tai

Cách chạy: file này mở một trang ngay trong a-Shell, chỉ iPhone này vào được,
và dùng yt-dlp để tải. Luồng chính tải video và gọi lệnh của a-Shell, vì vài
lệnh của a-Shell chỉ chạy đúng ở luồng chính. Trang giao diện chạy ở luồng phụ.

Chỉ tải video của bạn hoặc video bạn được phép dùng.
"""
import importlib
import json
import os
import queue
import re
import secrets
import shutil
import site
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONG = 3467
TRANG = "http://127.0.0.1:%d/" % CONG
TAI_LIEU = os.path.expanduser("~/Documents")
THU_MUC = os.path.join(TAI_LIEU, "TaiVideo")           # thấy được trong app Tệp
SO = os.path.join(TAI_LIEU, ".taivideo", "lichsu.json")  # lịch sử
GOI = ["yt-dlp", "yt-dlp-ejs", "yt-dlp-apple-webkit-jsi", "certifi"]
MA = secrets.token_hex(16)
TOI_DA = 5000

khoa = threading.RLock()
viec = []                 # mới nhất đứng đầu
hang = queue.Queue()      # việc tải, chạy lần lượt
nhanh = queue.Queue()     # lệnh của a-Shell: mở bảng chia sẻ, xem, dán
tat = threading.Event()
may = {"dang": False, "bao": ""}


# ---------- Lịch sử và video trùng ----------

THUA = re.compile(r"^(utm_.*|fbclid|igsh|igshid|si|feature|pp|_r|_t|is_from_webapp|sender_device"
                  r"|sender_web_id|web_id|is_copy_url|share_.*|mibextid)$")


def gon_link(s):
    """Bỏ phần thừa của link, để hai link cùng một video thành giống nhau."""
    try:
        u = urllib.parse.urlsplit(s)
        h = (u.hostname or "").lower()
    except ValueError:
        return s
    h = re.sub(r"^(www|m|mobile)\.", "", h)
    p, q = u.path.rstrip("/"), urllib.parse.parse_qsl(u.query)
    if h == "youtu.be":
        return "youtube.com " + p.strip("/")
    if h in ("youtube.com", "music.youtube.com"):
        if p.startswith("/shorts/"):
            return "youtube.com " + p[8:]
        if dict(q).get("v"):
            return "youtube.com " + dict(q)["v"]
    bo_het = h in ("tiktok.com", "x.com", "twitter.com")
    q = sorted((k, v) for k, v in q if not bo_het and not THUA.match(k))
    return h + p + "?" + urllib.parse.urlencode(q)


def gon_ma(info):
    """Mã video của trang, ví dụ 'tiktok 7123'. Link file trần không có mã riêng nên bỏ trống."""
    trang = (info.get("extractor_key") or info.get("extractor") or "").lower().replace(":", "")
    if trang in ("", "generic") or not info.get("id"):
        return ""
    return "%s %s" % (trang, info["id"])


def bo_dau(s):
    """Tên file không dấu, để lệnh của a-Shell đọc đúng."""
    s = unicodedata.normalize("NFKD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in s if not unicodedata.combining(c))


def duong_file(v):
    return os.path.join(THU_MUC, v["file"]) if v["file"] else ""


def tim_trung(v):
    """Lần tải xong gần nhất của cùng video. Bản tiếng và bản hình tính riêng."""
    with khoa:
        for x in viec:
            if x is v or x["tt"] != "xong" or (x["kieu"] == "tieng") != (v["kieu"] == "tieng"):
                continue
            if gon_link(x["link"]) == gon_link(v["link"]) or (v["ma"] and x["ma"] == v["ma"]):
                return {"id": x["id"], "luc": x["xong"], "ten": x["ten"], "con": os.path.exists(duong_file(x))}
    return None


def luu():
    with khoa:
        l = [v for v in viec[:TOI_DA]]
        os.makedirs(os.path.dirname(SO), exist_ok=True)
        with open(SO + ".moi", "w", encoding="utf-8") as f:
            json.dump(l, f, ensure_ascii=False)
        os.replace(SO + ".moi", SO)  # đang ghi mà bị tắt thì vẫn còn bản cũ


def doc():
    try:
        with open(SO, encoding="utf-8") as f:
            l = json.load(f)
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        shutil.copy(SO, SO + ".hong")
        return
    for v in l:
        if v["tt"] in DANG:  # iPhone tắt app giữa chừng
            v["tt"], v["loi"] = "loi", "Bị dừng giữa chừng, bấm Tải lại để tải tiếp"
    viec[:] = l


# ---------- Tải ----------

DANG = ("cho", "tai", "ghep")
# iPhone chỉ lưu vào Ảnh được video H.264 hoặc HEVC, nên ưu tiên hai loại này.
HINH = "[vcodec~='^(avc|h26|hev|hvc)']"
TIENG = "[acodec~='^(mp4a|aac)']"
CHON = "bv*%s+ba%s/b%s/bv*+ba/b" % (HINH, TIENG, HINH)
KIEU = {
    "net": {"format": CHON, "format_sort": ["res", "vcodec:h264", "acodec:aac"], "merge_output_format": "mp4"},
    "720": {"format": CHON, "format_sort": ["res:720", "vcodec:h264", "acodec:aac"], "merge_output_format": "mp4"},
    "tieng": {"format": "ba[ext=m4a]/ba/b", "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}]},
}
DUOI = {"net": "", "720": "_720p", "tieng": "_tieng"}


def them(chu, kieu):
    if kieu not in KIEU:
        raise ValueError("Chưa chọn chất lượng")
    link = []
    for x in re.findall(r"https?://[^\s<>\"']+", chu):
        if x not in link:
            link.append(x)
    if not link:
        raise ValueError("Chưa thấy link nào. Link phải bắt đầu bằng https://")
    if len(link) > 50:
        raise ValueError("Mỗi lần tối đa 50 link")
    dem = trung = 0
    with khoa:
        co = {gon_link(v["link"]) + v["kieu"] for v in viec if v["tt"] in DANG or v["tt"] == "trung"}
        for x in link:
            if gon_link(x) + kieu in co:
                continue
            co.add(gon_link(x) + kieu)
            v = {"id": secrets.token_hex(6), "link": x, "kieu": kieu, "ten": "", "tt": "cho", "pt": 0, "tocdo": "",
                 "file": "", "loi": "", "luc": int(time.time()), "xong": 0, "co": 0, "ma": "", "trung": None,
                 "buoc": False}
            v["trung"] = tim_trung(v)
            viec.insert(0, v)
            dem += 1
            if v["trung"]:
                v["tt"] = "trung"  # dừng lại hỏi, chưa tải
                trung += 1
            else:
                hang.put(v)
        if not dem:
            raise ValueError("Link này đang có trong danh sách rồi")
        luu()
    return {"dem": dem, "trung": trung}


def tai(v):
    if v["tt"] != "cho":
        return
    import yt_dlp
    from yt_dlp.utils import DownloadCancelled

    v["tt"] = "tai"
    loi = []

    class Nhat:  # nơi yt-dlp ghi nhật ký, app chỉ giữ dòng lỗi
        def debug(self, s): pass
        def info(self, s): pass
        def warning(self, s): pass
        def error(self, s): loi.append(s)

    def xem_huy():
        chay_nhanh()
        if v["tt"] == "huy" or tat.is_set():
            raise DownloadCancelled("huỷ")

    def loc(info, *, incomplete=False):
        xem_huy()
        v["ten"] = info.get("title") or v["ten"]
        v["ma"] = gon_ma(info)
        info["ten_gon"] = bo_dau(v["ten"])
        if not v["buoc"] and not incomplete:
            v["trung"] = tim_trung(v)
            if v["trung"]:
                v["tt"] = "trung"
                return "trùng"
        return None

    def tien(d):
        xem_huy()
        tong = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d["status"] == "downloading" and tong:
            v["pt"] = min(100, d.get("downloaded_bytes", 0) * 100 / tong)
            v["tocdo"] = "%.1f MB/giây" % (d["speed"] / 1048576) if d.get("speed") else ""

    def sau(d):
        chay_nhanh()
        if d["status"] == "started" and v["tt"] == "tai":
            v["tt"] = "ghep"

    chon = dict(KIEU[v["kieu"]], quiet=True, no_warnings=True, noprogress=True, color="never", logger=Nhat(),
                progress_hooks=[tien], postprocessor_hooks=[sau], match_filter=loc, noplaylist=True,
                playlist_items="1", restrictfilenames=True, overwrites=True if v["buoc"] else None, retries=10,
                fragment_retries=10, socket_timeout=20, paths={"home": THU_MUC},
                outtmpl="%(ten_gon,title).60B_%(id).40B" + DUOI[v["kieu"]] + ".%(ext)s")
    try:
        with yt_dlp.YoutubeDL(chon) as y:
            info = y.extract_info(v["link"], download=True) or {}
        if info.get("entries"):
            info = next(iter(info["entries"]), None) or {}
        xuong = info.get("requested_downloads") or []
        if v["tt"] in DANG and xuong:
            f = xuong[0]["filepath"]
            v.update(file=os.path.basename(f), co=os.path.getsize(f), xong=int(time.time()), pt=100, tocdo="", trung=None)
            v["tt"] = "xong"  # để cuối cùng, trang thấy "xong" là mọi thứ đã đủ
        elif v["tt"] in DANG:
            v["loi"], v["tt"] = "Không thấy video nào trong link này", "loi"
    except DownloadCancelled:
        v["tt"] = "huy"
    except Exception as e:  # một link hỏng không được làm sập app
        if v["tt"] != "huy":
            v["loi"], v["tt"] = dich_loi("\n".join(loi) or str(e)), "loi"
    luu()


def dich_loi(s):
    """Đổi lỗi tiếng Anh thường gặp sang câu dễ hiểu."""
    t = s.lower()
    for dau, cau in (
        (("drm",), "Video này có khoá bản quyền nên app không tải"),
        (("private", "login", "log in", "sign in", "cookies"), "Video riêng tư hoặc trang bắt đăng nhập, app chỉ tải video công khai"),
        (("unsupported url",), "Trang này chưa được hỗ trợ, hoặc link không trỏ thẳng vào video"),
        (("unavailable", "removed", "not available", "404"), "Video đã bị xoá hoặc không xem được ở Việt Nam"),
        (("no space",), "iPhone hết dung lượng"),
        (("getaddrinfo", "nodename", "timed out", "connection", "resolve", "network"), "Mất mạng giữa chừng, bấm Tải lại để tải tiếp"),
        (("429", "rate-limit", "rate limit"), "Trang đang chặn vì tải nhiều quá, đợi một lúc"),
        (("403", "extract", "requested format"), "Trang vừa đổi cách phát video. Bấm Cập nhật bộ tải rồi thử lại"),
    ):
        if any(x in t for x in dau):
            return cau
    return s.replace("ERROR: ", "").strip().split("\n")[0][:200] or "Tải không xong, thử lại"


# ---------- Lệnh của a-Shell, chỉ chạy ở luồng chính ----------

def lenh(*a):
    try:
        return subprocess.run(list(a), capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None


def chay_nhanh():
    while True:
        try:
            a, tra, co = nhanh.get_nowait()
        except queue.Empty:
            return
        tra.append(lenh(*a))
        co.set()


def nho_chinh(*a):
    """Luồng phụ nhờ luồng chính chạy một lệnh rồi đợi kết quả."""
    tra, co = [], threading.Event()
    nhanh.put((a, tra, co))
    if not co.wait(25) or tra[0] is None or tra[0].returncode:
        raise ValueError("a-Shell chưa mở được, đợi vài giây rồi bấm lại")
    return tra[0].stdout or ""


def cai_bo_tai():
    ok = lenh_dai("pip", "install", "-U", *GOI)
    importlib.invalidate_caches()
    site.addsitedir(site.getusersitepackages())
    return ok


def lenh_dai(*a):
    try:
        return subprocess.run(list(a)).returncode == 0
    except OSError:
        return False


# ---------- Trang giao diện ----------

def lay(i):
    for v in viec:
        if v["id"] == i:
            return v
    raise ValueError("Không thấy video này nữa")


def xem(n, tim):
    tim = tim.strip().lower()
    with khoa:
        dang = [v for v in viec if v["tt"] != "xong"]
        xong = [v for v in viec if v["tt"] == "xong" and tim in (v["ten"] + " " + v["link"]).lower()]
        xong.sort(key=lambda v: -v["xong"])
        ra = [dict(v, con=os.path.exists(duong_file(v))) for v in xong[:n]]
        return {"viec": [dict(v) for v in dang], "xong": ra, "tong": len(xong), "may": dict(may), "nang": nang()}


def nang():
    try:
        return sum(f.stat().st_size for f in os.scandir(THU_MUC) if f.is_file())
    except OSError:
        return 0


def xu_ly(ten, b):
    i = b.get("id", "")
    if ten == "tai":
        return them(str(b.get("link", "")), b.get("kieu"))
    if ten == "dan":
        return nho_chinh("pbpaste")
    if ten in ("luu", "mo"):
        f = duong_file(lay(i))
        if not os.path.exists(f):
            raise ValueError("File này đã xoá khỏi app")
        nho_chinh("open" if ten == "luu" else "view", f)
        return True
    if ten == "capnhat":
        if may["dang"]:
            raise ValueError("Đang cập nhật rồi")
        may.update(dang=True, bao="")
        hang.put("capnhat")
        return True
    if ten == "tat":
        tat.set()
        return True
    with khoa:
        if ten == "don":
            viec[:] = [v for v in viec if v["tt"] in DANG or v["tt"] == "xong"]
        else:
            v = lay(i)
            if ten == "tailai" and v["tt"] in ("trung", "loi", "huy"):
                v.update(buoc=v["buoc"] or v["tt"] == "trung", tt="cho", pt=0, loi="", trung=None)
                hang.put(v)
            elif ten == "huy" and v["tt"] in DANG:
                v["tt"] = "huy"
            elif ten == "xoafile" and v["tt"] == "xong":
                if os.path.exists(duong_file(v)):
                    os.remove(duong_file(v))
            elif ten == "xoadong" and v["tt"] not in DANG:
                viec.remove(v)
            else:
                raise ValueError("Việc này không làm được lúc này")
        luu()
    return True


class Trang(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def gui(self, ma, kieu, than):
        try:
            self.send_response(ma)
            self.send_header("Content-Type", kieu + "; charset=utf-8")
            self.send_header("Content-Length", str(len(than)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(than)
        except (BrokenPipeError, ConnectionResetError):
            pass  # a-Shell hay bỏ dở yêu cầu khi chuyển app

    def lam(self, than):
        u = urllib.parse.urlsplit(self.path)
        if self.headers.get("Host") != "127.0.0.1:%d" % CONG:  # chặn trang web lạ trỏ vào app
            return self.gui(403, "text/plain", b"")
        if u.path == "/" and than is None:
            return self.gui(200, "text/html", HTML.replace("__MA__", MA).encode())
        if not secrets.compare_digest(self.headers.get("X-Ma", ""), MA):
            return self.gui(403, "text/plain", b"")
        try:
            if u.path == "/a/xem":
                q = dict(urllib.parse.parse_qsl(u.query))
                ra = xem(max(0, int(q.get("n", 30))), q.get("tim", ""))
            else:
                ra = xu_ly(u.path[3:], json.loads(than or b"{}"))
            self.gui(200, "application/json", json.dumps(ra, ensure_ascii=False).encode())
        except Exception as e:
            self.gui(400, "application/json", json.dumps({"loi": str(e)}, ensure_ascii=False).encode())

    def do_GET(self):
        self.lam(None)

    def do_POST(self):
        self.lam(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 18)))


class May(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, *a):
        pass


def nghe():
    s = May(("127.0.0.1", CONG), Trang)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
    return s


def con_song():
    try:
        socket.create_connection(("127.0.0.1", CONG), 2).close()
        return True
    except OSError:
        return False


def canh(s):
    """iPhone dừng a-Shell khi bạn sang app khác và có thể ngắt trang. Quay lại thì mở lại trang."""
    truoc = time.time()
    while not tat.is_set():
        time.sleep(1)
        gio, cach = time.time(), time.time() - truoc
        truoc = gio
        if cach > 4 and not con_song():
            try:
                s.server_close()
                s = nghe()
            except OSError:
                pass


def tu_cai():
    """Chép file này thành lệnh `tai`, lần sau chỉ cần gõ tai."""
    if os.environ.get("TERM_PROGRAM") != "a-Shell":
        return
    dich = os.path.join(TAI_LIEU, "bin", "tai")
    if os.path.realpath(__file__) != os.path.realpath(dich):
        os.makedirs(os.path.dirname(dich), exist_ok=True)
        shutil.copyfile(__file__, dich)
        os.chmod(dich, 0o755)


def chinh():
    os.makedirs(THU_MUC, exist_ok=True)
    if con_song():
        lenh("internalbrowser", TRANG)
        return print("Tải Video đang mở sẵn rồi.")
    tu_cai()
    try:
        importlib.import_module("yt_dlp")
    except ImportError:
        print("Lần đầu mở: đang cài bộ tải, khoảng một hai phút, đừng thoát app.\n")
        cai_bo_tai()
        try:
            importlib.import_module("yt_dlp")
        except ImportError:
            return print("\nChưa cài xong. Kiểm tra mạng, gõ dòng dưới rồi gõ lại: tai\n\npip install -U " + " ".join(GOI))
    doc()
    threading.Thread(target=canh, args=(nghe(),), daemon=True).start()
    print("Tải Video đang chạy. Giữ a-Shell trên màn hình khi đang tải.\n"
          "Mở lại trang: " + TRANG + "\nMuốn tắt: bấm Tắt app trên trang.")
    lenh("internalbrowser", TRANG)
    try:
        while not tat.is_set():
            chay_nhanh()
            try:
                v = hang.get(timeout=0.2)
            except queue.Empty:
                continue
            if v == "capnhat":
                ok = cai_bo_tai()
                may.update(dang=False, bao="Cập nhật xong. Bấm Tắt app rồi gõ lại: tai" if ok
                           else "Cập nhật chưa được, kiểm tra mạng rồi thử lại")
            else:
                tai(v)
    except KeyboardInterrupt:
        tat.set()
    luu()
    print("Đã tắt. Muốn mở lại thì gõ: tai")


HTML = r"""<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>Tải Video</title>
<style>
:root{color-scheme:light dark;--nen:#ffe14d;--chu:#1b1700;--giay:#fffdf0;--mo:#5f5310;--vien:#d1b41c;--nhan:#1b1700;--tren:#ffe14d;--loi:#a31515}
@media(prefers-color-scheme:dark){:root{--nen:#1d1900;--chu:#fff6c2;--giay:#2d2700;--mo:#cbbd76;--vien:#574b0c;--nhan:#ffe14d;--tren:#1b1700;--loi:#ff9a8a}}
*{box-sizing:border-box;min-width:0;-webkit-tap-highlight-color:transparent}[hidden]{display:none!important}
body{margin:0;background:var(--nen);color:var(--chu);font:17px/1.45 -apple-system,system-ui,sans-serif;-webkit-text-size-adjust:100%}
main{max-width:620px;margin:auto;display:grid;gap:16px;padding:calc(18px + env(safe-area-inset-top)) calc(16px + env(safe-area-inset-right)) calc(90px + env(safe-area-inset-bottom)) calc(16px + env(safe-area-inset-left))}
h1{font-size:34px;line-height:1.05;margin:0}h2{font-size:22px;margin:8px 0 0}h3{font-size:16px;margin:8px 0 0}p{margin:0}
button,select,textarea,input{font:600 17px/1.3 -apple-system,system-ui,sans-serif;color:inherit;border:1.5px solid var(--vien);border-radius:12px;min-height:48px;padding:11px 14px;background:var(--giay);margin:0;-webkit-appearance:none;appearance:none}
textarea,input{width:100%;font-weight:400}textarea{min-height:96px;resize:vertical}select{width:100%}
button.chinh{background:var(--nhan);color:var(--tren);border-color:var(--nhan)}button:disabled{opacity:.5}:focus-visible{outline:3px solid var(--chu);outline-offset:2px}
label{display:grid;gap:6px;font-weight:600}.hang{display:flex;gap:8px;flex-wrap:wrap}.hang>*{flex:1 1 auto}.nho{font-size:15px;color:var(--mo)}
#bao{position:sticky;top:calc(8px + env(safe-area-inset-top));z-index:2;padding:12px 14px;border-radius:12px;background:var(--nhan);color:var(--tren);font-weight:600}
.the{background:var(--giay);border-radius:14px;padding:14px;display:grid;gap:10px;overflow-wrap:anywhere}.trung{border:2px solid var(--nhan)}section,#ds,#ls{display:grid;gap:10px}
.thanh{height:10px;border-radius:5px;background:var(--vien);overflow:hidden}.thanh i{display:block;height:100%;background:var(--nhan)}.loi{color:var(--loi);font-weight:600}
</style></head><body><main>
<h1>Tải Video</h1><div id="bao" role="status" hidden></div>
<label for="link">Dán link video, mỗi link một dòng<textarea id="link" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://vt.tiktok.com/…"></textarea></label>
<div class="hang"><button id="dan">Dán link vừa chép</button><button id="xoachu">Xoá ô</button></div>
<label for="kieu">Chất lượng<select id="kieu"><option value="net">Nét nhất</option><option value="720">Tối đa 720p, nhẹ máy</option><option value="tieng">Chỉ lấy tiếng</option></select></label>
<button class="chinh" id="tai">Tải về iPhone</button>
<p class="nho">Giữ a-Shell trên màn hình khi đang tải, sang app khác là iPhone tạm dừng. Chỉ tải video của bạn hoặc video bạn được phép dùng.</p>
<section id="dang" hidden><h2>Đang tải</h2><div id="ds"></div><button id="don">Dọn mục lỗi, huỷ, trùng</button></section>
<section><h2>Lịch sử tải</h2><label for="tim" id="otim">Tìm trong lịch sử<input id="tim" type="search" placeholder="Tên video hoặc link"></label>
<div id="ls"></div><button id="them" hidden>Xem thêm</button></section>
<section><p class="nho" id="nang"></p><div class="hang"><button id="capnhat">Cập nhật bộ tải</button><button id="tat">Tắt app</button></div></section>
</main><script>{
const $=i=>document.getElementById(i),MA='__MA__';let cu='',hen,henBao,n=30,mo='';
const tao=(t,c,l)=>{const e=document.createElement(t);if(c!=null)e.textContent=c;if(l)e.className=l;return e};
const bao=t=>{$('bao').textContent=t;$('bao').hidden=!t;clearTimeout(henBao);if(t)henBao=setTimeout(()=>$('bao').hidden=true,8000)};
const nho=(k,v)=>{try{if(v===undefined)return localStorage.getItem(k)||'';localStorage.setItem(k,v)}catch{return''}};
async function goi(d,t){let r;try{r=await fetch('/a/'+d,{method:t?'POST':'GET',headers:{'X-Ma':MA},body:t&&JSON.stringify(t)})}catch{throw Error('App đã dừng. Về màn hình chữ của a-Shell, gõ: tai')}
  if(r.status===403){location.reload();throw Error('Đang mở lại trang')}const j=await r.json();if(!r.ok)throw Error(j.loi);return j}
const nut=(id,lam)=>$(id).onclick=async()=>{$(id).disabled=true;try{await lam()}catch(e){bao(e.message)}finally{$(id).disabled=false;ve()}};
const so=x=>String(x).padStart(2,'0'),gio=s=>{const d=new Date(s*1000);return so(d.getHours())+':'+so(d.getMinutes())},
ngay=s=>{const d=new Date(s*1000),x=so(d.getDate())+'/'+so(d.getMonth()+1)+'/'+d.getFullYear(),h=new Date(),q=new Date();q.setDate(q.getDate()-1);return(d.toDateString()===h.toDateString()?'Hôm nay, ':d.toDateString()===q.toDateString()?'Hôm qua, ':'')+x},
mb=b=>(b/1048576).toLocaleString('vi',{maximumFractionDigits:1})+' MB';
const TT={cho:'Đang chờ',tai:'Đang tải',ghep:'Đang ghép hình và tiếng',loi:'Lỗi',huy:'Đã huỷ'},KIEU={net:'Nét nhất','720':'720p',tieng:'Tiếng'};
function the(v){
  const d=tao('div',null,'the'),h=tao('div',null,'hang');d.append(tao('b',v.ten||(v.trung&&v.trung.ten)||v.link));
  const b=(c,lam,l)=>{const x=tao('button',c,l);x.onclick=async()=>{x.disabled=true;try{await lam()}catch(e){bao(e.message)}x.disabled=false;ve()};h.append(x)};
  if(v.tt==='xong'){
    d.append(tao('span',[gio(v.xong),KIEU[v.kieu],mb(v.co),v.con?'':'đã xoá file'].filter(Boolean).join(', '),'nho'));
    if(mo===v.id){if(v.con)b('Xoá file, giữ lịch sử',()=>{mo='';return goi('xoafile',{id:v.id})});
      b('Xoá khỏi lịch sử',async()=>{mo='';if(v.con)await goi('xoafile',{id:v.id});await goi('xoadong',{id:v.id})});b('Thôi',async()=>{mo='';cu=''})}
    else{if(v.con){b(v.kieu==='tieng'?'Chia sẻ':'Lưu vào Ảnh',()=>goi('luu',{id:v.id}),'chinh');b('Xem',()=>goi('mo',{id:v.id}))}
      else b('Tải lại',()=>goi('tai',{link:v.link,kieu:v.kieu}));b('Xoá',async()=>{mo=v.id;cu=''})}
  }else if(v.tt==='trung'){
    d.classList.add('trung');d.append(tao('b','Trùng: video này đã tải lúc '+gio(v.trung.luc)+' '+ngay(v.trung.luc).replace('Hôm','hôm')),tao('span',v.trung.con?'File cũ vẫn còn trong app.':'File cũ đã xoá khỏi app.','nho'));
    b('Vẫn tải lại',()=>goi('tailai',{id:v.id}));if(v.trung.con)b('Xem file cũ',()=>goi('mo',{id:v.trung.id}));b('Bỏ qua',()=>goi('xoadong',{id:v.id}))
  }else{
    if(v.tt==='tai'||v.tt==='ghep'){const t=tao('div',null,'thanh'),i=tao('i');i.style.width=(v.tt==='ghep'?100:v.pt)+'%';t.append(i);d.append(t)}
    d.append(tao('span',TT[v.tt]+(v.tt==='tai'?' '+Math.round(v.pt)+'%'+(v.tocdo?', '+v.tocdo:''):'')+(v.loi?': '+v.loi:''),v.tt==='loi'?'loi':'nho'));
    if(v.tt==='loi'||v.tt==='huy'){b('Tải lại',()=>goi('tailai',{id:v.id}));b('Bỏ qua',()=>goi('xoadong',{id:v.id}))}else b('Huỷ',()=>goi('huy',{id:v.id}))}
  d.append(h);return d}
async function ve(){clearTimeout(hen);try{
  const s=await goi('xem?n='+n+'&tim='+encodeURIComponent($('tim').value)),c=JSON.stringify(s)+mo;
  if(c!==cu){cu=c;$('dang').hidden=!s.viec.length;$('ds').replaceChildren(...s.viec.map(the));
    const l=[];let nc='';for(const v of s.xong){const x=ngay(v.xong);if(x!==nc)l.push(tao('h3',nc=x));l.push(the(v))}
    $('ls').replaceChildren(...(l.length?l:[tao('p',$('tim').value?'Không có video nào khớp.':'Chưa tải video nào.','nho')]));
    $('otim').hidden=!s.tong&&!$('tim').value;$('them').hidden=s.tong<=s.xong.length;$('nang').textContent='Video trong app đang chiếm '+mb(s.nang)+'. Lưu vào Ảnh rồi thì xoá file cho nhẹ máy, lịch sử vẫn giữ.';
    $('capnhat').disabled=s.may.dang;$('capnhat').textContent=s.may.dang?'Đang cập nhật…':'Cập nhật bộ tải';if(s.may.bao&&s.may.bao!==nho('bao')){nho('bao',s.may.bao);bao(s.may.bao)}if(s.may.dang)nho('bao','')}
  hen=setTimeout(ve,s.may.dang||s.viec.some(v=>['cho','tai','ghep'].includes(v.tt))?900:4000)
}catch(e){bao(e.message);hen=setTimeout(ve,3000)}}
$('link').value=nho('link');$('link').oninput=()=>nho('link',$('link').value);
nut('dan',async()=>{const t=(await goi('dan',{})).match(/https?:\/\/\S+/g);if(!t)throw Error('Chưa chép link nào. Vào TikTok bấm Chia sẻ, Sao chép liên kết.');$('link').value=($('link').value.trim()+'\n'+t.join('\n')).trim();nho('link',$('link').value)});
$('xoachu').onclick=()=>{$('link').value='';nho('link','')};
nut('tai',async()=>{const r=await goi('tai',{link:$('link').value,kieu:$('kieu').value});$('link').value='';nho('link','');bao(r.trung?'Có '+r.trung+' video trùng, xem bên dưới':'Đã nhận '+r.dem+' link')});
nut('don',()=>goi('don',{}));nut('capnhat',()=>goi('capnhat',{}));$('tim').oninput=ve;$('them').onclick=()=>{n+=30;ve()};
$('tat').onclick=async()=>{try{await goi('tat',{})}catch{}clearTimeout(hen);document.body.replaceChildren(tao('main','App đã tắt. Muốn mở lại thì về màn hình chữ của a-Shell, gõ: tai'))};
ve()}</script></body></html>
"""

if __name__ == "__main__":
    chinh()
