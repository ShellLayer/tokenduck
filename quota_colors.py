"""Taskbar progress colors and the display settings picker."""

import re
import tkinter as tk
from tkinter import colorchooser, ttk


# Provider order is Codex, Kimi, GLM, Antigravity.
SCHEMES = {
    "classic": ("经典", ("#58bc83", "#6caaff", "#bd9aff", "#52d6da"), ("#24855b", "#2f6fc6", "#8355bd", "#007d85")),
    "coast": ("海岸", ("#68bfff", "#62d3bd", "#e6cd78", "#b7a2ff"), ("#217bb5", "#087e72", "#816a16", "#7052ad")),
    "garden": ("花园", ("#ed9ebe", "#aecb78", "#9eaaff", "#6bd7c8"), ("#a64073", "#5a791f", "#555fb4", "#087569")),
    "slate": ("石墨", ("#ccdae5", "#92b4cb", "#b7a9c8", "#8bc3b4"), ("#405364", "#446e85", "#715c80", "#376e60")),
}


def blend(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def contrast_text_color(bg):
    r, g, b = (int(bg[i:i + 2], 16) for i in (1, 3, 5))
    return "#1b1b1b" if 0.299 * r + 0.587 * g + 0.114 * b >= 128 else "#ffffff"


def valid_custom(colors):
    return (isinstance(colors, (tuple, list)) and len(colors) in (3, 4) and
            all(isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color) for color in colors))


def _luminance(color):
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
    return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def _readable_color(color, bg_lum):
    # Keep the chosen ink wherever possible, tinting only for a low-contrast taskbar.
    black_contrast = (bg_lum + 0.05) / 0.05
    white_contrast = 1.05 / (bg_lum + 0.05)
    target = "#000000" if black_contrast >= white_contrast else "#ffffff"
    for step in range(21):
        ink = color if step == 0 else blend(color, target, step / 20)
        lo, hi = sorted((bg_lum, _luminance(ink)))
        if (hi + 0.05) / (lo + 0.05) >= 3:
            return ink
    return target


def quota_palette(bg, scheme="classic", custom=()):
    light = contrast_text_color(bg) != "#ffffff"
    if scheme == "custom" and valid_custom(custom):
        lum = _luminance(bg)
        if len(custom) == 3:
            custom = (*custom, SCHEMES["classic"][2 if light else 1][3])
        providers = tuple(_readable_color(color, lum) for color in custom)
    else:
        providers = SCHEMES.get(scheme, SCHEMES["classic"])[2 if light else 1]
    return {"providers": providers, "warning": "#9c640c" if light else "#e5b366",
            "critical": "#c9434e" if light else "#ef8586"}


class PalettePicker(ttk.Frame):
    def __init__(self, parent, bg, scheme, custom, on_change=None):
        super().__init__(parent)
        self.taskbar_bg = bg
        self.on_change = on_change
        self.scheme = tk.StringVar(self, value=scheme)
        self.custom = list(custom)
        if len(self.custom) == 3:
            self.custom.append(quota_palette(bg)["providers"][3])
        self.choices, self.swatches = {}, []
        self._images = []
        for column, (value, label) in enumerate(
                [(key, item[0]) for key, item in SCHEMES.items()] + [("custom", "自定义")]):
            button = ttk.Radiobutton(self, text=label, variable=self.scheme, value=value,
                                     style="Toolbutton", compound="top", command=self.preview)
            button.grid(row=0, column=column, sticky="ew", padx=(0, 3))
            self.columnconfigure(column, weight=1, uniform="scheme")
            self.choices[value] = button
        row = ttk.Frame(self)
        row.grid(row=1, column=0, columnspan=5, sticky="w", pady=(7, 0))
        for index, name in enumerate(("Codex", "Kimi", "GLM", "AGY")):
            button = ttk.Button(row, text=name, compound="left", command=lambda i=index: self.pick(i))
            button.pack(side="left", padx=(0, 4))
            self.swatches.append(button)
        self.preview()

    def _sample(self, colors):
        unit = max(8, round(self.winfo_fpixels("0.13i")))
        image = tk.PhotoImage(master=self, width=unit * len(colors) + 2, height=unit)
        image.put(self.taskbar_bg, to=(0, 0, image.width(), unit))
        for i, color in enumerate(colors):
            image.put(color, to=(2 + i * unit, 2, (i + 1) * unit, unit - 2))
        self._images.append(image)
        return image

    def preview(self):
        if self.scheme.get() == "custom" and not valid_custom(self.custom):
            self.custom = list(quota_palette(self.taskbar_bg)["providers"])
        self._images.clear()
        for value, button in self.choices.items():
            colors = quota_palette(self.taskbar_bg, value, self.custom)["providers"]
            button.configure(image=self._sample(colors))
        colors = quota_palette(self.taskbar_bg, self.scheme.get(), self.custom)["providers"]
        for color, button in zip(colors, self.swatches):
            button.configure(image=self._sample([color]))
        if self.on_change:
            self.on_change(self.scheme.get(), list(self.custom))

    def pick(self, index):
        scheme = self.scheme.get()
        colors = (list(self.custom) if scheme == "custom" and valid_custom(self.custom) else
                  list(quota_palette(self.taskbar_bg, scheme)["providers"]))
        name = self.swatches[index].cget("text")
        _, chosen = colorchooser.askcolor(colors[index], parent=self.winfo_toplevel(),
                                          title=f"{name} 进度条颜色")
        if chosen:
            colors[index] = chosen.lower()
            self.custom = colors
            self.scheme.set("custom")
            self.preview()

    def destroy(self):
        super().destroy()
        self._images.clear()
        self.choices.clear()
        self.swatches.clear()
        self.scheme = None
        self.on_change = None
