# -*- coding: utf-8 -*-
"""
翻译小窗 v2
------------------------------------------------------------
一个一直待在最前面的小框：
  输入英文 -> 回车 -> 显示音标和释义 -> 记进 words.db

窗口可以拖动（拖标题条），可以收起（点 —），可以取消置顶（点 钉）
数据文件：同目录 words.db
"""

import os
import re
import sys
import json
import sqlite3
import threading
import urllib.request
import urllib.parse
from datetime import datetime

import tkinter as tk
from tkinter import ttk

# ===============================================================
# 路径
# ===============================================================
APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
DB_PATH = os.path.join(APP_DIR, "words.db")
CFG_PATH = os.path.join(APP_DIR, "window.json")

# ===============================================================
# 外观参数（想调大小改这里）
# ===============================================================
W = 460                 # 窗口宽
H = 268                 # 窗口展开时的高度
BAR_H = 34              # 标题条高度（收起后只剩这么高）

C_BG = "#1e2430"        # 主背景
C_BAR = "#28303f"       # 标题条背景
C_TEXT = "#e8eef7"      # 主要文字
C_DIM = "#8b98ab"       # 次要文字
C_ACCENT = "#5fa8dc"    # 强调色

F_TITLE = ("Microsoft YaHei", 9)
F_INPUT = ("Segoe UI", 13)
F_WORD = ("Segoe UI", 14, "bold")
F_PHON = ("Segoe UI", 10)
F_MEAN = ("Microsoft YaHei", 10)
F_SMALL = ("Microsoft YaHei", 8)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

WORD_PAT = re.compile(r"^[A-Za-z][A-Za-z'\- ]*$")


# ===============================================================
# 翻译：有道两个公开接口
# ===============================================================
def _http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=4) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def lookup(word):
    """返回 {word, phonetic, meaning, ok}"""
    out = {"word": word, "phonetic": "", "meaning": "", "ok": False}
    q = urllib.parse.quote(word)

    # 第一路：完整词典（带音标、多个义项）
    try:
        data = _http_json("https://dict.youdao.com/jsonapi?q=" + q)
        ec = data.get("ec")
        if ec and ec.get("word"):
            item = ec["word"][0]
            out["phonetic"] = item.get("usphone") or item.get("ukphone") or ""
            parts = []
            for block in item.get("trs", []):
                for tr in block.get("tr", []):
                    cur = ""
                    for seg in tr.get("l", {}).get("i", []):
                        seg = (seg or "").strip()
                        if not seg:
                            continue
                        # "n." / "vt." 这类词性单独成项，另起一行
                        if re.fullmatch(r"[a-z]{1,6}\.", seg):
                            if cur.strip():
                                parts.append(cur.strip())
                            cur = seg + " "
                        else:
                            cur += seg
                    if cur.strip():
                        parts.append(cur.strip())
            parts = [p for i, p in enumerate(parts) if p not in parts[:i]]
            # 有道有时把词性单独放在一个 tr 里，把它并进下一行
            merged = []
            for p in parts:
                if merged and re.fullmatch(r"[a-z]{1,6}\.", merged[-1]):
                    merged[-1] = merged[-1] + " " + p
                else:
                    merged.append(p)
            parts = merged
            if parts:
                out["meaning"] = "\n".join(parts)
                out["ok"] = True
    except Exception:
        pass

    # 第二路：简明释义兜底
    if not out["meaning"]:
        try:
            data = _http_json(
                "https://dict.youdao.com/suggest?num=1&ver=3.0&doctype=json"
                "&cache=false&le=en&q=" + q)
            entries = (data.get("data") or {}).get("entries") or []
            if entries and entries[0].get("explain"):
                out["meaning"] = entries[0]["explain"]
                out["ok"] = True
        except Exception:
            pass

    return out


# ===============================================================
# 数据库
# ===============================================================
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


def db():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.execute(SCHEMA)
    conn.commit()
    return conn


def record_query(word, phonetic, meaning):
    """记一次，返回累计次数"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = db()
    try:
        row = conn.execute("SELECT count FROM words WHERE word=?", (word,)).fetchone()
        if row:
            n = row[0] + 1
            conn.execute(
                "UPDATE words SET count=?, last_seen=?, "
                "phonetic=CASE WHEN ?<>'' THEN ? ELSE phonetic END, "
                "meaning=CASE WHEN ?<>'' THEN ? ELSE meaning END WHERE word=?",
                (n, now, phonetic, phonetic, meaning, meaning, word))
        else:
            n = 1
            conn.execute(
                "INSERT INTO words(word,phonetic,meaning,count,"
                "first_seen,last_seen,status) VALUES(?,?,?,?,?,?,'learning')",
                (word, phonetic, meaning, n, now, now))
        conn.commit()
        return n
    finally:
        conn.close()


def total_words():
    conn = db()
    try:
        return conn.execute("SELECT COUNT(*) FROM words").fetchone()[0]
    finally:
        conn.close()


# ===============================================================
# 生词本窗口
# ===============================================================
class Wordbook(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("生词本")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry("820x520+%d+%d" % ((sw - 820) // 2, max(0, (sh - 520) // 3)))
        self.configure(bg="#f5f6f8")
        self.attributes("-topmost", True)

        top = tk.Frame(self, bg="#f5f6f8", padx=12, pady=8)
        top.pack(fill="x")
        tk.Label(top, text="按查询次数从多到少", bg="#f5f6f8",
                 fg="#5b6472", font=F_SMALL).pack(side="left")

        self.key = tk.StringVar()
        self.key.trace_add("write", lambda *_: self.reload())
        tk.Entry(top, textvariable=self.key, width=20,
                 font=F_SMALL).pack(side="right")
        tk.Label(top, text="搜索", bg="#f5f6f8", fg="#5b6472",
                 font=F_SMALL).pack(side="right", padx=(0, 4))

        style = ttk.Style()
        style.configure("WB.Treeview", font=F_SMALL, rowheight=24)
        style.configure("WB.Treeview.Heading", font=("Microsoft YaHei", 9, "bold"))

        cols = ("word", "phonetic", "meaning", "count", "last")
        self.tree = ttk.Treeview(self, columns=cols, show="headings",
                                 style="WB.Treeview")
        cfg = {"word": ("单词", 120), "phonetic": ("音标", 120),
               "meaning": ("释义", 330), "count": ("次数", 60),
               "last": ("最后一次", 130)}
        for k, (t, w) in cfg.items():
            self.tree.heading(k, text=t)
            self.tree.column(k, width=w,
                             anchor="w" if k == "meaning" else "center")

        sb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=(12, 0), pady=(0, 12))
        sb.pack(side="right", fill="y", pady=(0, 12), padx=(0, 12))

        self.reload()

    def reload(self):
        kw = self.key.get().strip().lower()
        sql = "SELECT word,phonetic,meaning,count,last_seen FROM words"
        args = []
        if kw:
            sql += " WHERE lower(word) LIKE ? OR lower(meaning) LIKE ?"
            args = ["%" + kw + "%", "%" + kw + "%"]
        sql += " ORDER BY count DESC, last_seen DESC"
        conn = db()
        try:
            rows = conn.execute(sql, args).fetchall()
        finally:
            conn.close()

        self.tree.delete(*self.tree.get_children())
        for w, p, m, c, t in rows:
            m = (m or "").replace("\n", "；")
            if len(m) > 55:
                m = m[:55] + "…"
            self.tree.insert("", "end", values=(w, p or "", m, c, t))


# ===============================================================
# 主窗口：置顶小框
# ===============================================================
class Translator(tk.Tk):
    def __init__(self):
        super().__init__()

        self.overrideredirect(True)      # 去掉系统边框，自己画
        self.attributes("-topmost", True)
        self.configure(bg=C_BG)

        self.collapsed = False
        self.busy = False
        self._drag_x = 0
        self._drag_y = 0
        self._book = None

        self._build()
        self._place()
        self.reload_count()

        # 点窗口任何地方，光标都跳到输入框
        self.bind("<Button-1>", self._focus_entry, add="+")
        self._bind_focus(self)
        self.entry.focus_force()

    def _bind_focus(self, widget):
        for child in widget.winfo_children():
            if isinstance(child, tk.Toplevel):
                continue
            try:
                child.bind("<Button-1>", self._focus_entry, add="+")
            except Exception:
                pass
            self._bind_focus(child)

    def _focus_entry(self, event=None):
        self.entry.focus_set()

    # ---------------- 界面 ----------------
    def _build(self):
        # ---- 标题条 ----
        self.bar = tk.Frame(self, bg=C_BAR, height=BAR_H)
        self.bar.pack(fill="x")
        self.bar.pack_propagate(False)

        tk.Label(self.bar, text="  翻译", bg=C_BAR, fg=C_DIM,
                 font=F_TITLE).pack(side="left")

        btn_quit = tk.Label(self.bar, text="✕", bg=C_BAR, fg=C_DIM,
                            font=("Segoe UI", 10), padx=10, cursor="hand2")
        btn_quit.pack(side="right")
        btn_quit.bind("<Button-1>", lambda e: self.destroy())
        btn_quit.bind("<Enter>", lambda e: btn_quit.config(fg="#e06c75"))
        btn_quit.bind("<Leave>", lambda e: btn_quit.config(fg=C_DIM))

        self.btn_min = tk.Label(self.bar, text="—", bg=C_BAR, fg=C_DIM,
                                font=("Segoe UI", 10), padx=10, cursor="hand2")
        self.btn_min.pack(side="right")
        self.btn_min.bind("<Button-1>", lambda e: self.toggle_collapse())

        self.btn_pin = tk.Label(self.bar, text="钉", bg=C_BAR, fg=C_ACCENT,
                                font=F_TITLE, padx=8, cursor="hand2")
        self.btn_pin.pack(side="right")
        self.btn_pin.bind("<Button-1>", lambda e: self.toggle_pin())

        for w in (self.bar,) + tuple(self.bar.winfo_children()):
            w.bind("<Button-1>", self._start_drag, add="+")
            w.bind("<B1-Motion>", self._on_drag, add="+")

        # ---- 主体 ----
        self.body = tk.Frame(self, bg=C_BG)
        self.body.pack(fill="both", expand=True)

        # 输入框外面套一层浅色底，不然和背景同色看不见
        box = tk.Frame(self.body, bg="#2c3547",
                       highlightbackground="#3d4859", highlightthickness=1)
        box.pack(fill="x", padx=16, pady=(14, 10))

        self.entry = tk.Entry(
            box, bg="#2c3547", fg=C_TEXT, insertbackground=C_TEXT,
            relief="flat", font=F_INPUT, highlightthickness=0, bd=0)
        self.entry.pack(fill="x", padx=10, pady=8)
        self.entry.bind("<Return>", self.submit)
        self.entry.bind("<Escape>", lambda e: self.entry.delete(0, "end"))

        # 结果区
        self.res = tk.Frame(self.body, bg=C_BG)
        self.res.pack(fill="both", expand=True, padx=18, pady=(10, 0))

        self.lbl_word = tk.Label(self.res, text="", bg=C_BG, fg=C_TEXT,
                                 font=F_WORD, anchor="w", justify="left")
        self.lbl_word.pack(fill="x")

        self.lbl_phon = tk.Label(self.res, text="", bg=C_BG, fg=C_ACCENT,
                                 font=F_PHON, anchor="w", justify="left")
        self.lbl_phon.pack(fill="x")

        self.lbl_mean = tk.Label(self.res, text="输入英文，按回车翻译",
                                 bg=C_BG, fg="#5a6478",
                                 font=F_MEAN, anchor="w", justify="left",
                                 wraplength=W - 52)
        self.lbl_mean.pack(fill="x", pady=(6, 0))

        # 底部
        foot = tk.Frame(self.body, bg=C_BG)
        foot.pack(fill="x", padx=18, pady=(0, 10))

        self.lbl_count = tk.Label(foot, text="", bg=C_BG, fg=C_DIM,
                                  font=F_SMALL)
        self.lbl_count.pack(side="left")

        self.lbl_book = tk.Label(foot, text="生词本", bg=C_BG, fg="#6b8fc2",
                                 font=F_SMALL, cursor="hand2")
        self.lbl_book.pack(side="right")
        self.lbl_book.bind("<Button-1>", lambda e: self.open_book())

    # ---------------- 窗口位置与拖动 ----------------
    def _cfg_file(self):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as fp:
                return json.load(fp)
        except Exception:
            return {}

    def _clamp(self, x, y):
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = max(0, min(int(x), sw - W))
        y = max(0, min(int(y), sh - BAR_H - 60))
        return x, y

    def _place(self):
        cfg = self._cfg_file()
        x = cfg.get("x")
        y = cfg.get("y")
        if not isinstance(x, int) or not isinstance(y, int):
            x = self.winfo_screenwidth() - W - 60
            y = 80
        x, y = self._clamp(x, y)
        self.geometry("%dx%d+%d+%d" % (W, H, x, y))

    def _save_pos(self):
        try:
            with open(CFG_PATH, "w", encoding="utf-8") as fp:
                json.dump({"x": self.winfo_x(), "y": self.winfo_y()}, fp)
        except Exception:
            pass

    def _start_drag(self, event):
        self._drag_x = event.x_root - self.winfo_x()
        self._drag_y = event.y_root - self.winfo_y()

    def _on_drag(self, event):
        x, y = self._clamp(event.x_root - self._drag_x,
                           event.y_root - self._drag_y)
        self.geometry("+%d+%d" % (x, y))
        self._save_pos()

    # ---------------- 按钮 ----------------
    def toggle_collapse(self):
        if self.collapsed:
            self.body.pack(fill="both", expand=True)
            self.geometry("%dx%d+%d+%d" % (W, H, self.winfo_x(), self.winfo_y()))
        else:
            self.body.pack_forget()
            self.geometry("%dx%d+%d+%d" % (W, BAR_H, self.winfo_x(), self.winfo_y()))
        self.collapsed = not self.collapsed

    def toggle_pin(self):
        on = not bool(self.attributes("-topmost"))
        self.attributes("-topmost", on)
        self.btn_pin.config(fg=C_ACCENT if on else C_DIM)

    def open_book(self):
        if self._book and self._book.winfo_exists():
            self._book.lift()
            self._book.reload()
            return
        self._book = Wordbook(self)

    # ---------------- 查询 ----------------
    def submit(self, event=None):
        word = self.entry.get().strip()
        if not word:
            return
        if not WORD_PAT.match(word):
            self._show_hint("只接受英文单词或短语")
            return
        if self.busy:
            return

        self.busy = True
        self.lbl_word.config(text=word, fg=C_DIM)
        self.lbl_phon.config(text="")
        self.lbl_mean.config(text="查询中…", fg=C_DIM)

        threading.Thread(target=self._work, args=(word,), daemon=True).start()

    def _work(self, word):
        # 库里已经有完整释义，直接秒回，不再联网（同一个词反复查是高频场景）
        info = None
        try:
            conn = db()
            row = conn.execute(
                "SELECT phonetic, meaning FROM words WHERE word = ?",
                (word,)).fetchone()
            conn.close()
            if row and row[1] and len(row[1]) >= 4 and "\n" not in row[1]:
                info = {"word": word, "phonetic": row[0] or "",
                        "meaning": row[1], "ok": True}
        except Exception:
            info = None
        if info is None:
            info = lookup(word)
        n = record_query(word, info["phonetic"], info["meaning"])
        self.after(0, self._show, info, n)

    def _show(self, info, n):
        self.busy = False
        self.lbl_word.config(text=info["word"], fg=C_TEXT)

        meaning = (info["meaning"] or "").replace("\n", " ").strip()
        pos = ""
        m = re.match(r"^([a-z]{1,6}\.)\s*(.+)$", meaning)
        if m:
            pos, meaning = m.group(1), m.group(2).strip()

        phon = ("/" + info["phonetic"] + "/") if info["phonetic"] else ""
        if pos:
            phon = (phon + "     " + pos).strip()
        self.lbl_phon.config(text=phon)

        if meaning:
            self.lbl_mean.config(text=meaning, fg="#cdd7e5")
        else:
            self.lbl_mean.config(
                text="没拿到释义（检查网络或换个拼写）", fg="#c98a5a")

        if n > 0:
            self.reload_count("第 %d 次查%s" % (n, "，老面孔了" if n >= 3 else ""))
        else:
            self.reload_count()

        # 清空输入框，方便直接查下一个
        self.entry.delete(0, "end")
        self.entry.focus_set()

    def _show_hint(self, text):
        self.lbl_word.config(text="")
        self.lbl_phon.config(text="")
        self.lbl_mean.config(text=text, fg="#c98a5a")

    def reload_count(self, extra=""):
        try:
            base = "库里 %d 个词" % total_words()
            self.lbl_count.config(text=(extra + "   ·   " + base) if extra else base)
        except Exception:
            pass


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    if "--test" in sys.argv:
        info = lookup("compiler")
        n = record_query("compiler", info["phonetic"], info["meaning"])
        print(info["word"], info["phonetic"], info["meaning"][:40], "第%d次" % n)
        return
    Translator().mainloop()


if __name__ == "__main__":
    main()
