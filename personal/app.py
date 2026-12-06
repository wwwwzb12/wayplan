"""Local RoutePilot desktop form. The planner runs off Tk's UI thread."""

from __future__ import annotations

from datetime import date, timedelta
from queue import Empty, Queue
import sys
from threading import Thread
import tkinter as tk
from tkinter import messagebox, ttk

from personal.service import Query, QueryError, QueryResult, china_today, run_query


MODES = {
    "离线中转演示": "transfer-demo",
    "离线城市模拟": "mock",
    "真实单区间 · 聚合": "juhe",
    "真实候选 · 聚合": "juhe-auto",
}
MODE_NOTES = {
    "transfer-demo": "合成数据：长沙、武汉、郑州、北京。车次、票价和余票均为演示，不可用于购票。",
    "mock": "合成数据：覆盖更多城市，仍是模拟时刻表，不代表真实车次、价格或余票。",
    "juhe": "仅查询本次出发地到目的地的单区间，站点映射覆盖有限。最多发出 1 次请求，不回退模拟。",
    "juhe-auto": "以有限拓扑发现中转候选，最多发出 1 次请求，通常只取得首个直达区间。不回退模拟。",
}
LIVE_MODES = {"juhe", "juhe-auto"}
PREFERENCES = {"综合推荐": "balanced", "总耗时最短": "fastest", "总票价最低": "cheapest"}

BACKGROUND = "#eef2f6"
PAPER = "#ffffff"
INK = "#172a39"
MUTED = "#4c6170"
ACCENT = "#12695b"
FONT = "Microsoft YaHei UI"


class RoutePilotApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.busy = False
        self.confirming = False
        self.results: Queue[QueryResult | str] = Queue()
        self.controls: list[tuple[ttk.Widget, str]] = []

        root.title("RoutePilot · 个人铁路路线规划")
        root.geometry("1040x670")
        root.minsize(820, 580)
        root.configure(background=BACKGROUND)
        root.protocol("WM_DELETE_WINDOW", self._close)
        root.bind("<Control-Return>", self._submit)

        self.origin = tk.StringVar(value="长沙")
        self.destination = tk.StringVar(value="北京")
        self.departure = tk.StringVar(value=(china_today() + timedelta(days=1)).isoformat())
        self.budget = tk.StringVar(value="500")
        self.transfers = tk.StringVar(value="1")
        self.preference = tk.StringVar(value="综合推荐")
        self.mode = tk.StringVar(value="离线中转演示")
        self.key = tk.StringVar()
        self.note = tk.StringVar()
        self.status = tk.StringVar(value="填写条件后，点击「查询路线」。")
        self.result_label = tk.StringVar(value="查询结果")

        self._styles()
        self._layout()
        self._change_mode()

    def _styles(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure(".", font=(FONT, 10), foreground=INK)
        style.configure("Panel.TFrame", background=PAPER)
        style.configure("Panel.TLabel", background=PAPER)
        style.configure("Section.TLabel", background=PAPER, font=(FONT, 13, "bold"))
        style.configure("Note.TLabel", background=PAPER, foreground=MUTED)
        style.configure("Title.TLabel", background=BACKGROUND, foreground=INK, font=(FONT, 23, "bold"))
        style.configure("Caption.TLabel", background=BACKGROUND, foreground=MUTED)
        style.configure("Action.TButton", padding=(12, 7), background=ACCENT, foreground=PAPER)
        style.map("Action.TButton", background=[("disabled", "#cbd7dc"), ("active", "#0e574c")],
                  foreground=[("disabled", MUTED)])

    def _layout(self) -> None:
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(1, weight=1)
        header = tk.Frame(self.root, background=BACKGROUND)
        self.header = header
        header.grid(row=0, column=0, columnspan=2, sticky="ew", padx=20, pady=(17, 12))
        ttk.Label(header, text="RoutePilot 个人版", style="Title.TLabel").pack(anchor="w")
        ttk.Label(header, text="按时间、预算与中转条件比较铁路路线", style="Caption.TLabel").pack(anchor="w")

        form = ttk.Frame(self.root, style="Panel.TFrame", padding=16)
        self.form = form
        form.grid(row=1, column=0, sticky="nsew", padx=(20, 10), pady=(0, 16))
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="行程条件", style="Section.TLabel").grid(row=0, column=0, columnspan=2, sticky="w",
                                                                     pady=(0, 12))
        self._field(form, 1, "出发城市", ttk.Entry(form, textvariable=self.origin, width=21))
        self._field(form, 2, "目的城市", ttk.Entry(form, textvariable=self.destination))
        swap = ttk.Button(form, text="互换城市", command=self._swap)
        swap.grid(row=3, column=1, sticky="w", pady=(0, 6))
        self.controls.append((swap, "normal"))
        self._field(form, 4, "日期", ttk.Entry(form, textvariable=self.departure))
        self._field(form, 5, "预算（元）", ttk.Entry(form, textvariable=self.budget))
        self._field(form, 6, "最多中转", ttk.Combobox(form, textvariable=self.transfers, values=("0", "1", "2")),
                    "readonly")
        self._field(form, 7, "排序偏好", ttk.Combobox(form, textvariable=self.preference,
                                                       values=tuple(PREFERENCES)), "readonly")
        mode_box = ttk.Combobox(form, textvariable=self.mode, values=tuple(MODES))
        self._field(form, 8, "数据模式", mode_box, "readonly")
        mode_box.bind("<<ComboboxSelected>>", self._change_mode)
        ttk.Label(form, text="日期格式 YYYY-MM-DD，预算留空不限。", style="Note.TLabel", wraplength=275).grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(4, 6))
        ttk.Label(form, textvariable=self.note, style="Note.TLabel", wraplength=275, justify="left").grid(
            row=10, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self.key_frame = ttk.Frame(form, style="Panel.TFrame")
        self.key_frame.grid(row=11, column=0, columnspan=2, sticky="ew")
        self.key_frame.columnconfigure(1, weight=1)
        self._field(self.key_frame, 0, "临时 Key", ttk.Entry(self.key_frame, textvariable=self.key, show="•"))
        ttk.Label(self.key_frame, text="留空使用 JUHE_API_KEY；不保存输入。", style="Note.TLabel",
                  wraplength=275).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 5))
        self.query_button = ttk.Button(form, text="查询路线", style="Action.TButton", command=self._submit)
        self.query_button.grid(row=12, column=0, columnspan=2, sticky="ew", pady=(5, 0))

        output = ttk.Frame(self.root, style="Panel.TFrame", padding=16)
        output.grid(row=1, column=1, sticky="nsew", padx=(0, 20), pady=(0, 16))
        output.columnconfigure(0, weight=1)
        output.rowconfigure(1, weight=1)
        ttk.Label(output, textvariable=self.result_label, style="Section.TLabel").grid(row=0, column=0, sticky="w",
                                                                                       pady=(0, 9))
        self.copy_button = ttk.Button(output, text="复制结果", command=self._copy, state="disabled")
        self.copy_button.grid(row=0, column=1, sticky="e", pady=(0, 9))
        self.result = tk.Text(output, wrap="word", borderwidth=0, highlightthickness=1, highlightbackground="#d7e2e8",
                              background="#f8fafc", foreground=INK, font=(FONT, 10), padx=12, pady=10,
                              spacing3=3, takefocus=True)
        self.result.grid(row=1, column=0, columnspan=2, sticky="nsew")
        scroll = ttk.Scrollbar(output, orient="vertical", command=self.result.yview)
        scroll.grid(row=1, column=2, sticky="ns")
        self.result.configure(yscrollcommand=scroll.set)
        self.result.bind("<Control-a>", self._select_all)
        ttk.Label(output, textvariable=self.status, style="Note.TLabel", wraplength=475).grid(
            row=2, column=0, columnspan=3, sticky="ew", pady=(9, 0))
        self._write("试试默认的「长沙 → 北京」，即可查看离线中转演示。\n\n真实查询需要切换数据模式，并确认本次联网。",
                    copyable=False)

    def _field(self, form: ttk.Frame, row: int, label: str, widget: ttk.Widget, state: str = "normal") -> None:
        ttk.Label(form, text=label, style="Panel.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 9), pady=4)
        widget["state"] = state
        widget.grid(row=row, column=1, sticky="ew", pady=4)
        self.controls.append((widget, state))

    def _swap(self) -> None:
        first, second = self.origin.get(), self.destination.get()
        self.origin.set(second)
        self.destination.set(first)

    def _change_mode(self, event: tk.Event | None = None) -> None:
        provider = MODES[self.mode.get()]
        self.note.set(MODE_NOTES[provider])
        if provider in LIVE_MODES:
            self.key_frame.grid()
        else:
            self.key.set("")
            self.key_frame.grid_remove()
        self.root.update_idletasks()
        # Keep the action visible when the user switches to the taller live form.
        min_height = self.header.winfo_reqheight() + self.form.winfo_reqheight() + 45
        self.root.minsize(820, max(580, min_height))

    def _submit(self, event: tk.Event | None = None) -> str:
        if self.busy or self.confirming:
            return "break"
        origin, destination = self.origin.get().strip(), self.destination.get().strip()
        day = self.departure.get().strip()
        if not origin or not destination or origin == destination:
            self.status.set("请填写两个不同的城市。")
            return "break"
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError:
            self.status.set("请填写有效日期，格式为 YYYY-MM-DD。")
            return "break"
        provider = MODES[self.mode.get()]
        query = Query(origin_city=origin, destination_city=destination, departure_date=day,
                      budget=self.budget.get().strip(), max_transfers=int(self.transfers.get()),
                      preference=PREFERENCES[self.preference.get()], provider=provider)
        live = provider in LIVE_MODES
        if live:
            self.confirming = True
            try:
                allowed = messagebox.askyesno(
                    "确认本次真实查询",
                    f"向聚合数据查询 {origin} → {destination}，出发日期 {day}。\n\n"
                    "最多发出 1 次 HTTP 请求，可能消耗供应商额度。是否继续？",
                    default=messagebox.NO, parent=self.root,
                )
            finally:
                self.confirming = False
            if not allowed:
                self.status.set("已取消本次联网查询。")
                return "break"

        api_key = (self.key.get().strip() or None) if live else None
        self.key.set("")
        self._set_busy(True)
        self.result_label.set("查询结果 · 聚合数据" if live else "查询结果 · 离线模拟")
        self.status.set("正在查询，请稍候。")
        self._write(f"正在处理 {origin} → {destination} · {day}…", copyable=False)
        Thread(target=self._work, args=(query, live, api_key), daemon=True).start()
        self.root.after(70, self._poll, live)
        return "break"

    def _work(self, query: Query, live_confirmed: bool, api_key: str | None) -> None:
        try:
            result = run_query(query, live_confirmed=live_confirmed, api_key=api_key)
            self.results.put(result)
        except QueryError as error:
            details = str(error)
            self.results.put(details.replace(api_key, "[已隐藏]") if api_key else details)
        except Exception:
            self.results.put("查询未能完成。请检查本地运行环境或稍后手动重试。")

    def _poll(self, live: bool) -> None:
        try:
            result = self.results.get_nowait()
        except Empty:
            self.root.after(70, self._poll, live)
            return
        self._set_busy(False)
        if isinstance(result, str):
            self._write(result)
            self.status.set("查询未完成，详见说明。")
            return
        prefix = "" if live else "【离线模拟】不代表真实车次、票价或余票。\n\n"
        self._write(prefix + result.text)
        if result.exit_code == 0:
            self.status.set("查询完成。请查看结果的数据来源与覆盖说明。")
        elif result.exit_code == 1:
            self.status.set("结果有限或本次条件未找到路线，详见说明。")
        else:
            self.status.set("查询未完成，详见说明。")

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for control, state in self.controls:
            control["state"] = "disabled" if busy else state
        self.query_button.configure(state="disabled" if busy else "normal")

    def _write(self, content: str, *, copyable: bool = True) -> None:
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", content)
        self.result.configure(state="disabled")
        self.result.yview_moveto(0)
        self.copy_button.configure(state="normal" if copyable else "disabled")

    def _copy(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.result.get("1.0", "end-1c"))
        self.status.set("结果已复制。")

    def _select_all(self, event: tk.Event) -> str:
        self.result.tag_add("sel", "1.0", "end-1c")
        return "break"

    def _close(self) -> None:
        if self.busy:
            self.status.set("当前查询仍在进行，完成后即可关闭。")
            return
        self.key.set("")
        self.root.destroy()


def main() -> int:
    try:
        root = tk.Tk()
    except tk.TclError:
        print("无法打开 RoutePilot 窗口。请在桌面环境下使用带 Tkinter 的 Python 3.11 或更新版本。",
              file=sys.stderr)
        return 1
    RoutePilotApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
