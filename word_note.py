# -*- coding: utf-8 -*-
"""
划词生词本 v1.0
------------------------------------------------------------
用法：用鼠标选中一个英文单词 -> 按 Ctrl+C 复制
      -> 右下角自动弹出翻译窗，同时把这次查询记进本地数据库

记录内容：单词、音标、释义、查过几次、第一次/最后一次查询时间
数据文件：本目录下 words.db（SQLite，可用任何 SQLite 工具打开）

依赖：只用 Python 标准库，不需要 pip install 任何东西
"""

import os
import re
import sys
import json
import time
import ctypes
import sqlite3
import logging
import threading
import urllib.request
import urllib.parse
from ctypes import wintypes
from datetime import datetime

import tkinter as tk
from tkinter import ttk

# ---------------------------------------------------------------
# 路径与日志
# ---------------------------------------------------------------
APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
DB_PATH = os.path.join(APP_DIR, "words.db")
LOG_PATH = os.path.join(APP_DIR, "word_note.log")
SHOW_FLAG = os.path.join(APP_DIR, "show.flag")

logging.basicConfig(
    filename=LOG_PATH,
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    encoding="utf-8",
)
log = logging.getLogger("wordnote")

# pythonw 启动时没有控制台，stdout 是 None，避免任何 print 报错
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# ---------------------------------------------------------------
# 基础配置
# ---------------------------------------------------------------
POLL_INTERVAL = 0.35      # 剪贴板轮询间隔（秒）
POPUP_WIDTH = 420         # 弹窗宽度
POPUP_LIFETIME = 9        # 弹窗自动关闭秒数
MAX_TEXT_LEN = 40         # 超过这个长度不认为是单词
MAX_WORD_COUNT = 3        # 超过这个词数不认为是单词
HTTP_TIMEOUT = 6          # 网络超时

# ---------------------------------------------------------------
# Windows API：读剪贴板
# 关键点：用 GetClipboardSequenceNumber 判断"又复制了一次"
# 这样同一个词连续复制两遍也能各自计数（内容相同但序号变了）
# ---------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

CF_UNICODETEXT = 13

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.GetClipboardSequenceNumber.argtypes = []
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
kernel32.GlobalUnlock.restype = wintypes.BOOL


def clipboard_sequence():
    """剪贴板序号，每复制一次就加 1，即使内容完全一样。"""
    return user32.GetClipboardSequenceNumber()


def read_clipboard_text():
    """读取剪贴板里的纯文本，读不到返回 None。"""
    if not user32.OpenClipboard(None):
        return None
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.c_wchar_p(ptr).value
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception as exc:
        log.warning("读剪贴板失败: %s", exc)
        return None
    finally:
        user32.CloseClipboard()


# ---------------------------------------------------------------
# 判断剪贴板里是不是"一个要查的英文单词/短语"
# ---------------------------------------------------------------
WORD_RE = re.compile(r"^[A-Za-z][A-Za-z'\- ]*$")


def normalize_word(text):
    """清洗并判断，返回规范化的词；不像单词就返回 None。"""
    if not text:
        return None
    word = text.strip().strip("\u200b").strip()
    word = re.sub(r"\s+", " ", word)          # 多个空格压成一个
    if not word or len(word) > MAX_TEXT_LEN:
        return None
    if not WORD_RE.match(word):
        return None
    if len(word.split(" ")) > MAX_WORD_COUNT:
        return None
    if len(word.replace(" ", "")) < 2:
        return None
    return word


# ---------------------------------------------------------------
# 翻译：有道词典两个公开接口，主 + 兜底
# ---------------------------------------------------------------
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " \
     "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"


def _http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def lookup(word):
    """
    返回 dict: word / phonetic / meaning / ok
    ok=False 表示没拿到释义（网络或接口问题），但依然会被记录
    """
    result = {"word": word, "phonetic": "", "meaning": "", "ok": False}
    q = urllib.parse.quote(word)

    # 第一路：完整词典，能拿音标 + 多义项
    try:
        data = _http_json("https://dict.youdao.com/jsonapi?q=" + q)
        ec = data.get("ec")
        if ec and ec.get("word"):
            item = ec["word"][0]
            result["phonetic"] = item.get("usphone") or item.get("ukphone") or ""
            parts = []
            for block in item.get("trs", []):
                for tr in block.get("tr", []):
                    cur = ""
                    for seg in tr.get("l", {}).get("i", []):
                        seg = (seg or "").strip()
                        if not seg:
                            continue
                        if re.fullmatch(r"[a-z]{1,6}\.", seg):
                            # 词性单独成项，另起一行
                            if cur.strip():
                                parts.append(cur.strip())
                            cur = seg + " "
                        else:
                            cur += seg
                    if cur.strip():
                        parts.append(cur.strip())
            parts = [p for i, p in enumerate(parts) if p not in parts[:i]]
            if parts:
                result["meaning"] = "\n".join(parts)
                result["ok"] = True
    except Exception as exc:
        log.warning("jsonapi 失败 %s: %s", word, exc)

    # 第二路：简明释义兜底
    if not result["meaning"]:
        try:
            data = _http_json(
                "https://dict.youdao.com/suggest?num=1&ver=3.0&doctype=json"
                "&cache=false&le=en&q=" + q
            )
            entries = (data.get("data") or {}).get("entries") or []
            if entries:
                explain = entries[0].get("explain") or ""
                if explain:
                    result["meaning"] = explain
                    result["ok"] = True
        except Exception as exc:
            log.warning("suggest 失败 %s: %s", word, exc)

    return result


# ---------------------------------------------------------------
# 数据库
# ---------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS words (
    word       TEXT PRIMARY KEY,
    phonetic   TEXT,
    meaning    TEXT,
    count      INTEGER NOT NULL DEFAULT 1,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'learning'
);
"""


def db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.execute(SCHEMA)
    conn.commit()
    return conn


def record_query(word, phonetic, meaning):
    """记一次查询，返回累计查询次数。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT count FROM words WHERE word = ?", (word,)
        ).fetchone()
        if row:
            count = row[0] + 1
            conn.execute(
                "UPDATE words SET count=?, last_seen=?, "
                "phonetic=CASE WHEN ?<>'' THEN ? ELSE phonetic END, "
                "meaning=CASE WHEN ?<>'' THEN ? ELSE meaning END "
                "WHERE word=?",
                (count, now, phonetic, phonetic, meaning, meaning, word),
            )
        else:
            count = 1
            conn.execute(
                "INSERT INTO words(word, phonetic, meaning, count, "
                "first_seen, last_seen, status) VALUES(?,?,?,?,?,?,'learning')",
                (word, phonetic, meaning, count, now, now),
            )
        conn.commit()
        return count
    finally:
        conn.close()


def set_status(word, status):
    conn = db_connect()
    try:
        conn.execute("UPDATE words SET status=? WHERE word=?", (status, word))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------
# 翻译结果弹窗
# ---------------------------------------------------------------
class Popup:
    def __init__(self, master, on_open_book=None):
        self.master = master
        self.on_open_book = on_open_book
        self.win = None
        self.hover = False
        self.deadline = 0.0
        self.word = ""

    def show(self, info, count):
        self.close()
        self.word = info["word"]
        self.hover = False
        self.deadline = time.time() + POPUP_LIFETIME

        win = tk.Toplevel(self.master)
        self.win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="#2b3445")

        body = tk.Frame(win, bg="#1f2837", padx=18, pady=14)
        body.pack(fill="both", expand=True, padx=2, pady=2)

        # 单词 + 音标
        head = tk.Frame(body, bg="#1f2837")
        head.pack(fill="x")
        tk.Label(
            head, text=info["word"], bg="#1f2837", fg="#ffffff",
            font=("Segoe UI", 15, "bold"), anchor="w",
        ).pack(side="left")
        if info["phonetic"]:
            tk.Label(
                head, text=" /" + info["phonetic"] + "/", bg="#1f2837",
                fg="#7fa8d4", font=("Segoe UI", 10), anchor="w",
            ).pack(side="left", pady=(4, 0))

        # 释义
        meaning = info["meaning"] or "（没拿到释义，检查网络）"
        tk.Label(
            body, text=meaning, bg="#1f2837", fg="#dfe6f0",
            font=("Microsoft YaHei", 10), justify="left", anchor="w",
            wraplength=POPUP_WIDTH - 44,
        ).pack(fill="x", pady=(8, 0))

        # 底部：次数 + 按钮
        foot = tk.Frame(body, bg="#1f2837")
        foot.pack(fill="x", pady=(12, 0))

        hint = ""
        if count > 0:
            hint = "第 %d 次查询" % count
            if count >= 3:
                hint += "  · 老面孔了"
        tk.Label(
            foot, text=hint, bg="#1f2837", fg="#8b98ab",
            font=("Microsoft YaHei", 9),
        ).pack(side="left")

        btn_close = tk.Label(
            foot, text="关闭", bg="#2b3445", fg="#c9d3e0",
            font=("Microsoft YaHei", 9), padx=10, pady=3, cursor="hand2",
        )
        btn_close.pack(side="right")
        btn_close.bind("<Button-1>", lambda e: self.close())

        if count > 0:
            btn_known = tk.Label(
                foot, text="已掌握", bg="#33506b", fg="#c9d3e0",
                font=("Microsoft YaHei", 9), padx=10, pady=3, cursor="hand2",
            )
            btn_known.pack(side="right", padx=(0, 6))
            btn_known.bind("<Button-1>", lambda e: self._mark_known())

        btn_book = tk.Label(
            foot, text="生词本", bg="#2b3445", fg="#9fc3e8",
            font=("Microsoft YaHei", 9), padx=10, pady=3, cursor="hand2",
        )
        btn_book.pack(side="right", padx=(0, 6))
        btn_book.bind("<Button-1>", lambda e: self._open_book())

        for widget in (win, body, head):
            widget.bind("<Enter>", lambda e: self._set_hover(True))
            widget.bind("<Leave>", lambda e: self._set_hover(False))
        win.bind("<Escape>", lambda e: self.close())

        # 定位到屏幕右下角（先放屏幕外量真实高度，再摆回来）
        win.geometry("%dx1+-20000+-20000" % POPUP_WIDTH)
        win.update_idletasks()
        height = max(win.winfo_reqheight(), body.winfo_reqheight() + 8)
        screen_w = win.winfo_screenwidth()
        screen_h = win.winfo_screenheight()
        x = screen_w - POPUP_WIDTH - 24
        y = max(10, screen_h - height - 80)
        win.geometry("%dx%d+%d+%d" % (POPUP_WIDTH, height, x, y))

        self._tick()

    def _set_hover(self, flag):
        self.hover = flag
        if flag:
            self.deadline = time.time() + 3   # 鼠标在上面就延后关闭

    def _tick(self):
        if not self.win:
            return
        if time.time() >= self.deadline:
            self.close()
            return
        self.win.after(400, self._tick)

    def _mark_known(self):
        if self.word:
            set_status(self.word, "known")
            log.info("标记已掌握: %s", self.word)
        self.close()

    def _open_book(self):
        self.close()
        if self.on_open_book:
            self.on_open_book()

    def close(self):
        if self.win:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None


# ---------------------------------------------------------------
# 主窗口：生词本列表
# ---------------------------------------------------------------
class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("生词本 · 划词记录")
        self.root.geometry("880x520")
        self.root.configure(bg="#f5f6f8")

        self.popup = Popup(self.root, on_open_book=self.show_main)
        self._last_seq = clipboard_sequence()
        self._stop = False

        self._build_ui()
        self.refresh()

        # 常驻后台：启动后不显示窗口，需要时从弹窗里点"生词本"打开
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)
        self.root.withdraw()
        self.root.after(600, self._hello)

        threading.Thread(target=self._watcher, daemon=True).start()

    def _hello(self):
        """启动提示：让用户知道程序已经在跑了。"""
        self.popup.show(
            {"word": "生词本已启动",
             "phonetic": "",
             "meaning": "选中英文单词后按 Ctrl+C，右下角会自动显示释义，"
                        "并记录你查过几次。"},
            0,
        )

    def show_main(self):
        try:
            self.refresh()
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(400,
                            lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
            log.info("显示生词本窗口")
        except Exception as exc:
            log.exception("显示窗口失败: %s", exc)

    # ---------- UI ----------
    def _build_ui(self):
        bar = tk.Frame(self.root, bg="#f5f6f8", padx=14, pady=10)
        bar.pack(fill="x")

        tk.Label(
            bar, text="复制英文单词即自动记录", bg="#f5f6f8",
            fg="#5b6472", font=("Microsoft YaHei", 10),
        ).pack(side="left")

        tk.Button(bar, text="退出程序", command=self.quit,
                  font=("Microsoft YaHei", 9)).pack(side="right")

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.refresh())
        entry = tk.Entry(bar, textvariable=self.search_var, width=22,
                         font=("Microsoft YaHei", 9))
        entry.pack(side="right", padx=(0, 10))
        tk.Label(bar, text="搜索", bg="#f5f6f8", fg="#5b6472",
                 font=("Microsoft YaHei", 9)).pack(side="right", padx=(0, 4))

        self.status_var = tk.StringVar(value="全部")
        combo = ttk.Combobox(bar, textvariable=self.status_var, width=8,
                             state="readonly",
                             values=["全部", "学习中", "已掌握"])
        combo.pack(side="right", padx=(0, 10))
        combo.bind("<<ComboboxSelected>>", lambda e: self.refresh())

        style = ttk.Style()
        style.configure("Treeview", font=("Microsoft YaHei", 9), rowheight=26)
        style.configure("Treeview.Heading", font=("Microsoft YaHei", 9, "bold"))

        wrap = tk.Frame(self.root, bg="#f5f6f8", padx=14)
        wrap.pack(fill="both", expand=True, pady=(0, 12))

        cols = ("word", "phonetic", "meaning", "count", "last", "status")
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings")
        heads = {
            "word": ("单词", 120),
            "phonetic": ("音标", 120),
            "meaning": ("释义", 290),
            "count": ("查询次数", 70),
            "last": ("最后一次查询", 130),
            "status": ("状态", 70),
        }
        for key, (title, width) in heads.items():
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width,
                             anchor="center" if key != "meaning" else "w")

        bar_y = ttk.Scrollbar(wrap, orient="vertical",
                              command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar_y.set)
        self.tree.pack(side="left", fill="both", expand=True)
        bar_y.pack(side="right", fill="y")

        self.tree.bind("<Double-1>", self._toggle_status)

        self.summary = tk.Label(
            self.root, text="", bg="#f5f6f8", fg="#8b98ab",
            font=("Microsoft YaHei", 9), anchor="w", padx=14, pady=6,
        )
        self.summary.pack(fill="x")

        tk.Label(
            self.root,
            text="关掉这个窗口不会退出程序，程序仍在后台记录；"
                 "再双击一次快捷方式可以重新打开。要彻底退出请点右上角『退出程序』。",
            bg="#f5f6f8", fg="#a8b0bd", font=("Microsoft YaHei", 8),
            anchor="w", padx=14, pady=4,
        ).pack(fill="x", pady=(0, 8))

    def refresh(self):
        keyword = self.search_var.get().strip().lower()
        status = self.status_var.get()

        sql = ("SELECT word, phonetic, meaning, count, last_seen, status "
               "FROM words WHERE 1=1")
        args = []
        if keyword:
            sql += " AND (lower(word) LIKE ? OR lower(meaning) LIKE ?)"
            args += ["%" + keyword + "%", "%" + keyword + "%"]
        if status == "学习中":
            sql += " AND status = 'learning'"
        elif status == "已掌握":
            sql += " AND status = 'known'"
        sql += " ORDER BY count DESC, last_seen DESC"

        conn = db_connect()
        try:
            rows = conn.execute(sql, args).fetchall()
            total_all = conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
            stuck = conn.execute(
                "SELECT COUNT(*) FROM words WHERE count >= 3").fetchone()[0]
        finally:
            conn.close()

        self.tree.delete(*self.tree.get_children())
        for word, phonetic, meaning, count, last_seen, st in rows:
            meaning_short = (meaning or "").replace("\n", "；")
            if len(meaning_short) > 60:
                meaning_short = meaning_short[:60] + "…"
            self.tree.insert("", "end", values=(
                word, phonetic or "", meaning_short, count, last_seen,
                "已掌握" if st == "known" else "学习中",
            ))

        self.summary.config(
            text="库内共 %d 个词 · 查过 3 次及以上 %d 个 · 当前筛选 %d 条"
                 % (total_all, stuck, len(rows))
        )

    def _toggle_status(self, event):
        item = self.tree.identify_row(event.y)
        if not item:
            return
        values = self.tree.item(item, "values")
        word = values[0]
        new_status = "learning" if values[5] == "已掌握" else "known"
        set_status(word, new_status)
        self.refresh()

    # ---------- 后台：盯剪贴板 ----------
    def _watcher(self):
        while not self._stop:
            time.sleep(POLL_INTERVAL)
            try:
                # 用户又双击了一次快捷方式 -> 处理中间层把它转成"唤出窗口"
                if os.path.exists(SHOW_FLAG):
                    try:
                        os.remove(SHOW_FLAG)
                    except OSError:
                        pass
                    self.root.after(0, self.show_main)
                    continue

                seq = clipboard_sequence()
                if seq == self._last_seq:
                    continue
                self._last_seq = seq

                word = normalize_word(read_clipboard_text())
                if not word:
                    continue

                log.info("捕获单词: %s", word)
                info = lookup(word)
                count = record_query(word, info["phonetic"], info["meaning"])
                self.root.after(0, self.popup.show, info, count)
                self.root.after(0, self.refresh)
            except Exception as exc:
                log.exception("轮询异常: %s", exc)

    def quit(self):
        self._stop = True
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


# ---------------------------------------------------------------
# 单实例锁：避免开两次重复记录
# ---------------------------------------------------------------
def already_running():
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL,
                                      wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW(None, False, "Local\\WordNote_SingleInstance")
    return ctypes.get_last_error() == 183   # ERROR_ALREADY_EXISTS


def main():
    try:
        _main()
    except Exception:
        log.exception("主程序异常退出")
        raise


def _main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    if already_running():
        # 已经有一个在跑了：让它把窗口弹出来，然后自己退出
        try:
            with open(SHOW_FLAG, "w", encoding="utf-8") as fp:
                fp.write("show")
        except OSError:
            pass
        log.info("已有实例在运行，已通知它显示窗口")
        return

    db_connect().close()
    log.info("启动，数据库: %s", DB_PATH)

    if "--test" in sys.argv:
        info = lookup("repository")
        n = record_query("repository", info["phonetic"], info["meaning"])
        log.info("自检结果: %s / %s / 第%d次",
                 info["word"], info["meaning"][:30], n)
        return

    App().run()


if __name__ == "__main__":
    main()
