# -*- coding: utf-8 -*-
"""Тёмный оконный интерфейс для почтового poller.

Версия 2 — «панель мониторинга»:
  * боковая навигация и три страницы: Мониторинг, Статистика, Настройки;
  * живые метрики (почта / ИИ / опросы / обработка) с трендами;
  * журнал с фильтрами, автоскроллом, поиском и подсветкой уровней;
  * таблица статистики с сортировкой, поиском и сводкой;
  * экспорт CSV/JSON из интерфейса;
  * обратная совместимость с poller.py / ai_client.py версии 1.
"""

import csv
import ctypes
import json
import os
import queue
import re
import sys
import threading
import tkinter as tk
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tkinter import messagebox, ttk

from ctypes import wintypes

import ai_client
import poller


# ── Пути данных ──────────────────────────────────────────────────────────────
DATA_DIR = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "Poller"
LOG_DIR = DATA_DIR / "logs"
LOG_FILE = LOG_DIR / "poller.log"
STATS_FILE = DATA_DIR / "work_statistics.csv"
STATS_VIEW_FILE = DATA_DIR / "work_statistics_view.csv"
STATS_PENDING_FILE = DATA_DIR / "work_statistics_pending.csv"
SETTINGS_FILE = DATA_DIR / "gui_settings.json"

MAX_LOG_LINES = 5000          # буфер журнала в памяти виджета
TAIL_LOAD_LINES = 800         # сколько строк подтягивать из файла при старте

# ── Палитра ──────────────────────────────────────────────────────────────────
BG = "#0f1219"
SIDEBAR = "#0b0e14"
PANEL = "#171c26"
PANEL_LIGHT = "#212836"
PANEL_HOVER = "#2a3242"
TEXT = "#eef2f8"
MUTED = "#929daf"
FAINT = "#5d6879"
ACCENT = "#7895ff"
ACCENT_SOFT = "#39497e"
GREEN = "#52d6a0"
RED = "#ff7685"
AMBER = "#f2bd61"
CYAN = "#5cc8ff"
BORDER = "#2a3240"

UI_FONT = "Segoe UI"
MONO_FONT = "Cascadia Mono"

OK_MAIL_STATES = {"Подключено", "Вход выполнен", "Опрос выполнен"}
OK_AI_STATES = {"Ответ получен", "Последний ответ", "Работает"}


def _parse_iso(value):
    """Безопасно разбирает ISO-дату из CSV; возвращает None при ошибке."""
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _fmt_dt(dt):
    if not dt:
        return "—"
    return dt.astimezone().strftime("%d.%m %H:%M")


def _fmt_duration(seconds):
    if seconds is None:
        return "—"
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} с"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} мин {secs:02d} с"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes:02d} мин"


def _human_size(path):
    try:
        size = path.stat().st_size
    except OSError:
        return "нет файла"
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024 or unit == "ГБ":
            return f"{size:.0f} {unit}" if unit != "Б" else f"{size} Б"
        size /= 1024
    return "—"


# ── Виджеты ──────────────────────────────────────────────────────────────────
class RoundedButton(tk.Canvas):
    """Canvas-кнопка со скруглённой формой и короткой hover/press-анимацией."""

    def __init__(self, parent, text, command, bg=PANEL_LIGHT, fg=TEXT,
                 hover="#30394a", pressed="#3a4558", disabled_bg="#202632",
                 disabled_fg="#727d8e", width=110, height=38, font_size=9,
                 bold=False, radius=8, state="normal", **kwargs):
        super().__init__(parent, width=width, height=height, bg=parent.cget("bg"),
                         highlightthickness=0, bd=0, cursor="hand2", **kwargs)
        self.label = text
        self.command = command
        self.base_color = bg
        self.hover_color = hover
        self.pressed_color = pressed
        self.disabled_bg = disabled_bg
        self.disabled_fg = disabled_fg
        self.text_color = fg
        self.font_size = font_size
        self.bold = bold
        self.radius = radius
        self._state = state
        self._animation = None
        self._color = bg
        self._draw()
        self.bind("<Configure>", self._on_resize, add="+")
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.bind("<ButtonPress-1>", self._on_press, add="+")
        self.bind("<ButtonRelease-1>", self._on_release, add="+")

    def _rounded_shape(self, color):
        self.delete("shape")
        width = max(self.winfo_width(), int(self.cget("width")))
        height = max(self.winfo_height(), int(self.cget("height")))
        r = min(self.radius, height // 2, width // 2)
        self.create_oval(1, 1, 2 * r, height - 1, fill=color, outline="", tags="shape")
        self.create_oval(width - 2 * r - 1, 1, width - 1, height - 1,
                         fill=color, outline="", tags="shape")
        self.create_rectangle(r, 1, width - r, height - 1,
                              fill=color, outline="", tags="shape")
        self.tag_lower("shape")

    def _draw(self):
        self.delete("all")
        color = self.disabled_bg if self._state == "disabled" else self._color
        fg = self.disabled_fg if self._state == "disabled" else self.text_color
        self._rounded_shape(color)
        weight = "bold" if self.bold else "normal"
        self.create_text(max(1, self.winfo_width()) // 2, max(1, self.winfo_height()) // 2,
                         text=self.label, fill=fg, font=(UI_FONT, self.font_size, weight),
                         tags="label")
        self.tag_raise("label")

    @staticmethod
    def _mix(start, end, amount):
        def rgb(value):
            value = value.lstrip("#")
            return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))
        left, right = rgb(start), rgb(end)
        return "#" + "".join(f"{round(a + (b - a) * amount):02x}" for a, b in zip(left, right))

    def _animate_to(self, target, step=0):
        if self._state == "disabled":
            return
        if self._animation is not None:
            self.after_cancel(self._animation)
            self._animation = None
        start = self._color

        def tick(index):
            self._color = self._mix(start, target, min(index / 6, 1))
            self._draw()
            if index < 6:
                self._animation = self.after(16, lambda: tick(index + 1))
            else:
                self._animation = None

        tick(step + 1)

    def _on_resize(self, _event=None):
        self._draw()

    def _on_enter(self, _event=None):
        self._animate_to(self.hover_color)

    def _on_leave(self, _event=None):
        self._animate_to(self.base_color)

    def _on_press(self, _event=None):
        if self._state == "normal":
            self._animate_to(self.pressed_color)

    def _on_release(self, event):
        if self._state != "normal":
            return
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        self._animate_to(self.hover_color if inside else self.base_color)
        if inside and self.command:
            self.after(35, self.command)

    def configure(self, cnf=None, **kwargs):
        if cnf:
            kwargs.update(cnf)
        state = kwargs.pop("state", None)
        text = kwargs.pop("text", None)
        command = kwargs.pop("command", None)
        if text is not None:
            self.label = text
        if command is not None:
            self.command = command
        if state is not None:
            self._state = state
            tk.Canvas.configure(self, cursor="arrow" if state == "disabled" else "hand2")
        if kwargs:
            super().configure(**kwargs)
        if state is not None or text is not None or command is not None:
            self._color = self.base_color
            self._draw()

    config = configure


class NavButton(tk.Frame):
    """Кнопка боковой навигации с индикатором активной страницы."""

    def __init__(self, parent, icon, label, command):
        super().__init__(parent, bg=SIDEBAR)
        self.command = command
        self.active = False
        self.indicator = tk.Frame(self, bg=SIDEBAR, width=3)
        self.indicator.pack(side="left", fill="y", padx=(10, 0), pady=7)
        body = tk.Frame(self, bg=SIDEBAR)
        body.pack(side="left", fill="both", expand=True, padx=(10, 12), pady=7)
        self.icon_label = tk.Label(body, text=icon, bg=SIDEBAR, fg=FAINT,
                                   font=(UI_FONT, 12), anchor="w")
        self.icon_label.pack(side="left")
        self.text_label = tk.Label(body, text=label, bg=SIDEBAR, fg=MUTED,
                                   font=(UI_FONT, 10), anchor="w")
        self.text_label.pack(side="left", padx=(10, 0))
        for widget in (self, body, self.icon_label, self.text_label, self.indicator):
            widget.bind("<ButtonRelease-1>", self._click, add="+")
            widget.bind("<Enter>", self._hover_on, add="+")
            widget.bind("<Leave>", self._hover_off, add="+")

    def _hover_on(self, _event=None):
        if not self.active:
            self._paint(PANEL_HOVER, TEXT, MUTED)

    def _hover_off(self, _event=None):
        if not self.active:
            self._paint(SIDEBAR, MUTED, FAINT)

    def _click(self, _event=None):
        if self.command:
            self.command()

    def _paint(self, bg, fg, icon_color):
        for widget in (self, self.icon_label, self.text_label):
            widget.configure(bg=bg)
        self.indicator.configure(bg=bg)
        self.icon_label.configure(fg=icon_color)
        self.text_label.configure(fg=fg)

    def set_active(self, active):
        self.active = active
        if active:
            self._paint(PANEL, TEXT, ACCENT)
            self.indicator.configure(bg=ACCENT)
        else:
            self._paint(SIDEBAR, MUTED, FAINT)


class ToggleSwitch(tk.Canvas):
    """Минималистичный переключатель вкл/выкл."""

    def __init__(self, parent, command=None, bg_color=PANEL):
        super().__init__(parent, width=44, height=24, bg=bg_color,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.command = command
        self.value = False
        self.bind("<ButtonRelease-1>", self._toggle, add="+")
        self._draw()

    def _toggle(self, _event=None):
        self.value = not self.value
        self._draw()
        if self.command:
            self.command(self.value)

    def set(self, value):
        if value != self.value:
            self.value = bool(value)
            self._draw()

    def _draw(self):
        self.delete("all")
        track = GREEN if self.value else "#39414f"
        self.create_oval(2, 2, 14, 22, fill=track, outline="")
        self.create_rectangle(8, 2, 36, 22, fill=track, outline="")
        self.create_oval(30, 2, 42, 22, fill=track, outline="")
        knob_x = 28 if self.value else 4
        self.create_oval(knob_x, 4, knob_x + 16, 20, fill="#f4f7fb", outline="")


class Sparkline(tk.Canvas):
    """Микрографик тренда (последние значения счётчика)."""

    def __init__(self, parent, width=150, height=34, color=ACCENT, bg=PANEL):
        super().__init__(parent, width=width, height=height, bg=bg,
                         highlightthickness=0, bd=0)
        self.color = color
        self.values = []
        self.bind("<Configure>", lambda _e: self.redraw(), add="+")

    def push(self, value):
        self.values.append(value)
        if len(self.values) > 60:
            self.values = self.values[-60:]
        self.redraw()

    def redraw(self):
        self.delete("all")
        width = max(self.winfo_width(), 20)
        height = max(self.winfo_height(), 10)
        values = self.values[-40:]
        if len(values) < 2:
            self.create_line(4, height - 4, width - 4, height - 4,
                             fill=BORDER, width=2)
            return
        low, high = min(values), max(values)
        span = (high - low) or 1
        points = []
        step = (width - 8) / (len(values) - 1)
        for index, value in enumerate(values):
            x = 4 + index * step
            y = height - 5 - (value - low) / span * (height - 12)
            points.extend((x, y))
        self.create_line(*points, fill=self.color, width=2, smooth=True, capstyle="round")
        self.create_line(4, height - 2, width - 4, height - 2, fill=BORDER, width=1)


class LogView(tk.Text):
    """Журнал с фильтрами по уровням, подсветкой, поиском и автоскроллом."""

    LEVELS = ("INFO", "WARN", "ERROR")

    def __init__(self, parent, on_scroll_toggle=None):
        super().__init__(parent, bg="#10151d", fg="#c2cad7", insertbackground=TEXT,
                         relief="flat", wrap="word", state="disabled",
                         font=(MONO_FONT, 9), padx=14, pady=10,
                         selectbackground="#344261", takefocus=1)
        self.on_scroll_toggle = on_scroll_toggle
        self.filters = {level: True for level in self.LEVELS}
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_a: self.refilter())
        self.auto_scroll = True
        self.lines = []           # [(timestamp, level, text)]
        self._pending = []        # строки, накопленные, пока скрыт (компактный режим)
        self._batch_job = None

        self.tag_configure("INFO", foreground="#aab5c5")
        self.tag_configure("WARN", foreground=AMBER)
        self.tag_configure("ERROR", foreground=RED)
        self.tag_configure("ts", foreground=FAINT)
        self.tag_configure("found", background="#4a5a2e")

        self.bind("<KeyRelease>", self._maybe_search, add="+")
        self.bind("<<Paste>>", lambda _e: self.after(50, self._maybe_search), add="+")
        self.bind("<MouseWheel>", self._on_wheel, add="+")
        self.bind("<Button-4>", self._on_wheel, add="+")
        self.bind("<Button-5>", self._on_wheel, add="+")
        self.bind("<ButtonRelease-1>", self._on_click_select, add="+")

        menu = tk.Menu(self, tearoff=0, bg=PANEL_LIGHT, fg=TEXT, activebackground=ACCENT,
                       activeforeground="white", relief="flat", bd=0)
        menu.add_command(label="Копировать выделенное", command=self._copy_selection)
        menu.add_command(label="Копировать весь журнал", command=self._copy_all)
        menu.add_separator()
        menu.add_command(label="Очистить отображение", command=self.clear_view)
        self.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))

    # ── уровни ──
    @staticmethod
    def detect_level(line):
        lowered = line.lower()
        error_markers = ("error", "exception", "traceback", "fail", "denied",
                         "unauthorized", "refused", "timeout", "expired",
                         "ошиб", "не удалось", "отказ", "исключен", "прерван",
                         "таймаут", "истёк", "истек", "неверн", "превышен")
        warn_markers = ("warn", "pending", "retry", "proceed", "caution",
                        "предупре", "повтор", "пропуск", "осторож", "занят",
                        "заблокир", "не найден", "устарев")
        if any(marker in lowered for marker in error_markers):
            return "ERROR"
        if any(marker in lowered for marker in warn_markers):
            return "WARN"
        return "INFO"

    def split_timestamp(self, line):
        match = re.match(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?(?:[.,]\d+)?"
                         r"(?:\s*(?:Z|[+-]\d{2}:?\d{2}))?)\s*[-–—|]?\s*(.*)$", line)
        if match:
            stamp = match.group(1).replace("T", " ")
            return stamp, match.group(2) or line
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return now, line

    # ── приём строк (батчинг) ──
    def append_line(self, line):
        self._pending.append(line)
        if self._batch_job is None:
            self._batch_job = self.after(120, self._flush)

    def extend_lines(self, lines):
        self._pending.extend(lines)
        if self._batch_job is None:
            self._batch_job = self.after(120, self._flush)

    def _flush(self):
        self._batch_job = None
        incoming, self._pending = self._pending, []
        if not incoming:
            return
        if not self.winfo_manager():   # виджет скрыт (компактный режим) — копить
            self._pending = incoming + self._pending
            return
        new_records = []
        for raw in incoming:
            for line in str(raw).rstrip("\n").splitlines() or [""]:
                if not line.strip():
                    continue
                stamp, body = self.split_timestamp(line)
                new_records.append((stamp, self.detect_level(body), line))
        if new_records:
            self.lines.extend(new_records)
            if len(self.lines) > MAX_LOG_LINES:
                del self.lines[:len(self.lines) - MAX_LOG_LINES]
        self.refilter(scroll=True)

    # ── фильтрация и отрисовка ──
    def set_filter(self, level, enabled):
        self.filters[level] = enabled
        self.refilter(scroll=True)

    def _at_end(self):
        """True, если видимая область доходит до конца текста."""
        try:
            return self.yview()[1] >= 0.995 or not self.winfo_ismapped()
        except tk.TclError:
            return True

    def refilter(self, scroll=False):
        pattern = self.search_var.get().strip().lower()
        visible = [rec for rec in self.lines
                   if self.filters.get(rec[1], True)
                   and (not pattern or pattern in rec[2].lower())]
        total = len(self.lines)
        shown = len(visible)
        was_end = self._at_end()
        self.configure(state="normal")
        self.delete("1.0", "end")
        chunk = "\n".join(rec[2] for rec in visible[-1500:])
        if chunk:
            self.insert("end", chunk + "\n")
            self._apply_tags(visible[-1500:])
        footer = f"\nПоказано {shown} из {total}"
        if pattern:
            footer += f" · поиск: «{pattern}»"
        self.insert("end", footer, "dim")
        self.tag_configure("dim", foreground=FAINT)
        self.edit_modified(False)
        self.configure(state="disabled")
        if pattern:
            self._highlight_matches(pattern)
        if scroll or (self.auto_scroll and was_end):
            self.see("end-2l")

    def _apply_tags(self, records):
        line_no = 1
        for _stamp, level, _raw in records:
            self.tag_add(level, f"{line_no}.0", f"{line_no}.end+1c")
            line_no += 1

    def _highlight_matches(self, pattern):
        start = "1.0"
        while True:
            found = self.search(pattern, start, stopindex="end-1c", nocase=True)
            if not found:
                break
            end = f"{found}+{len(pattern)}c"
            self.tag_add("found", found, end)
            start = end

    def clear_view(self):
        self.lines = []
        self._pending = []
        self.refilter()

    # ── прокрутка / автоскролл ──
    def _on_wheel(self, _event):
        self.after_idle(self._check_autoscroll)

    def _on_click_select(self, _event):
        self.after_idle(self._check_autoscroll)

    def _check_autoscroll(self):
        new_state = self._at_end()
        if new_state != self.auto_scroll and self.on_scroll_toggle:
            self.on_scroll_toggle(new_state)
        self.auto_scroll = new_state

    # ── поиск по Enter ──
    def _maybe_search(self, event):
        if event.keysym in ("Return", "KP_Enter"):
            pattern = self.search_var.get().strip().lower()
            if not pattern:
                return
            start = self.index("insert")
            found = self.search(pattern, start, stopindex="end-1c", nocase=True)
            if not found:
                found = self.search(pattern, "1.0", stopindex=start, nocase=True)
            if found:
                self.see(found)
                self.mark_set("insert", found)

    # ── копирование ──
    def _copy_selection(self):
        try:
            text = self.get("sel.first", "sel.last")
        except tk.TclError:
            return
        self.clipboard_clear()
        self.clipboard_append(text)

    def _copy_all(self):
        self.clipboard_clear()
        self.clipboard_append("\n".join(rec[2] for rec in self.lines))

    def export_visible(self, path):
        with open(path, "w", encoding="utf-8") as stream:
            stream.write("\n".join(rec[2] for rec in self.lines) + "\n")


class StatsTable(ttk.Treeview):
    """Таблица статистики: сортировка по колонкам, поиск, выделение."""

    def __init__(self, parent, columns, headings, widths, on_select=None):
        super().__init__(parent, columns=columns, show="headings", style="Poller.Treeview")
        self.rows_data = []
        self.sort_column = "start_utc"
        self.sort_reverse = True
        self.on_select = on_select
        for column, heading, width in zip(columns, headings, widths):
            self.heading(column, text=heading, command=lambda c=column: self.sort_by(c))
            self.column(column, width=width, minwidth=60,
                        anchor="w" if column in ("subject", "sender", "code") else "center")
        vsb = ttk.Scrollbar(parent, orient="vertical", command=self.yview)
        hsb = ttk.Scrollbar(parent, orient="horizontal", command=self.xview)
        self.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        parent.rowconfigure(0, weight=1)
        parent.columnconfigure(0, weight=1)
        self.tag_configure("even", background="#141926")
        self.tag_configure("odd", background="#171c26")
        self.tag_configure("today", foreground=CYAN)
        self.bind("<<TreeviewSelect>>", self._notify_select)
        self.bind("<Double-1>", self._copy_cell)

    def load(self, rows):
        """rows: список dict с ключами колонок + производными полями."""
        self.rows_data = rows
        self.refresh()

    def refresh(self):
        rows = list(self.rows_data)
        reverse = self.sort_reverse
        column = self.sort_column

        def key(row):
            value = row.get(column, "")
            if column in ("duration_sec",):
                try:
                    return float(value or 0)
                except (TypeError, ValueError):
                    return 0.0
            return str(value or "")

        rows.sort(key=key, reverse=reverse)
        self.delete(*self.get_children())
        today = datetime.now().date()
        for index, row in enumerate(rows):
            tags = ["even" if index % 2 else "odd"]
            start = _parse_iso(row.get("start_utc"))
            if start and start.astimezone().date() == today:
                tags.append("today")
            display = dict(row)
            display["start"] = _fmt_dt(start)
            end = _parse_iso(row.get("end_utc"))
            display["end"] = _fmt_dt(end)
            display["duration"] = _fmt_duration(row.get("duration_sec"))
            self.insert("", "end", iid=str(index),
                        values=[display.get(col, "") for col in self["columns"]],
                        tags=tuple(tags))

    def sort_by(self, column):
        if self.sort_column == column:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_column = column
            self.sort_reverse = column in ("start_utc", "duration_sec")
        for col in self["columns"]:
            arrow = ""
            if col == self.sort_column:
                arrow = "  ▼" if self.sort_reverse else "  ▲"
            base = self.heading(col, "text").split("  ")[0]
            self.heading(col, text=base + arrow)
        self.refresh()

    def filter_text(self, pattern):
        pattern = (pattern or "").strip().lower()
        if not pattern:
            self.load(self.all_rows)
            return
        self.load([row for row in getattr(self, "all_rows", self.rows_data)
                   if pattern in " ".join(str(v) for v in row.values()).lower()])

    def _notify_select(self, _event=None):
        if not self.on_select:
            return
        selected = self.selection()
        if not selected:
            self.on_select(None)
            return
        try:
            row = self.rows_data[int(selected[0])]
        except (ValueError, IndexError):
            row = None
        self.on_select(row)

    def _copy_cell(self, _event=None):
        item = self.focus()
        if not item:
            return
        region = self.identify_region(_event.x, _event.y) if _event else "cell"
        if region != "cell":
            return
        column = self.identify_column(_event.x)
        try:
            index = int(column[1:]) - 1
            value = self.item(item, "values")[index]
            self.clipboard_clear()
            self.clipboard_append(str(value))
        except (ValueError, IndexError):
            pass


class RoundedEntry(tk.Frame):
    """Поле ввода с нарисованной скруглённой подложкой."""

    def __init__(self, parent, variable, show=None):
        super().__init__(parent, bg=PANEL, height=42)
        self.pack_propagate(False)
        self.canvas = tk.Canvas(self, bg=PANEL, height=42, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._draw)
        self.entry = tk.Entry(self.canvas, textvariable=variable, show=show,
                              bg=PANEL, fg=TEXT, insertbackground=TEXT,
                              relief="flat", bd=0, highlightthickness=0,
                              font=(UI_FONT, 10))
        self.focused = False
        self.entry.bind("<FocusIn>", self._set_focused, add="+")
        self.entry.bind("<FocusOut>", self._set_unfocused, add="+")
        self._window = self.canvas.create_window(13, 21, anchor="w", window=self.entry, height=30)
        self._draw()

    def focus_entry(self):
        self.entry.focus_set()

    def _set_focused(self, _event=None):
        self.focused = True
        self._draw()

    def _set_unfocused(self, _event=None):
        self.focused = False
        self._draw()

    def _draw(self, _event=None):
        width = max(self.canvas.winfo_width(), 80)
        height = 42
        radius = 7
        self.canvas.delete("shape")
        points = (
            radius, 1, width - radius, 1, width - 1, 1, width - 1, radius,
            width - 1, height - radius, width - 1, height - 1, width - radius, height - 1,
            radius, height - 1, 1, height - 1, 1, height - radius, 1, radius, 1, 1,
        )
        self.canvas.create_polygon(
            *points, smooth=True, splinesteps=12, fill=PANEL,
            outline=ACCENT if self.focused else BORDER, width=2 if self.focused else 1,
            tags="shape",
        )
        self.canvas.coords(self._window, 13, height // 2)
        self.canvas.itemconfigure(self._window, width=max(20, width - 26), height=30)
        self.canvas.tag_lower("shape")


# ── Приложение ───────────────────────────────────────────────────────────────
class PollerApp:
    # совместимость со старым кодом: open_statistics() в v1 использовал эти имена
    LOG_DIR = LOG_DIR
    WORK_STATISTICS_PATH = STATS_FILE
    WORK_STATISTICS_PENDING_PATH = STATS_PENDING_FILE

    def __init__(self, root):
        self.root = root
        self.current_page = "monitor"
        self.root.title("Poller · Мониторинг почты")
        self.root.geometry("1180x820")
        self.root.minsize(980, 680)
        self.root.configure(bg=BG)

        self.events = queue.Queue()
        self.stop_event = None
        self.worker = None
        self.running = False
        self.compact = False

        self.mail_state = ("Остановлен", "Запустите опрос, чтобы проверить доступ к почте.")
        self.ai_state = ("Ожидание", "Последняя попытка ИИ появится после обработки нового письма.")
        self.poll_count = 0
        self.processed_total = 0
        self.error_total = 0
        self.recent_results = []      # последние обработанные письма
        self.stats_rows = []
        self.settings = self._load_settings()

        self._setup_styles()
        self._build_shell()
        self._build_monitor_page()
        self._build_stats_page()
        self._build_settings_page()
        self._build_compact_ui()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after_idle(self._apply_dark_titlebar)
        self.root.bind("<Map>", lambda _e: self.root.after(80, self._apply_dark_titlebar), add="+")
        for keysym in ("<Control-f>", "<Control-slash>"):
            self.root.bind(keysym, lambda _e: (self.show_page("monitor"),
                                               self.log_search.focus_set(), "break")[2], add="+")
        self.root.after(100, self._process_events)
        self.root.after(300, self._tick_clock)
        self.root.after(1500, self._refresh_stats_async)

        self.show_page(self.settings.get("page", "monitor"))
        self._prefill_log()

    # ══ оформление ══
    def _apply_dark_titlebar(self):
        if sys.platform != "win32":
            return
        try:
            hwnd = wintypes.HWND(self.root.winfo_id())
            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
            user32.GetAncestor.restype = wintypes.HWND
            hwnd = user32.GetAncestor(hwnd, 2) or hwnd
            value = wintypes.BOOL(True)
            dwmapi = ctypes.windll.dwmapi
            dwmapi.DwmSetWindowAttribute.argtypes = (
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
            dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
            for attribute in (20, 19):
                if dwmapi.DwmSetWindowAttribute(
                        hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                    break
        except (AttributeError, OSError):
            pass

    def _setup_styles(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=PANEL_LIGHT, background=PANEL_LIGHT,
                        foreground=TEXT, arrowcolor=MUTED, bordercolor=BORDER,
                        lightcolor=BORDER, darkcolor=BORDER, padding=(10, 8))
        style.map("TCombobox", fieldbackground=[("readonly", PANEL_LIGHT)],
                  foreground=[("readonly", TEXT)], bordercolor=[("focus", ACCENT)],
                  selectbackground=[("readonly", PANEL_LIGHT)],
                  selectforeground=[("readonly", TEXT)])
        style.configure("Poller.Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=TEXT, bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER, rowheight=28, font=(UI_FONT, 9))
        style.configure("Poller.Treeview.Heading", background=PANEL_LIGHT,
                        foreground=MUTED, font=(UI_FONT, 9, "bold"), relief="flat",
                        bordercolor=BORDER, padding=(8, 8))
        style.map("Poller.Treeview", background=[("selected", ACCENT_SOFT)],
                  foreground=[("selected", TEXT)])
        style.map("Poller.Treeview.Heading", background=[("active", PANEL_HOVER)])
        style.configure("Vertical.TScrollbar", background=PANEL_LIGHT,
                        troughcolor=BG, bordercolor=BORDER, arrowcolor=MUTED)
        style.configure("Horizontal.TScrollbar", background=PANEL_LIGHT,
                        troughcolor=BG, bordercolor=BORDER, arrowcolor=MUTED)

    def _label(self, parent, text, color=MUTED, size=10, weight="normal", font=UI_FONT):
        return tk.Label(parent, text=text, bg=parent.cget("bg"), fg=color,
                        font=(font, size, weight), anchor="w", justify="left")

    def _card(self, parent, bg=PANEL):
        return tk.Frame(parent, bg=bg, highlightthickness=1, highlightbackground=BORDER)

    # ══ настройки GUI ══
    def _load_settings(self):
        defaults = {"page": "monitor", "autoscroll": True, "tail": True,
                    "user": "", "mailbox": "", "remember": True}
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            defaults.update({k: v for k, v in data.items() if k in defaults})
        except (OSError, ValueError):
            pass
        if not defaults["user"]:
            defaults["user"] = getattr(poller, "USER", "")
        if not defaults["mailbox"]:
            defaults["mailbox"] = getattr(poller, "MAILBOX", "")
        return defaults

    def _save_settings(self):
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            payload = dict(self.settings)
            if self.settings.get("remember"):
                payload["user"] = self.user_var.get().strip()
                payload["mailbox"] = self.mailbox_var.get().strip()
            SETTINGS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
        except OSError:
            pass

    # ══ каркас окна ══
    def _build_shell(self):
        self.shell = tk.Frame(self.root, bg=BG)
        self.shell.pack(fill="both", expand=True)

        # ── сайдбар ──
        sidebar = tk.Frame(self.shell, bg=SIDEBAR, width=212, highlightthickness=0)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        brand = tk.Frame(sidebar, bg=SIDEBAR)
        brand.pack(fill="x", padx=18, pady=(20, 24))
        logo = tk.Canvas(brand, width=38, height=38, bg=SIDEBAR, highlightthickness=0)
        logo.create_oval(2, 2, 36, 36, outline=ACCENT, width=2)
        logo.create_arc(4, 4, 34, 34, start=40, extent=180, style="arc",
                        outline=GREEN, width=2)
        logo.create_text(19, 19, text="✉", fill=TEXT, font=(UI_FONT, 14))
        logo.pack(side="left")
        titles = tk.Frame(brand, bg=SIDEBAR)
        titles.pack(side="left", padx=(12, 0))
        self._label(titles, "Poller", TEXT, 15, "bold").pack(anchor="w")
        self._label(titles, "мониторинг почты", FAINT, 8).pack(anchor="w")

        self.nav_buttons = {}
        for key, icon, name in (("monitor", "📊", "Мониторинг"),
                                ("stats", "📈", "Статистика"),
                                ("settings", "⚙️", "Настройки")):
            button = NavButton(sidebar, icon, name, lambda k=key: self.show_page(k))
            button.pack(fill="x", pady=2)
            self.nav_buttons[key] = button

        # нижняя часть сайдбара
        spacer = tk.Frame(sidebar, bg=SIDEBAR)
        spacer.pack(fill="both", expand=True)

        self.side_status_dot = tk.Canvas(sidebar, width=10, height=10, bg=SIDEBAR,
                                         highlightthickness=0)
        side_footer = tk.Frame(sidebar, bg=SIDEBAR)
        side_footer.pack(fill="x", padx=18, pady=(0, 8))
        dot = self.side_status_dot
        dot.pack(side="left", anchor="center", padx=(0, 8))
        self.side_status_label = self._label(side_footer, "Не запущен", MUTED, 9)
        self.side_status_label.pack(side="left", anchor="center")

        info = tk.Frame(sidebar, bg=SIDEBAR)
        info.pack(fill="x", padx=18, pady=(0, 16))
        self._label(info, "Данные:", FAINT, 8).pack(anchor="w")
        self._label(info, str(DATA_DIR), "#758194", 8, font=MONO_FONT).pack(anchor="w")

        # ── правая колонка: шапка + страницы ──
        main = tk.Frame(self.shell, bg=BG)
        main.pack(side="left", fill="both", expand=True)

        header = tk.Frame(main, bg=BG)
        header.pack(fill="x", padx=28, pady=(18, 10))

        self.page_title = self._label(header, "Мониторинг", TEXT, 19, "bold")
        self.page_title.pack(side="left")
        self.page_subtitle = self._label(header, "", FAINT, 9)
        self.page_subtitle.place(relx=0, rely=1.0, anchor="sw", y=4)

        right_box = tk.Frame(header, bg=BG)
        right_box.pack(side="right")

        clock_box = tk.Frame(right_box, bg=BG)
        clock_box.pack(side="left", padx=(0, 18))
        self.clock_label = self._label(clock_box, "--:--:--", TEXT, 13, "bold", MONO_FONT)
        self.clock_label.pack(anchor="e")
        self.date_label = self._label(clock_box, "", FAINT, 8)
        self.date_label.pack(anchor="e")

        self.run_badge = tk.Label(right_box, text="● НЕ ЗАПУЩЕН", bg=PANEL, fg=FAINT,
                                  font=(UI_FONT, 9, "bold"), padx=14, pady=8,
                                  highlightthickness=1, highlightbackground=BORDER)
        self.run_badge.pack(side="left", padx=(0, 10))

        self.compact_button = RoundedButton(
            right_box, "⤡ Компактный", self.show_compact, bg=PANEL, fg=MUTED,
            hover=PANEL_HOVER, pressed=PANEL_LIGHT, width=124, height=36, font_size=9)
        self.compact_button.pack(side="left")

        tk.Frame(main, bg=BORDER, height=1).pack(fill="x", padx=28)

        self.pages = tk.Frame(main, bg=BG)
        self.pages.pack(fill="both", expand=True, padx=28, pady=(12, 16))
        self.pages.grid_rowconfigure(0, weight=1)
        self.pages.grid_columnconfigure(0, weight=1)
        self.page_frames = {}

    def register_page(self, key, frame, title, subtitle):
        self.page_frames[key] = (frame, title, subtitle)
        frame.grid(row=0, column=0, sticky="nsew")

    def show_page(self, key):
        self.current_page = key
        for name, (frame, title, subtitle) in self.page_frames.items():
            if name == key:
                frame.tkraise()
                self.page_title.configure(text=title)
                self.page_subtitle.configure(text=subtitle)
            else:
                frame.grid_remove()
        for name, button in self.nav_buttons.items():
            button.set_active(name == key)
        if key == "stats":
            self._refresh_stats_async()
        self.settings["page"] = key
        self._save_settings()

    # ══ страница: мониторинг ══
    def _build_monitor_page(self):
        page = tk.Frame(self.pages, bg=BG)
        self.register_page("monitor", page, "Мониторинг",
                           "Состояние служб, управление опросом и живой журнал")

        # ── карточки состояния ──
        cards = tk.Frame(page, bg=BG)
        cards.pack(fill="x")
        self.metric_cards = {}
        specs = (
            ("mail", "ПОЧТА · EXCHANGE", OK_MAIL_STATES, CYAN),
            ("ai", "ИИ · ШЛЮЗ", OK_AI_STATES, ACCENT),
            ("polls", "ОПРОСЫ", None, GREEN),
            ("processed", "ОБРАБОТАНО", None, AMBER),
        )
        for key, heading, ok_states, accent in specs:
            card = self._card(cards)
            card.pack(side="left", fill="both", expand=True,
                      padx=(0, 10) if key != "processed" else 0)
            inner = tk.Frame(card, bg=PANEL)
            inner.pack(fill="both", expand=True, padx=16, pady=13)
            head = tk.Frame(inner, bg=PANEL)
            head.pack(fill="x")
            self._label(head, heading, FAINT, 8, "bold").pack(side="left")
            dot = tk.Canvas(head, width=12, height=12, bg=PANEL, highlightthickness=0)
            dot_item = dot.create_oval(2, 2, 10, 10, fill=AMBER, outline="")
            dot.pack(side="right")
            value = tk.Label(inner, text="—", bg=PANEL, fg=TEXT, anchor="w",
                             font=(UI_FONT, 15, "bold"))
            value.pack(fill="x", pady=(6, 0))
            detail = tk.Label(inner, text="", bg=PANEL, fg=MUTED, anchor="w", justify="left",
                              font=(UI_FONT, 8), wraplength=210)
            detail.pack(fill="x", pady=(2, 0))
            spark = None
            if key in ("polls", "processed"):
                spark = Sparkline(inner, height=26)
                spark.pack(fill="x", pady=(4, 0))
            self.metric_cards[key] = {"dot": (dot, dot_item), "value": value,
                                      "detail": detail, "spark": spark,
                                      "ok": ok_states, "accent": accent}

        # ── средняя строка: управление + последние письма ──
        middle = tk.Frame(page, bg=BG)
        middle.pack(fill="x", pady=(12, 0))

        control = self._card(middle)
        control.pack(side="left", fill="y")
        control_inner = tk.Frame(control, bg=PANEL)
        control_inner.pack(fill="both", expand=True, padx=16, pady=14)
        self._label(control_inner, "УПРАВЛЕНИЕ", FAINT, 8, "bold").pack(anchor="w")
        self.start_button = RoundedButton(
            control_inner, "▶  Запустить", self.start, bg=ACCENT, fg="white",
            hover="#8ca4ff", pressed="#6684f2", width=168, height=44,
            font_size=10, bold=True)
        self.start_button.pack(anchor="w", pady=(10, 6))
        self.stop_button = RoundedButton(
            control_inner, "■  Остановить", self.stop, bg=PANEL_LIGHT, fg=TEXT,
            hover=PANEL_HOVER, pressed="#3a4558", width=168, height=40,
            font_size=9, state="disabled")
        self.stop_button.pack(anchor="w", pady=(0, 10))
        self.next_poll_label = self._label(control_inner, "Следующий опрос через ~60 с",
                                           FAINT, 8)
        self.next_poll_label.pack(anchor="w")
        self.session_label = self._label(control_inner, "Сеанс: —", MUTED, 8)
        self.session_label.pack(anchor="w", pady=(4, 0))

        recent_card = self._card(middle)
        recent_card.pack(side="left", fill="both", expand=True, padx=(12, 0))
        recent_head = tk.Frame(recent_card, bg=PANEL)
        recent_head.pack(fill="x", padx=16, pady=(12, 4))
        self._label(recent_head, "ПОСЛЕДНИЕ ОБРАБОТАННЫЕ ПИСЬМА", FAINT, 8, "bold").pack(side="left")
        self.recent_count_label = self._label(recent_head, "", ACCENT, 8, "bold")
        self.recent_count_label.pack(side="right")
        self.recent_frame = tk.Frame(recent_card, bg=PANEL)
        self.recent_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self._render_recent_empty()

        # ── журнал ──
        log_card = self._card(page)
        log_card.pack(fill="both", expand=True, pady=(12, 0))
        log_head = tk.Frame(log_card, bg=PANEL)
        log_head.pack(fill="x", padx=16, pady=(12, 8))
        self._label(log_head, "ЖУРНАЛ СОБЫТИЙ", TEXT, 11, "bold").pack(side="left")

        toolbar = tk.Frame(log_head, bg=PANEL)
        toolbar.pack(side="right")

        self.log_search = tk.Entry(toolbar, bg=PANEL_LIGHT, fg=TEXT, insertbackground=TEXT,
                                   relief="flat", highlightthickness=1,
                                   highlightbackground=BORDER, highlightcolor=ACCENT,
                                   font=(UI_FONT, 9), width=22)
        self.log_search.pack(side="left", ipady=4, padx=(0, 8))
        placeholder = "Поиск (Ctrl+F)"
        self.log_search.insert(0, placeholder)
        self.log_search.configure(fg=FAINT)

        def _focus_in(_e=None):
            if self.log_search.get() == placeholder:
                self.log_search.delete(0, "end")
                self.log_search.configure(fg=TEXT)

        def _focus_out(_e=None):
            if not self.log_search.get():
                self.log_search.insert(0, placeholder)
                self.log_search.configure(fg=FAINT)

        self.log_search.bind("<FocusIn>", _focus_in)
        self.log_search.bind("<FocusOut>", _focus_out)
        def _on_search_key(_event=None):
            value = self.log_search.get()
            self.log_view.search_var.set("" if value == placeholder else value)

        self.log_search.bind("<KeyRelease>", _on_search_key)
        self.log_search.bind("<FocusOut>", lambda _e: _on_search_key(), add="+")

        for level, color in (("INFO", "#aab5c5"), ("WARN", AMBER), ("ERROR", RED)):
            var = tk.BooleanVar(value=True)
            check = tk.Checkbutton(log_head, text=level, variable=var, bg=PANEL, fg=color,
                                   selectcolor=PANEL, activebackground=PANEL,
                                   activeforeground=color, highlightthickness=0, bd=0,
                                   font=(UI_FONT, 8, "bold"), anchor="w",
                                   command=lambda l=level, v=var: self.log_view.set_filter(l, v.get()))
            check.pack(side="right", padx=(2, 0))

        auto_frame = tk.Frame(log_head, bg=PANEL)
        auto_frame.pack(side="right", padx=12)
        self._label(auto_frame, "Автопрокрутка", MUTED, 8).pack(side="left", padx=(0, 6))
        self.autoscroll_toggle = ToggleSwitch(auto_frame,
                                              command=lambda v: self._set_autoscroll(v),
                                              bg_color=PANEL)
        self.autoscroll_toggle.set(self.settings.get("autoscroll", True))
        self.autoscroll_toggle.pack(side="left")

        log_body = tk.Frame(log_card, bg=PANEL)
        log_body.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        self.log_view = LogView(log_body, on_scroll_toggle=self._autoscroll_sync)
        self.log_view.pack(side="left", fill="both", expand=True)
        log_scroll = ttk.Scrollbar(log_body, orient="vertical", command=self.log_view.yview)
        log_scroll.pack(side="left", fill="y")
        self.log_view.configure(yscrollcommand=log_scroll.set)

        actions = tk.Frame(log_card, bg=PANEL)
        actions.pack(fill="x", padx=16, pady=(0, 12), before=log_body)
        tail_var = tk.BooleanVar(value=self.settings.get("tail", True))
        tail_check = tk.Checkbutton(actions, text="Подтягивать историю из файла лога",
                                    variable=tail_var, bg=PANEL, fg=MUTED, selectcolor=PANEL,
                                    activebackground=PANEL, activeforeground=TEXT,
                                    highlightthickness=0, bd=0, font=(UI_FONT, 8),
                                    command=lambda: self._toggle_tail(tail_var.get()))
        tail_check.pack(side="left")
        for text, command in (("Экспорт .log", self.export_log),
                              ("Открыть файл", self.open_log),
                              ("Обновить", self.reload_log_file),
                              ("Очистить", self.log_view.clear_view)):
            RoundedButton(actions, text, command, bg=BG, fg=MUTED, hover=PANEL_LIGHT,
                          pressed=PANEL_HOVER, width=96, height=28, font_size=8).pack(
                side="right", padx=(8, 0))

    def _render_recent_empty(self):
        for child in self.recent_frame.winfo_children():
            child.destroy()
        self._label(self.recent_frame,
                    "Пока пусто. Обработанные письма появятся здесь после запуска опроса.",
                    FAINT, 9).pack(anchor="w", padx=8, pady=10)

    def _render_recent(self):
        for child in self.recent_frame.winfo_children():
            child.destroy()
        if not self.recent_results:
            self._render_recent_empty()
            return
        for item in self.recent_results[:6]:
            row = tk.Frame(self.recent_frame, bg=PANEL_HOVER if item.get("ok") else "#33202a")
            row.pack(fill="x", pady=3, padx=2)
            mark = "✓" if item.get("ok") else "✕"
            color = GREEN if item.get("ok") else RED
            tk.Label(row, text=mark, bg=row.cget("bg"), fg=color,
                     font=(UI_FONT, 11, "bold"), width=2).pack(side="left", padx=(8, 0))
            body = tk.Frame(row, bg=row.cget("bg"))
            body.pack(side="left", fill="x", expand=True, padx=6, pady=6)
            subject = item.get("subject") or "(без темы)"
            tk.Label(body, text=subject[:70], bg=row.cget("bg"), fg=TEXT, anchor="w",
                     font=(UI_FONT, 9, "bold")).pack(fill="x")
            meta = f"{item.get('sender', '')} · {_fmt_dt(item.get('time'))}"
            extra = item.get("detail") or ("помечено" if item.get("ok") else "ошибка / пропуск")
            tk.Label(body, text=f"{meta} · {extra}", bg=row.cget("bg"), fg=MUTED,
                     anchor="w", font=(UI_FONT, 8)).pack(fill="x")
        self.recent_count_label.configure(text=f"всего за сеанс: {self.processed_total}")

    def _set_autoscroll(self, value):
        self.log_view.auto_scroll = value
        self.settings["autoscroll"] = value
        self._save_settings()
        if value:
            self.log_view.see("end")

    def _autoscroll_sync(self, value):
        self.autoscroll_toggle.set(value)
        self.settings["autoscroll"] = value

    def _toggle_tail(self, value):
        self.settings["tail"] = value
        self._save_settings()
        if value:
            self._prefill_log()

    # ══ страница: статистика ══
    def _build_stats_page(self):
        page = tk.Frame(self.pages, bg=BG)
        self.register_page("stats", page, "Статистика",
                           "Помеченные работы из work_statistics.csv")

        summary = tk.Frame(page, bg=BG)
        summary.pack(fill="x")
        self.summary_labels = {}
        for key, caption in (("records", "ЗАПИСЕЙ"), ("today", "СЕГОДНЯ"),
                             ("week", "ЗА НЕДЕЛЮ"), ("duration", "СУММАРНОЕ ВРЕМЯ"),
                             ("senders", "ОТПРАВИТЕЛЕЙ")):
            card = self._card(summary)
            card.pack(side="left", fill="both", expand=True,
                      padx=(0, 10) if key != "senders" else 0)
            inner = tk.Frame(card, bg=PANEL)
            inner.pack(fill="both", expand=True, padx=14, pady=11)
            self._label(inner, caption, FAINT, 8, "bold").pack(anchor="w")
            value = tk.Label(inner, text="—", bg=PANEL, fg=TEXT, anchor="w",
                             font=(UI_FONT, 16, "bold"))
            value.pack(anchor="w", pady=(2, 0))
            self.summary_labels[key] = value

        toolbar = tk.Frame(page, bg=BG)
        toolbar.pack(fill="x", pady=(14, 8))
        self._label(toolbar, "Фильтр:", MUTED, 9).pack(side="left")
        self.stats_filter = tk.Entry(toolbar, bg=PANEL, fg=TEXT, insertbackground=TEXT,
                                     relief="flat", highlightthickness=1,
                                     highlightbackground=BORDER, highlightcolor=ACCENT,
                                     font=(UI_FONT, 9), width=30)
        self.stats_filter.pack(side="left", padx=(8, 10), ipady=5)
        self.stats_filter.bind("<KeyRelease>",
                               lambda _e: self.stats_table.filter_text(self.stats_filter.get()))
        for text, command in (("Обновить", self._refresh_stats_async),
                              ("Экспорт CSV", self.export_stats_csv),
                              ("Экспорт JSON", self.export_stats_json),
                              ("Открыть в Excel", self.open_statistics)):
            RoundedButton(toolbar, text, command, bg=PANEL, fg=MUTED, hover=PANEL_HOVER,
                          pressed=PANEL_LIGHT, width=110, height=30, font_size=8).pack(
                side="right", padx=(8, 0))
        self.stats_source_label = self._label(toolbar, "", FAINT, 8)
        self.stats_source_label.pack(side="right", padx=(0, 12))

        table_holder = tk.Frame(page, bg=BG)
        table_holder.pack(fill="both", expand=True)
        holder_inner = tk.Frame(table_holder, bg=PANEL, highlightthickness=1,
                                highlightbackground=BORDER)
        holder_inner.pack(fill="both", expand=True)
        columns = ("start", "end", "duration", "code", "operator", "subject", "sender")
        headings = ("Начало", "Конец", "Длит.", "Код", "Оператор", "Тема письма", "Отправитель")
        widths = (110, 110, 90, 90, 130, 320, 220)
        self.stats_table = StatsTable(holder_inner, columns, headings, widths,
                                      on_select=self._show_row_detail)
        self.stats_table.all_rows = []

        detail = tk.Frame(table_holder, bg=BG)
        detail.pack(fill="x", pady=(8, 0))
        self.stats_detail = self._label(detail, "Выберите строку, чтобы увидеть полные данные записи.",
                                        FAINT, 9)
        self.stats_detail.pack(anchor="w")

    def _collect_stats_rows(self):
        rows = {}
        for source in (STATS_FILE, STATS_PENDING_FILE):
            try:
                with open(source, "r", encoding="utf-8-sig", newline="") as stream:
                    for row in csv.DictReader(stream):
                        key = (row.get("start_utc", ""), row.get("end_utc", ""))
                        if key[0]:
                            rows[key] = row
            except (OSError, csv.Error):
                continue
        result = []
        for row in rows.values():
            start = _parse_iso(row.get("start_utc"))
            end = _parse_iso(row.get("end_utc"))
            duration = None
            if start and end:
                duration = (end - start).total_seconds()
            enriched = dict(row)
            enriched["duration_sec"] = duration
            result.append(enriched)
        return result

    def _refresh_stats_async(self):
        def worker():
            try:
                rows = self._collect_stats_rows()
                self._post("stats_loaded", rows)
            except Exception as error:  # noqa: BLE001
                self._post("stats_error", str(error))
        threading.Thread(target=worker, daemon=True, name="stats-reader").start()

    def _apply_stats(self, rows):
        self.stats_rows = rows
        self.stats_table.all_rows = rows
        self.stats_table.filter_text(self.stats_filter.get())
        today = datetime.now().date()
        week_start = datetime.now(timezone.utc) - timedelta(days=7)
        count_today = 0
        count_week = 0
        total_seconds = 0.0
        senders = set()
        for row in rows:
            start = _parse_iso(row.get("start_utc"))
            if start:
                local = start.astimezone()
                if local.date() == today:
                    count_today += 1
                if local >= week_start:
                    count_week += 1
            duration = row.get("duration_sec")
            if isinstance(duration, (int, float)):
                total_seconds += duration
            sender = (row.get("sender") or "").strip().lower()
            if sender:
                senders.add(sender)
        self.summary_labels["records"].configure(text=str(len(rows)))
        self.summary_labels["today"].configure(text=str(count_today))
        self.summary_labels["week"].configure(text=str(count_week))
        self.summary_labels["duration"].configure(text=_fmt_duration(total_seconds))
        self.summary_labels["senders"].configure(text=str(len(senders)))
        try:
            size = STATS_FILE.stat().st_size if STATS_FILE.exists() else 0
            updated = datetime.fromtimestamp(STATS_FILE.stat().st_mtime) \
                if STATS_FILE.exists() else None
            source = f"файл обновлён {_fmt_dt(updated.astimezone(timezone.utc))} · {size/1024:.0f} КБ" \
                if updated else "данных пока нет"
        except OSError:
            source = "источник недоступен"
        self.stats_source_label.configure(text=source)

    def _show_row_detail(self, row):
        if not row:
            self.stats_detail.configure(text="Выберите строку, чтобы увидеть полные данные записи.",
                                        fg=FAINT)
            return
        parts = []
        for key, value in row.items():
            if key in ("duration_sec",) or not value:
                continue
            parts.append(f"{key}: {value}")
        duration = row.get("duration_sec")
        if duration is not None:
            parts.insert(2, f"длительность: {_fmt_duration(duration)}")
        self.stats_detail.configure(text="   |   ".join(parts)[:400], fg=MUTED)

    def export_stats_csv(self):
        if not self.stats_rows:
            messagebox.showinfo("Нет данных", "Статистика пуста — экспортировать нечего.",
                                parent=self.root)
            return
        name = f"statistics_export_{datetime.now():%Y%m%d_%H%M%S}.csv"
        target = DATA_DIR / name
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            fieldnames = list(getattr(poller, "WORK_STATISTICS_FIELDS", []) or
                              sorted({k for r in self.stats_rows for k in r}))
            with open(target, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(self.stats_rows)
            self._append_log(f"Статистика экспортирована: {target}")
            os.startfile(str(target)) if sys.platform == "win32" else None
        except OSError as error:
            messagebox.showerror("Ошибка экспорта", str(error), parent=self.root)

    def export_stats_json(self):
        if not self.stats_rows:
            messagebox.showinfo("Нет данных", "Статистика пуста — экспортировать нечего.",
                                parent=self.root)
            return
        name = f"statistics_export_{datetime.now():%Y%m%d_%H%M%S}.json"
        target = DATA_DIR / name
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            payload = [{k: v for k, v in row.items() if k != "duration_sec"}
                       for row in self.stats_rows]
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                              encoding="utf-8")
            self._append_log(f"Статистика экспортирована в JSON: {target}")
        except OSError as error:
            messagebox.showerror("Ошибка экспорта", str(error), parent=self.root)

    # ══ страница: настройки ══
    def _build_settings_page(self):
        page = tk.Frame(self.pages, bg=BG)
        self.register_page("settings", page, "Настройки",
                           "Подключение, файлы данных и справка")

        canvas = tk.Canvas(page, bg=BG, highlightthickness=0)
        scrollbar = ttk.Scrollbar(page, orient="vertical", command=canvas.yview)
        scroller = tk.Frame(canvas, bg=BG)
        scroller.bind("<Configure>",
                      lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=scroller, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="left", fill="y")
        canvas.bind_all("<MouseWheel>",
                        lambda e: canvas.yview_scroll(int(-e.delta / 120), "units")
                        if self.current_page == "settings" else None)

        def section(title):
            box = self._card(scroller)
            box.pack(fill="x", pady=(0, 14))
            inner = tk.Frame(box, bg=PANEL)
            inner.pack(fill="x", padx=20, pady=16)
            self._label(inner, title, TEXT, 12, "bold").pack(anchor="w", pady=(0, 12))
            return inner

        # подключение
        conn = section("Подключение к почте")
        grid = tk.Frame(conn, bg=PANEL)
        grid.pack(fill="x")
        grid.grid_columnconfigure((0, 1), weight=1)

        def field(label, variable, column, show=None):
            box = tk.Frame(grid, bg=PANEL)
            box.grid(row=0, column=column, sticky="ew",
                     padx=(0, 10) if column == 0 else (10, 0))
            self._label(box, label, MUTED, 9, "bold").pack(anchor="w", pady=(0, 6))
            entry = RoundedEntry(box, variable, show=show)
            entry.pack(fill="x")
            return entry

        self.user_var = tk.StringVar(value=self.settings.get("user", ""))
        self.password_var = tk.StringVar()
        self.mailbox_var = tk.StringVar(value=self.settings.get("mailbox", ""))
        field("USER · учётная запись", self.user_var, 0)
        field("PASSWORD · пароль (только сеанс)", self.password_var, 1, show="•")

        remember_row = tk.Frame(conn, bg=PANEL)
        remember_row.pack(fill="x", pady=(12, 0))
        remember_var = tk.BooleanVar(value=self.settings.get("remember", True))
        tk.Checkbutton(remember_row,
                       text="Запомнить пользователя и общий ящик (пароль не сохраняется)",
                       variable=remember_var, bg=PANEL, fg=MUTED, selectcolor=PANEL,
                       activebackground=PANEL, activeforeground=TEXT, highlightthickness=0,
                       bd=0, font=(UI_FONT, 9),
                       command=lambda: self._set_remember(remember_var.get())).pack(side="left")

        buttons = tk.Frame(conn, bg=PANEL)
        buttons.pack(fill="x", pady=(14, 0))
        self.test_button = RoundedButton(buttons, "Проверить соединение", self.test_connection,
                                         bg=PANEL_LIGHT, fg=TEXT, hover=PANEL_HOVER,
                                         pressed="#3a4558", width=170, height=38, font_size=9)
        self.test_button.pack(side="left")
        self.test_result = self._label(buttons, "", MUTED, 9)
        self.test_result.pack(side="left", padx=12)

        # параметры poller (если модуль их предоставляет)
        params = section("Параметры опроса")
        self.params_note = self._label(params, "", MUTED, 9)
        self.params_note.pack(anchor="w")
        described = []
        for attr, caption in (("POLL_INTERVAL", "Интервал опроса"),
                              ("MARK_CATEGORY", "Категория для писем"),
                              ("USER", "Пользователь по умолчанию"),
                              ("MAILBOX", "Общий ящик по умолчанию")):
            value = getattr(poller, attr, None)
            if value is not None:
                described.append(f"{caption}: {value}")
        ai_url = os.getenv("AI_BASE_URL") or getattr(ai_client, "BASE_URL", None) \
            or "из .env (AI_BASE_URL)"
        described.append(f"AI-шлюз: {ai_url}")
        self.params_note.configure(text="\n".join(described) or
                                   "Модули не публикуют дополнительных параметров.")

        # файлы данных
        files = section("Файлы данных")
        self.files_list = tk.Frame(files, bg=PANEL)
        self.files_list.pack(fill="x")
        file_refresh = RoundedButton(files, "Обновить сведения", self._update_files_info,
                                     bg=PANEL_LIGHT, fg=TEXT, hover=PANEL_HOVER,
                                     pressed="#3a4558", width=160, height=32, font_size=8)
        file_refresh.pack(anchor="w", pady=(12, 0))
        self._update_files_info()

        # справка
        help_box = section("Как это работает")
        help_text = (
            "1.  Укажите учётную запись и пароль на этой странице или в блоке подключения,\n"
            "     затем нажмите «Запустить» на странице Мониторинг.\n"
            "2.  Опрос выполняется раз в минуту; новые письма проверяются, обрабатываются\n"
            "     через ИИ и помечаются категорией. Письма не удаляются и не отправляются.\n"
            "3.  Журнал и статистика пишутся в папку профиля Windows (см. ниже); туда же\n"
            "     складываются экспорты. Файл work_statistics_view.csv — временная копия\n"
            "     для просмотра, её можно удалять.\n"
            "4.  Ctrl+F — быстрый поиск по журналу. Двойной клик по ячейке таблицы —\n"
            "     скопировать значение в буфер обмена."
        )
        self._label(help_box, help_text, MUTED, 9).pack(anchor="w")

    def _set_remember(self, value):
        self.settings["remember"] = value
        self._save_settings()

    def _update_files_info(self):
        for child in self.files_list.winfo_children():
            child.destroy()
        entries = (
            ("Журнал", LOG_FILE),
            ("Статистика", STATS_FILE),
            ("Резервная статистика", STATS_PENDING_FILE),
            ("Копия для просмотра", STATS_VIEW_FILE),
            ("Настройки интерфейса", SETTINGS_FILE),
        )
        for caption, path in entries:
            row = tk.Frame(self.files_list, bg=PANEL)
            row.pack(fill="x", pady=3)
            self._label(row, f"{caption}:", TEXT, 9).pack(side="left", padx=(0, 8))
            self._label(row, str(path), FAINT, 9, font=MONO_FONT).pack(side="left")
            self._label(row, _human_size(path), GREEN if path.exists() else FAINT,
                        9, "bold").pack(side="right")

    def test_connection(self):
        user = self.user_var.get().strip()
        password = self.password_var.get()
        if not user or not password:
            messagebox.showwarning("Нужен вход", "Для проверки введите USER и PASSWORD.",
                                   parent=self.root)
            return
        self.test_button.configure(state="disabled")
        self.test_result.configure(text="Проверяю…", fg=AMBER)

        def run():
            message = "✔ Соединение установлено"
            kind = "ok"
            try:
                checker = getattr(poller, "test_connection", None)
                if callable(checker):
                    checker(user, password, self.mailbox_var.get().strip())
                else:
                    module = __import__("exchangelib", fromlist=["Account"])
                    account = module.Account(primary_smtp_address=user, autodiscover=True,
                                            credentials=module.Credentials(username=user,
                                                                           password=password))
                    _ = folder_total(account.root.inbox)
            except ModuleNotFoundError:
                message = "exchangelib не установлен — соберите зависимости build_poller.bat"
                kind = "err"
            except Exception as error:  # noqa: BLE001
                message = f"✖ {error.__class__.__name__}: {error}"[:160]
                kind = "err"
            self._post("test_result", message, kind)

        def folder_total(folder):
            try:
                return folder.total_count
            except Exception:  # noqa: BLE001
                return 0

        threading.Thread(target=run, daemon=True, name="conn-test").start()

    # ══ компактный режим ══
    def _build_compact_ui(self):
        self.compact_frame = tk.Frame(self.root, bg=BG, padx=18, pady=16)
        top = tk.Frame(self.compact_frame, bg=BG)
        top.pack(fill="x", pady=(0, 12))
        self._label(top, "СОСТОЯНИЕ СЛУЖБ", MUTED, 8, "bold").pack(side="left", anchor="center")
        self.expand_button = RoundedButton(top, "⤢ Развернуть", self.show_full, bg=PANEL,
                                           fg=MUTED, hover=PANEL_HOVER, width=110, height=30,
                                           font_size=8)
        self.expand_button.pack(side="right")

        lights = tk.Frame(self.compact_frame, bg=BG)
        lights.pack(fill="both", expand=True, pady=(0, 12))
        (self.compact_mail_box, self.compact_mail_canvas, self.compact_mail_light,
         self.compact_mail_title, self.compact_mail_detail) = self._compact_indicator(lights, "ПОЧТА")
        self.compact_mail_box.pack(side="left", expand=True, fill="both", padx=(0, 6))
        (self.compact_ai_box, self.compact_ai_canvas, self.compact_ai_light,
         self.compact_ai_title, self.compact_ai_detail) = self._compact_indicator(lights, "ИИ")
        self.compact_ai_box.pack(side="left", expand=True, fill="both", padx=(6, 0))

        footer = tk.Frame(self.compact_frame, bg=BG)
        footer.pack(fill="x")
        self.compact_status = tk.Label(footer, text="Мониторинг остановлен", bg=BG, fg=MUTED,
                                       font=(UI_FONT, 8, "bold"), anchor="w")
        self.compact_status.pack(side="left", anchor="center")
        self.compact_count = tk.Label(footer, text="Опросов: 0", bg=BG, fg=MUTED,
                                      font=(UI_FONT, 8), anchor="e")
        self.compact_count.pack(side="right", anchor="center")
        buttons = tk.Frame(footer, bg=BG)
        buttons.pack(side="right", padx=(0, 12))
        self.compact_start = RoundedButton(buttons, "▶", self.start, bg=ACCENT, fg="white",
                                           hover="#8ca4ff", pressed="#6684f2", width=34,
                                           height=28, font_size=9, bold=True, radius=7)
        self.compact_start.pack(side="left", padx=(0, 5))
        self.compact_stop = RoundedButton(buttons, "■", self.stop, bg=PANEL_LIGHT, fg=TEXT,
                                          hover=PANEL_HOVER, pressed="#3a4558", width=34,
                                          height=28, font_size=8, radius=7, state="disabled")
        self.compact_stop.pack(side="left")
        self._update_compact_indicators()

    def _compact_indicator(self, parent, label):
        box = tk.Frame(parent, bg=PANEL, padx=12, pady=10, highlightthickness=1,
                       highlightbackground=BORDER)
        self._label(box, label, MUTED, 8, "bold").pack(fill="x", pady=(0, 4))
        content = tk.Frame(box, bg=PANEL)
        content.pack(fill="both", expand=True)
        canvas = tk.Canvas(content, width=48, height=48, bg=PANEL, highlightthickness=0)
        light = canvas.create_oval(4, 4, 44, 44, fill=AMBER, outline="")
        canvas.pack(side="left", padx=(0, 10), anchor="center")
        text = tk.Frame(content, bg=PANEL)
        text.pack(side="left", fill="both", expand=True, anchor="center")
        title = tk.Label(text, text="Ожидание", bg=PANEL, fg=AMBER,
                         font=(UI_FONT, 10, "bold"), anchor="w", justify="left", wraplength=130)
        title.pack(fill="x", anchor="w")
        detail = tk.Label(text, text="", bg=PANEL, fg=MUTED, font=(UI_FONT, 8), anchor="w",
                          justify="left", wraplength=130)
        detail.pack(fill="x", anchor="w", pady=(3, 0))
        return box, canvas, light, title, detail

    def show_compact(self):
        if self.compact:
            return
        self.compact = True
        self.shell.pack_forget()
        self.compact_frame.pack(fill="both", expand=True)
        self.root.geometry("480x270")
        self.root.minsize(440, 250)
        self.root.maxsize(620, 380)

    def show_full(self):
        if not self.compact:
            return
        self.compact = False
        self.compact_frame.pack_forget()
        self.shell.pack(fill="both", expand=True)
        self.root.geometry("1180x820")
        self.root.minsize(980, 680)
        self.root.maxsize(self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        self.log_view.refilter()

    def _set_compact_light(self, canvas, item, state):
        color = self._status_color(state)
        canvas.itemconfigure(item, fill=color)
        return color

    @staticmethod
    def _status_color(state):
        if state in OK_MAIL_STATES | OK_AI_STATES:
            return GREEN
        lowered = state.lower()
        if "ошиб" in lowered or state in {"Нет соединения", "Ошибка ответа",
                                          "Ошибка обращения", "Ошибка входа",
                                          "Ошибка запуска", "Ошибка соединения",
                                          "Ошибка опроса"}:
            return RED
        return AMBER

    def _update_compact_indicators(self):
        if not hasattr(self, "compact_mail_canvas"):
            return
        mail_color = self._set_compact_light(self.compact_mail_canvas,
                                             self.compact_mail_light, self.mail_state[0])
        ai_color = self._set_compact_light(self.compact_ai_canvas,
                                           self.compact_ai_light, self.ai_state[0])
        self.compact_mail_title.configure(text=self.mail_state[0], fg=mail_color)
        self.compact_mail_detail.configure(text=self.mail_state[1])
        self.compact_ai_title.configure(text=self.ai_state[0], fg=ai_color)
        self.compact_ai_detail.configure(text=self.ai_state[1])
        self.compact_status.configure(text=f"Почта · {self.mail_state[0]}", fg=mail_color)

    def _sync_compact_buttons(self, running):
        self.compact_start.configure(state="disabled" if running else "normal")
        self.compact_stop.configure(state="normal" if running else "disabled")

    # ══ журнал: загрузка истории ══
    def _prefill_log(self):
        if not self.settings.get("tail", True):
            return
        try:
            if LOG_FILE.exists():
                lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
                self.log_view.extend_lines(lines[-TAIL_LOAD_LINES:])
        except OSError:
            pass

    def reload_log_file(self):
        self.log_view.clear_view()
        self._prefill_log()
        self._append_log("Журнал перезагружен из файла.")

    def export_log(self):
        name = f"poller_export_{datetime.now():%Y%m%d_%H%M%S}.log"
        target = LOG_DIR / name
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            self.log_view.export_visible(target)
            os.startfile(str(LOG_DIR)) if sys.platform == "win32" else None
            self._append_log(f"Журнал экспортирован: {target}")
        except OSError as error:
            messagebox.showerror("Не удалось экспортировать", str(error), parent=self.root)

    def open_log(self):
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            if not LOG_FILE.exists():
                LOG_FILE.touch()
            os.startfile(str(LOG_FILE))
        except (OSError, AttributeError) as error:
            messagebox.showerror("Не удалось открыть лог", f"{error}\n\n{LOG_FILE}",
                                 parent=self.root)

    def open_statistics(self):
        try:
            STATS_VIEW_FILE.parent.mkdir(parents=True, exist_ok=True)
            rows = self._collect_stats_rows()
            fieldnames = list(getattr(poller, "WORK_STATISTICS_FIELDS", []) or
                              sorted({k for r in rows for k in r}))
            with open(STATS_VIEW_FILE, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            os.startfile(str(STATS_VIEW_FILE))
        except (OSError, AttributeError) as error:
            messagebox.showerror("Не удалось открыть статистику",
                                 f"{error}\n\n{STATS_VIEW_FILE}", parent=self.root)

    # ══ статусы и события ══
    def _post(self, kind, *values):
        self.events.put((kind, values))

    def _append_log(self, line):
        self._post("log", line)
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with LOG_FILE.open("a", encoding="utf-8") as stream:
                stream.write(f"{stamp} | {line}\n")
        except OSError:
            pass

    def _set_states(self, mail, ai):
        self.mail_state, self.ai_state = mail, ai
        self._update_dashboard()
        self._update_compact_indicators()

    def _update_dashboard(self):
        for key, state in (("mail", self.mail_state), ("ai", self.ai_state)):
            card = self.metric_cards[key]
            color = self._status_color(state[0])
            dot, item = card["dot"]
            dot.itemconfigure(item, fill=color)
            card["value"].configure(text=state[0], fg=color)
            card["detail"].configure(text=state[1])
        self.metric_cards["polls"]["value"].configure(text=str(self.poll_count))
        self.metric_cards["processed"]["value"].configure(
            text=str(self.processed_total),
            fg=RED if self.error_total else TEXT)
        self.metric_cards["processed"]["detail"].configure(
            text=f"ошибок за сеанс: {self.error_total}" if self.error_total
            else "ошибок за сеанс: 0")
        running_color = GREEN if self.running else FAINT
        self.run_badge.configure(text="● РАБОТАЕТ" if self.running else "● НЕ ЗАПУЩЕН",
                                 fg=running_color)
        self.side_status_label.configure(
            text="Опрос активен" if self.running else "Не запущен", fg=running_color)
        dot = self.side_status_dot
        dot.delete("all")
        dot.create_oval(1, 1, 9, 9, fill=running_color, outline="")

    def _pump_queue(self, wait=None):
        """Обрабатывает очередь событий; wait — секунд, сколько ждать новое событие.

        Используется вне mainloop (тесты/скрипты), чтобы дождаться событий
        от рабочего потока без кручения update()."""
        if wait is not None:
            try:
                kind, values = self.events.get(timeout=wait)
                self._process_events_once(kind=kind, values=values)
            except queue.Empty:
                return False
        self._process_events_once()
        return True

    def _process_events(self):
        self._process_events_once()
        self.root.after(100, self._process_events)

    def _process_events_once(self, kind=None, values=None):
        batch_logs = []
        latest = {}
        while True:
            if kind is not None:
                pending, kind, values = (kind, values), None, None
            else:
                try:
                    pending = self.events.get_nowait()
                except queue.Empty:
                    break
            kind, values = pending
            if kind == "log":
                batch_logs.append(values[0])
            elif kind == "mail":
                latest["mail"] = (values[0], values[1])
                if "ошиб" in values[0].lower() or values[0].startswith("Ошибка"):
                    self.error_total += 1
            elif kind == "ai":
                latest["ai"] = (values[0], values[1])
                if "ошиб" in values[0].lower() or values[0].startswith("Ошибка"):
                    self.error_total += 1
            elif kind == "count":
                self.poll_count = values[0]
                self.metric_cards["polls"]["spark"].push(self.poll_count)
                self.compact_count.configure(text=f"Опросов: {self.poll_count}")
            elif kind == "result":
                item = values[0]
                self.processed_total += 1
                if not item.get("ok"):
                    self.error_total += 1
                self.recent_results.insert(0, item)
                self.recent_results = self.recent_results[:12]
                self.metric_cards["processed"]["spark"].push(self.processed_total)
                self._render_recent()
            elif kind == "stats_loaded":
                self._apply_stats(values[0])
            elif kind == "stats_error":
                self.stats_source_label.configure(text=f"ошибка чтения: {values[0]}"[:80])
            elif kind == "test_result":
                self.test_button.configure(state="normal")
                self.test_result.configure(text=values[0],
                                           fg=GREEN if values[1] == "ok" else RED)
            elif kind == "finished":
                self.running = False
                self.start_button.configure(state="normal")
                self.stop_button.configure(state="disabled")
                self._sync_compact_buttons(False)
                poller.PASSWORD = None
                self.password_var.set("")
                if self.mail_state[0] not in {"Ошибка входа", "Ошибка запуска",
                                              "Ошибка соединения", "Нет соединения",
                                              "Ошибка опроса"}:
                    self.mail_state = ("Остановлен", "Опрос остановлен.")
                if self.ai_state[0] == "Работает":
                    self.ai_state = ("Ожидание", self.ai_state[1])
                latest = {}
                self._update_dashboard()
                self._update_compact_indicators()
                self.compact_status.configure(text="Остановлен")
        if batch_logs:
            self.log_view.extend_lines(batch_logs)
        if "mail" in latest or "ai" in latest:
            self._set_states(latest.get("mail", self.mail_state),
                             latest.get("ai", self.ai_state))
            status_color = self._status_color(self.mail_state[0])
            self.compact_status.configure(text=self.mail_state[0], fg=status_color)

    def _tick_clock(self):
        now = datetime.now()
        self.clock_label.configure(text=now.strftime("%H:%M:%S"))
        self.date_label.configure(text=now.strftime("%A, %d %B %Y").capitalize())
        if self.running:
            elapsed = (now - self.session_started).total_seconds()
            self.session_label.configure(text=f"Сеанс: {_fmt_duration(elapsed)}")
            remaining = 60 - int(elapsed % 60)
            self.next_poll_label.configure(text=f"Следующий опрос через ~{remaining} с")
        self.root.after(1000, self._tick_clock)

    # ══ запуск / остановка ══
    def start(self):
        user = self.user_var.get().strip()
        password = self.password_var.get()
        mailbox = self.mailbox_var.get().strip()
        if not user or not password:
            if self.compact:
                self.show_full()
            self.show_page("settings")
            messagebox.showwarning(
                "Нужен вход",
                "Введите USER и PASSWORD для доступа к почте.\n"
                "Поля находятся на странице «Настройки» (блок Подключение).",
                parent=self.root)
            return
        if self.worker and self.worker.is_alive():
            return

        self.settings["remember"] = self.settings.get("remember", True)
        self._save_settings()

        poller.USER = user
        poller.PASSWORD = password
        poller.MAILBOX = mailbox
        self.stop_event = threading.Event()
        self.running = True
        self.session_started = datetime.now()
        self.poll_count = 0
        self.processed_total = 0
        self.error_total = 0
        self.recent_results = []
        self._render_recent()
        self._set_states(("Подключение…", "Устанавливаю защищённое соединение с Exchange."),
                         ("Ожидание", "Статус обновится при первой попытке обращения к ИИ."))
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self._sync_compact_buttons(True)
        self._update_dashboard()
        self._append_log("Запуск опроса из графического интерфейса.")

        def run():
            def record_callback(record):
                self._post("result", record)

            poller.configure_runtime(
                user, password, mailbox, self.stop_event,
                log_callback=lambda line: self._append_log(line),
                mail_callback=lambda status, detail: self._post("mail", status, detail),
                ai_callback=lambda status, detail: self._post("ai", status, detail),
                poll_callback=lambda count: self._post("count", count),
                record_callback=record_callback,
            )
            ai_client.set_log_callback(lambda line: self._append_log(line))
            try:
                result = poller.main()
                if result:
                    self._post("mail", "Ошибка запуска", "Смотрите подробности в журнале.")
            except Exception as error:  # noqa: BLE001
                self._append_log(f"Ошибка приложения: {error.__class__.__name__}: {error}")
                self._post("mail", "Ошибка запуска", str(error))
            finally:
                poller.PASSWORD = None
                self._post("finished")

        self.worker = threading.Thread(target=run, name="poller-worker", daemon=True)
        self.worker.start()

    def stop(self):
        if self.stop_event:
            self.stop_event.set()
            self.stop_button.configure(state="disabled")
            self.compact_stop.configure(state="disabled")
            self._append_log("Запрошена остановка. Завершается текущая операция.")

    # ══ закрытие ══
    def _on_close(self):
        self._save_settings()
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("Выход", "Остановить опрос и закрыть приложение?",
                                       parent=self.root):
                return
            if self.stop_event:
                self.stop_event.set()
            self.root.after(250, self._wait_for_worker)
            return
        self.root.destroy()

    def _wait_for_worker(self):
        if self.worker and self.worker.is_alive():
            self.root.after(250, self._wait_for_worker)
        else:
            self.root.destroy()


def main():
    root = tk.Tk()
    PollerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
