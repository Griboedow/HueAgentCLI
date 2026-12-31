"""Small Windows desktop control panel sharing the secure Hue Agent client."""
from __future__ import annotations

import argparse
import queue
import threading
import tkinter as tk
from tkinter import ttk

from . import hue_agent as hue


class Panel(ttk.Frame):
    def __init__(self, master, client=None, *, auto_refresh=True):
        super().__init__(master, padding=18)
        self.master = master
        self.client = client
        self.work = queue.Queue()
        self.busy = False
        self.items = {}
        self.mode = tk.StringVar(value="lights")
        self.msg = tk.StringVar(value="Ready")
        self.brightness = tk.StringVar(value="50")
        self.temperature = tk.StringVar(value="3000")
        self.pack(fill="both", expand=True)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        ttk.Label(self, text="Hue desktop control", font=("Segoe UI", 19, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 12))
        top = ttk.Frame(self)
        top.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        for mode, label in (("lights", "Lights"), ("rooms", "Rooms"), ("scenes", "Scenes")):
            ttk.Radiobutton(top, text=label, value=mode, variable=self.mode,
                            command=self.refresh).pack(side="left", padx=(0, 12))
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right")

        box = ttk.Frame(self)
        box.grid(row=2, column=0, sticky="nsew")
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(box, columns=("name", "room", "power", "level"), show="headings", selectmode="browse")
        for col, label, width in (
            ("name", "Name", 210), ("room", "Room", 130), ("power", "Power", 65), ("level", "Level", 70)
        ):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=55, stretch=col in {"name", "room"})
        self.tree.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        bar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.bind("<<TreeviewSelect>>", self.selected)

        controls = ttk.LabelFrame(self, text="Selected item", padding=10)
        controls.grid(row=3, column=0, sticky="ew", pady=12)
        self.controls = []
        self.on = ttk.Button(controls, text="On", command=lambda: self.apply(power=True))
        self.on.grid(row=0, column=0, padx=4, pady=4)
        self.off = ttk.Button(controls, text="Off", command=lambda: self.apply(power=False))
        self.off.grid(row=0, column=1, padx=4, pady=4)
        self.recall = ttk.Button(controls, text="Activate scene", command=self.activate)
        self.recall.grid(row=0, column=2, padx=4, pady=4)
        ttk.Label(controls, text="Brightness (%)").grid(row=1, column=0, sticky="w")
        ttk.Entry(controls, textvariable=self.brightness, width=8).grid(row=1, column=1, sticky="w")
        self.apply_brightness = ttk.Button(controls, text="Set level", command=self.set_level)
        self.apply_brightness.grid(row=1, column=2, sticky="w", padx=4, pady=4)
        ttk.Label(controls, text="Temperature (K)").grid(row=2, column=0, sticky="w")
        ttk.Entry(controls, textvariable=self.temperature, width=8).grid(row=2, column=1, sticky="w")
        self.apply_temp = ttk.Button(controls, text="Set temperature", command=self.set_temperature)
        self.apply_temp.grid(row=2, column=2, sticky="w", padx=4, pady=4)
        self.controls = [self.on, self.off, self.recall, self.apply_brightness, self.apply_temp]
        ttk.Label(self, textvariable=self.msg, wraplength=480).grid(row=4, column=0, sticky="w")
        self.selected()
        self.master.after(100, self.poll)
        if auto_refresh:
            self.master.after(50, self.refresh)

    def start(self, fn, done, message):
        if self.busy:
            self.msg.set("Please wait for the previous request.")
            return
        self.busy = True
        self.msg.set(message)
        self.selected()

        def run():
            try:
                if self.client is None:
                    self.client = hue.Client(hue.load_config())
                self.work.put((done, fn(), None))
            except hue.HueError as exc:
                self.work.put((done, None, str(exc)))
            except (OSError, KeyError, ValueError, TypeError):
                self.work.put((done, None, "Operation failed. Check Bridge connection."))

        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        try:
            while True:
                done, result, error = self.work.get_nowait()
                self.busy = False
                if error:
                    self.msg.set(error)
                else:
                    done(result)
                self.selected()
        except queue.Empty:
            pass
        self.master.after(100, self.poll)

    def refresh(self):
        mode = self.mode.get()

        def show(rows):
            if mode != self.mode.get():
                self.refresh()
                return
            selected = self.get_item()
            previous_id = selected["id"] if selected else None
            self.items = {r["id"]: r for r in rows}
            self.tree.delete(*self.tree.get_children())
            for row in rows:
                room = ", ".join(row.get("rooms") or []) or row.get("room") or ""
                state = row.get("on")
                level = row.get("brightness")
                self.tree.insert("", "end", iid=row["id"], values=(
                    row["name"], room, ("On" if state else "Off") if state is not None else "",
                    f"{level:.0f}%" if level is not None else "",
                ))
            if previous_id in self.items:
                self.tree.selection_set(previous_id)
            self.msg.set(f"Connected • {len(rows)} {mode}")

        self.start(lambda: hue.catalog(self.client, mode), show, "Reading Bridge…")

    def get_item(self):
        selected = self.tree.selection()
        return self.items.get(selected[0]) if selected else None

    def selected(self, event=None):
        row = self.get_item()
        scene = self.mode.get() == "scenes"
        enabled = row is not None and not self.busy
        for button in (self.on, self.off):
            button.configure(state="normal" if enabled and not scene else "disabled")
        self.recall.configure(state="normal" if enabled and scene else "disabled")
        self.apply_brightness.configure(
            state="normal" if enabled and not scene and row.get("brightness") is not None else "disabled"
        )
        self.apply_temp.configure(
            state="normal" if enabled and not scene and row.get("supports_color_temperature") else "disabled"
        )
        if event is not None and row:
            if row.get("brightness") is not None:
                self.brightness.set(f"{row['brightness']:.0f}")
            if row.get("mirek"):
                self.temperature.set(str(round(1_000_000 / row["mirek"])))

    def apply(self, *, power=None, brightness=None, kelvin=None):
        row = self.get_item()
        if row is None or self.mode.get() == "scenes":
            return
        key = "light" if self.mode.get() == "lights" else "room"
        args = argparse.Namespace(light=None, room=None, power=power, brightness=brightness,
                                  kelvin=kelvin, apply=True)
        setattr(args, key, row["id"])
        self.start(lambda: hue.plan_set(self.client, args), lambda _: self.refresh(),
                   f"Applying to {row['name']}…")

    def set_level(self):
        try:
            value = float(self.brightness.get())
        except ValueError:
            self.msg.set("Enter a number from 1 to 100.")
            return
        self.apply(brightness=value)

    def set_temperature(self):
        try:
            value = int(self.temperature.get())
        except ValueError:
            self.msg.set("Enter a temperature from 2000 to 6500 K.")
            return
        self.apply(kelvin=value)

    def activate(self):
        row = self.get_item()
        if self.mode.get() != "scenes" or row is None:
            return
        args = argparse.Namespace(scene=row["id"], room=None, apply=True)
        self.start(lambda: hue.plan_scene(self.client, args),
                   lambda _: self.msg.set("Bridge accepted the scene command."),
                   f"Activating {row['name']}…")


def main():
    root = tk.Tk()
    root.title("Hue Agent – local lighting")
    root.geometry("630x565")
    root.minsize(520, 465)
    Panel(root)
    root.mainloop()


if __name__ == "__main__":
    main()
