#!/usr/bin/env python3
# MCE OLED Toolset [EDITOR]
import math, struct, tkinter as tk
from tkinter import filedialog, messagebox, ttk
import numpy as np
from PIL import Image, ImageFilter, ImageTk
import sys, os

def resource_path(relative):
    base = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)

# REQUIREMENTS
# Pillow (PIL): For image manipulation (pip install Pillow).
# NumPy: For high-speed matrix calculations and image processing (pip install numpy).
# TkinterDnD2 (Optional): For drag-and-drop support (pip install tkinterdnd2).
# pip install pillow numpy tkinterdnd2
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except ImportError:
    HAS_DND = False

# Target format constants
OUT_W, OUT_H  = 128, 64
COLOR_TABLE   = bytes([0x00, 0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF])
BITMAP_BYTES  = OUT_W * OUT_H // 8          # 1024
BIN_SIZE      = len(COLOR_TABLE) + BITMAP_BYTES  # 1032

_BAYER4 = np.array([
    [ 0, 8, 2, 10], [12, 4, 14, 6], [ 3, 11, 1, 9], [15, 7, 13, 5]
], dtype=np.float32)

# Helper Algorithms
def to_gray(arr: np.ndarray, rw: float, gw: float, bw: float) -> np.ndarray:
    rw_n, gw_n, bw_n = rw/255, gw/255, bw/255
    s = rw_n + gw_n + bw_n
    if s <= 0: rw_n, gw_n, bw_n, s = 0.299, 0.587, 0.114, 1.0
    gray = (rw_n/s * arr[..., 0].astype(np.float32)
          + gw_n/s * arr[..., 1].astype(np.float32)
          + bw_n/s * arr[..., 2].astype(np.float32))
    return np.clip(gray, 0, 255).astype(np.uint8)

def apply_levels(g: np.ndarray, blk: int, wht: int, gamma: float) -> np.ndarray:
    span = max(1, wht - blk)
    v = np.clip((g.astype(np.float32) - blk) / span, 0.0, 1.0)
    if abs(gamma - 1.0) > 1e-4:
        v = np.power(v, 1.0 / max(0.01, gamma))
    return np.clip(v * 255, 0, 255).astype(np.uint8)

def apply_atkinson(g: np.ndarray, threshold: int) -> np.ndarray:
    h, w = g.shape
    work = g.astype(np.float32)
    out = np.zeros((h, w), dtype=np.uint8)
    for y in range(h):
        for x in range(w):
            old = work[y, x]
            new = 255.0 if old >= threshold else 0.0
            out[y, x] = int(new)
            err = (old - new) / 8
            if x+1 < w: work[y, x+1] += err
            if x+2 < w: work[y, x+2] += err
            if y+1 < h:
                if x-1 >= 0: work[y+1, x-1] += err
                work[y+1, x] += err
                if x+1 < w: work[y+1, x+1] += err
            if y+2 < h: work[y+2, x] += err
    return out

def apply_floyd_steinberg(g: np.ndarray, threshold: int) -> np.ndarray:
    h, w = g.shape
    work = g.astype(np.float32)
    out = np.zeros((h, w), dtype=np.uint8)
    for y in range(h):
        for x in range(w):
            old = work[y, x]
            new = 255.0 if old >= threshold else 0.0
            out[y, x] = int(new)
            err = old - new
            if x+1 < w: work[y, x+1] += err * 7/16
            if y+1 < h:
                if x > 0: work[y+1, x-1] += err * 3/16
                work[y+1, x] += err * 5/16
                if x+1 < w: work[y+1, x+1] += err * 1/16
    return out

def adaptive_threshold(g: np.ndarray, win: int, bias: float):
    win = win if win % 2 != 0 else win + 1
    img_pil = Image.fromarray(g)
    mean = np.array(img_pil.filter(ImageFilter.BoxBlur(win/2)))
    return np.where(g >= (mean.astype(np.float32) + bias), 255, 0).astype(np.uint8)

def make_c_array(data: bytes, name: str = "bw_image") -> str:
    parts = [f"0x{b:02x}" for b in data]
    rows  = ["  " + ", ".join(parts[i:i+8]) for i in range(0, len(parts), 8)]
    return f"const uint8_t {name}[{len(data)}] = {{\n" + ",\n".join(rows) + "\n};"

class SplashGenPro(TkinterDnD.Tk if HAS_DND else tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("FlipperMCE/GCMCE Splash Studio")
        self.geometry("1100x900")
        self.configure(bg="#1e1e2e")

        self.src_pil = None
        self.processed_bw = np.zeros((OUT_H, OUT_W), dtype=np.uint8)
        self.manual_edits = np.full((OUT_H, OUT_W), -1, dtype=np.int16) 
        self.hw_frame_img = None
        self.tk_hw_frame = None
        self.canvas_splash_id = None

        self.mode = tk.StringVar(value='advanced')
        self.t_method = tk.StringVar(value='manual')
        self.dither = tk.StringVar(value='none')
        self.thresh = tk.IntVar(value=128)
        self.invert = tk.BooleanVar(value=False)
        self.show_grid = tk.BooleanVar(value=True)
        
        # Levels
        self.blk = tk.IntVar(value=0)
        self.wht = tk.IntVar(value=255)
        self.gamma_v = tk.DoubleVar(value=1.0)
        
        # Adaptive
        self.adap_w = tk.IntVar(value=15)
        self.adap_b = tk.DoubleVar(value=0.0)
        
        # RGB Weights
        self.rw = tk.DoubleVar(value=76)   # ~0.299
        self.gw = tk.DoubleVar(value=150)  # ~0.587
        self.bw_v = tk.DoubleVar(value=29) # ~0.114

        self._build_ui()
        if HAS_DND:
            self.drop_target_register(DND_FILES)
            self.dnd_bind('<<Drop>>', lambda e: self._load(e.data.strip('{}')))

    def _build_ui(self):
        style = ttk.Style()
        style.theme_use('clam')
        style.configure("TFrame", background="#1e1e2e")
        style.configure("TLabelframe", background="#1e1e2e", foreground="#7c5bc8")
        style.configure("TLabelframe.Label", background="#1e1e2e", foreground="#7c5bc8", font=("Arial", 9, "bold"))

        main = tk.Frame(self, bg="#1e1e2e")
        main.pack(fill="both", expand=True, padx=10, pady=5)

        # LEFT PANEL
        left_frame = tk.Frame(main, bg="#1e1e2e", width=280)
        left_frame.pack(side="left", fill="y", padx=5)
        left_frame.pack_propagate(False)

        self.ctrls = tk.Frame(left_frame, bg="#1e1e2e")
        self.ctrls.pack(fill="both", expand=True, padx=10, pady=5)
            
        tk.Button(self.ctrls, text="Open Image or .BIN", command=self._load, bg="#383858", 
                  fg="white", relief="flat", pady=2).pack(fill="x", padx=5, pady=(0, 5))
        
        mode_f = tk.Frame(self.ctrls, bg="#1e1e2e")
        mode_f.pack(fill="x", pady=2)
        tk.Radiobutton(mode_f, text="Simple", variable=self.mode, value='simple', bg="#1e1e2e", fg="#dde0f0", 
                       selectcolor="#7c5bc8", command=self._toggle_advanced, font=("Arial", 8)).pack(side="left")
        tk.Radiobutton(mode_f, text="Advanced", variable=self.mode, value='advanced', bg="#1e1e2e", fg="#dde0f0", 
                       selectcolor="#7c5bc8", command=self._toggle_advanced, font=("Arial", 8)).pack(side="left")
        tk.Checkbutton(mode_f, text="Invert", variable=self.invert, bg="#1e1e2e", fg="#dde0f0", 
                       selectcolor="#7c5bc8", command=self._refresh, font=("Arial", 8)).pack(side="right")
        tk.Checkbutton(mode_f, text="Grid", variable=self.show_grid, bg="#1e1e2e", fg="#dde0f0", selectcolor="#7c5bc8", command=self._refresh, font=("Arial", 8),).pack(side="right")

        # Threshold Slider (Always visible)
        self.thresh_grid = tk.Frame(self.ctrls, bg="#1e1e2e")
        self.thresh_grid.pack(fill="x")
        self.thresh_grid.columnconfigure(1, weight=1)
        self._add_slider_row(self.thresh_grid, "Threshold", self.thresh, 0)

        # Advanced Container
        self.adv_frame = tk.Frame(self.ctrls, bg="#1e1e2e")
        self.adv_frame.pack(fill="x")
        
        self.hist_cv = tk.Canvas(self.adv_frame, height=40, bg="#0d0d1a", highlightthickness=1, highlightbackground="#35354a")
        self.hist_cv.pack(fill="x", pady=5)

        # Combo selectors
        combos = tk.Frame(self.adv_frame, bg="#1e1e2e")
        combos.pack(fill="x")
        
        tk.Label(combos, text="Method", fg="#8888aa", bg="#1e1e2e", font=("Arial", 8)).grid(row=0, column=0, sticky="w")
        thresh_map = {"Manual": "manual", "Otsu": "otsu", "Adaptive": "adaptive"}
        self.thresh_menu = ttk.Combobox(combos, values=list(thresh_map.keys()), state="readonly", font=("Arial", 8), width=10)
        self.thresh_menu.set("Manual")
        self.thresh_menu.grid(row=0, column=1, sticky="ew", padx=2, pady=2)
        self.thresh_menu.bind("<<ComboboxSelected>>", lambda e: [self.t_method.set(thresh_map[self.thresh_menu.get()]), self._update_adap_visibility(), self._refresh()])
        
        tk.Label(combos, text="Dither", fg="#8888aa", bg="#1e1e2e", font=("Arial", 8)).grid(row=1, column=0, sticky="w")
        dither_map = {"None": "none", "Atkinson": "atkinson", "Floyd": "floyd", "Bayer": "bayer"}
        self.dither_menu = ttk.Combobox(combos, values=list(dither_map.keys()), state="readonly", font=("Arial", 8), width=10)
        self.dither_menu.set("None")
        self.dither_menu.grid(row=1, column=1, sticky="ew", padx=2, pady=2)
        self.dither_menu.bind("<<ComboboxSelected>>", lambda e: [self.dither.set(dither_map[self.dither_menu.get()]), self._refresh()])
        combos.columnconfigure(1, weight=1)

        # INPUT LEVELS SECTION
        self.levels_frame = ttk.LabelFrame(self.adv_frame, text="Input Levels")
        self.levels_frame.pack(fill="x", pady=5)
        self.levels_grid = tk.Frame(self.levels_frame, bg="#1e1e2e")
        self.levels_grid.pack(fill="x", padx=5, pady=5)
        self.levels_grid.columnconfigure(1, weight=1)
        
        self._add_slider_row(self.levels_grid, "Black", self.blk, 0)
        self._add_slider_row(self.levels_grid, "White", self.wht, 1)
        self._add_slider_row(self.levels_grid, "Gamma", self.gamma_v, 2, 0.1, 3.0, 0.1)

        # COLOR WEIGHTS SECTION
        self.rgb_frame = ttk.LabelFrame(self.adv_frame, text="Color Weights")
        self.rgb_frame.pack(fill="x", pady=5)
        self.rgb_grid = tk.Frame(self.rgb_frame, bg="#1e1e2e")
        self.rgb_grid.pack(fill="x", padx=5, pady=5)
        self.rgb_grid.columnconfigure(1, weight=1)

        self._add_slider_row(self.rgb_grid, "Red", self.rw, 0, color="#ff6b6b")
        self._add_slider_row(self.rgb_grid, "Green", self.gw, 1, color="#51cf66")
        self._add_slider_row(self.rgb_grid, "Blue", self.bw_v, 2, color="#339af0")

        # ADAPTIVE PARAMS (Hidden)
        self.adap_frame = ttk.LabelFrame(self.adv_frame, text="Adaptive Settings")
        self.adap_grid = tk.Frame(self.adap_frame, bg="#1e1e2e")
        self.adap_grid.pack(fill="x", padx=5, pady=5)
        self.adap_grid.columnconfigure(1, weight=1)
        self._add_slider_row(self.adap_grid, "Win", self.adap_w, 0, 3, 31, 2)
        self._add_slider_row(self.adap_grid, "Bias", self.adap_b, 1, -64, 64)

        # Bottom Buttons
        tk.Button(self.ctrls, text="Reset Edits", command=self._reset_edits, bg="#444", fg="white", relief="flat", font=("Arial", 8)).pack(fill="x", pady=(10,1))
        tk.Button(self.ctrls, text="Export .BIN", command=self._export_bin, bg="#7c5bc8", fg="white", font=("Arial", 8, "bold"), relief="flat").pack(fill="x", pady=1)
        tk.Button(self.ctrls, text="Save UF2", command=self._export_combined, bg="#4a3b8c", fg="white", font=("Arial", 8), relief="flat").pack(fill="x", pady=1)

        # RIGHT PANEL
        right_frame = tk.Frame(main, bg="#1e1e2e")
        right_frame.pack(side="right", fill="both", expand=True, padx=5)

        top_prev = tk.Frame(right_frame, bg="#1e1e2e")
        top_prev.pack(fill="both", expand=True)
        
        self.src_cv = self._build_canvas(top_prev, "Original Source", side="left")
        self.bw_cv = self._build_canvas(top_prev, "Manual Pixel Editor", side="right")

        self.bw_cv.bind("<Button-1>", lambda e: self._paint(e, 0)) 
        self.bw_cv.bind("<B1-Motion>", lambda e: self._paint(e, 0))
        self.bw_cv.bind("<Button-3>", lambda e: self._paint(e, 255)) 
        self.bw_cv.bind("<B3-Motion>", lambda e: self._paint(e, 255))

        bottom_tools = tk.Frame(right_frame, bg="#1e1e2e", height=150)
        bottom_tools.pack(fill="x", pady=10)

        mini_f = tk.LabelFrame(bottom_tools, text="1:1 Preview", bg="#1e1e2e", fg="#7c5bc8", font=("Arial", 9, "bold"))
        mini_f.pack(side="left", padx=5, fill="both", expand=True)

        try:
            self.hw_frame_img = Image.open(resource_path("gcmcepr.png"))
            self.tk_hw_frame = ImageTk.PhotoImage(self.hw_frame_img)
            fw, fh = self.hw_frame_img.size
        except:
            fw, fh = 300, 400 

        self.preview_canvas = tk.Canvas(mini_f, width=fw, height=fh, bg="#1e1e2e", highlightthickness=0)
        self.preview_canvas.pack(pady=5)
        
        if self.tk_hw_frame:
            self.preview_canvas.create_image(0, 0, image=self.tk_hw_frame, anchor="nw")
        
        self.splash_x = (fw // 2) - (OUT_W // 2)
        self.splash_y = 182 
        self.canvas_splash_id = self.preview_canvas.create_image(self.splash_x, self.splash_y, anchor="nw")

        c_f = tk.LabelFrame(bottom_tools, text="C Header Array", bg="#1e1e2e", fg="#7c5bc8", font=("Arial", 9, "bold"))
        c_f.pack(side="left", fill="both", expand=True, padx=5)
        self.c_txt = tk.Text(c_f, height=6, bg="#252535", fg="#dde0f0", font=("Courier New", 8))
        self.c_txt.pack(fill="both", expand=True, padx=5, pady=5)
        tk.Button(c_f, text="Copy", command=self._copy_c, bg="#383858", fg="white", relief="flat").pack(anchor="e", padx=5, pady=2)

        self._update_adap_visibility()

    def _add_slider_row(self, target_grid, label, var, row, from_=0, to=255, res=1, color="#8888aa"):
        """Helper to create Label | Slider | Value display"""
        tk.Label(target_grid, text=label, fg=color, bg="#1e1e2e", font=("Arial", 8), width=6, anchor="w").grid(row=row, column=0, sticky="w")
        
        val_lbl = tk.Label(target_grid, text=str(var.get()), fg="white", bg="#1e1e2e", font=("Arial", 8, "bold"), width=4)
        val_lbl.grid(row=row, column=2, sticky="e")

        def _on_change(val):
            if isinstance(var.get(), float):
                val_lbl.config(text=f"{float(val):.1f}")
            else:
                val_lbl.config(text=str(int(float(val))))
            self._refresh()

        s = tk.Scale(target_grid, from_=from_, to=to, resolution=res, variable=var, orient="horizontal", 
                     bg="#1e1e2e", fg="white", highlightthickness=0, width=8, sliderlength=12, 
                     showvalue=False, command=_on_change)
        s.grid(row=row, column=1, sticky="ew", padx=2)

    def _update_adap_visibility(self):
        if self.mode.get() == 'advanced' and self.t_method.get() == 'adaptive':
            self.adap_frame.pack(fill="x", pady=5, after=self.rgb_frame)
        else:
            self.adap_frame.pack_forget()

    def _build_canvas(self, parent, title, side="top"):
        f = tk.LabelFrame(parent, text=title, bg="#1e1e2e", fg="#7c5bc8", font=("Arial", 10, "bold"))
        f.pack(side=side, fill="both", expand=True, padx=5, pady=5)
        c = tk.Canvas(f, bg="#0d0d1a", highlightthickness=0)
        c.pack(fill="both", expand=True)
        return c

    def _toggle_advanced(self):
        if self.mode.get() == 'simple':
            self.adv_frame.pack_forget()
        else:
            self.adv_frame.pack(fill="x", before=self.ctrls.winfo_children()[-3])
        self._update_adap_visibility()
        self._refresh()

    def _load(self, path=None):
        if not path:
            path = filedialog.askopenfilename(
                filetypes=[
                    ("Supported Files", "*.png *.jpg *.jpeg *.bmp *.bin"),
                    ("BIN Files", "*.bin"),
                    ("Image Files", "*.png *.jpg *.jpeg *.bmp"),
                    ("All files", "*.*")
                ]
            )
        
        if path:
            if path.lower().endswith('.bin'):
                try:
                    with open(path, "rb") as f:
                        file_data = f.read()
                    
                    if len(file_data) == BIN_SIZE:
                        bitmap_data = file_data[8:]
                        unpacked_bits = np.unpackbits(
                            np.frombuffer(bitmap_data, dtype=np.uint8),
                            bitorder='big'
                        )
                        bw_array = np.where(unpacked_bits == 0, 0, 255).astype(np.uint8)
                        bw_array = bw_array.reshape((OUT_H, OUT_W))
                        self.src_pil = Image.fromarray(bw_array).convert("RGB")
                    else:
                        messagebox.showerror("Error", f"Invalid .bin size. Expected {BIN_SIZE} bytes, got {len(file_data)}.")
                        return
                except Exception as e:
                    messagebox.showerror("Error", f"Failed to load .bin: {e}")
                    return
            else:
                self.src_pil = Image.open(path).convert("RGB")
                
            self.manual_edits.fill(-1)
            self._refresh()

    def _refresh(self):
        if not self.src_pil: return
        img = self.src_pil.resize((OUT_W, OUT_H), Image.LANCZOS)
        gray_arr = np.array(img).astype(np.float32)
        
        gray = to_gray(gray_arr, self.rw.get(), self.gw.get(), self.bw_v.get())

        if self.mode.get() == 'advanced':
            blk, wht = self.blk.get(), self.wht.get()
            if blk >= wht: wht = min(255, blk+1)
            gray = apply_levels(gray, blk, wht, self.gamma_v.get())

        t = self.thresh.get()
        if self.mode.get() == 'advanced':
            tm = self.t_method.get()
            dm = self.dither.get()

            if tm == "adaptive":
                bw = adaptive_threshold(gray, self.adap_w.get(), self.adap_b.get())
            elif dm == "atkinson": 
                bw = apply_atkinson(gray, t)
            elif dm == "floyd": 
                bw = apply_floyd_steinberg(gray, t)
            elif dm == "bayer":
                m = _BAYER4[np.mgrid[0:OUT_H, 0:OUT_W][0]%4, np.mgrid[0:OUT_H, 0:OUT_W][1]%4]
                bw = np.where(gray >= t + (m - 7.5) * 10, 255, 0).astype(np.uint8)
            elif tm == "otsu":
                hist = np.bincount(gray.ravel(), minlength=256)
                total = gray.size
                curr_max, threshold, sumT, sumB, wB = 0, 0, np.sum(np.arange(256)*hist), 0, 0
                for i in range(256):
                    wB += hist[i]
                    if wB == 0: continue
                    wF = total - wB
                    if wF == 0: break
                    sumB += i * hist[i]
                    mB, mF = sumB/wB, (sumT - sumB)/wF
                    var = wB * wF * (mB - mF)**2
                    if var > curr_max: curr_max, threshold = var, i
                bw = np.where(gray >= threshold, 255, 0).astype(np.uint8)
            else:
                bw = np.where(gray >= t, 255, 0).astype(np.uint8)
        else:
            bw = np.where(gray >= t, 255, 0).astype(np.uint8)

        mask = self.manual_edits != -1
        bw[mask] = self.manual_edits[mask]
        
        if self.invert.get() and self.mode.get() == 'advanced': 
            bw = 255 - bw
            
        self.processed_bw = bw
        self._draw_previews(img, bw, gray)
        self._update_c_array()
        
    def _paint(self, event, val):
        if self.src_pil is None: return
        cw, ch = self.bw_cv.winfo_width(), self.bw_cv.winfo_height()
        if cw < 1 or ch < 1: return
        scale = min(cw/OUT_W, ch/OUT_H)
        x = int((event.x - (cw - OUT_W*scale)/2) / scale)
        y = int((event.y - (ch - OUT_H*scale)/2) / scale)
        if 0 <= x < OUT_W and 0 <= y < OUT_H:
            self.manual_edits[y, x] = val
            self._refresh()

    def _reset_edits(self):
        self.manual_edits.fill(-1)
        self._refresh()

    def _draw_previews(self, src, bw, gray):
        sw = self.src_cv.winfo_width()
        sh = self.src_cv.winfo_height()

        if sw > 10:
            sc = min(sw / OUT_W, sh / OUT_H)
            img_w = int(OUT_W * sc)
            img_h = int(OUT_H * sc)
            offset_x = (sw - img_w) / 2
            offset_y = (sh - img_h) / 2

            s_img = src.resize((img_w, img_h), Image.NEAREST)
            self.tk_src = ImageTk.PhotoImage(s_img)
            self.src_cv.delete("all")
            self.src_cv.create_image(sw / 2, sh / 2, image=self.tk_src)

            b_img = Image.fromarray(bw).resize((img_w, img_h), Image.NEAREST)
            self.tk_bw = ImageTk.PhotoImage(b_img)
            self.bw_cv.delete("all")
            self.bw_cv.create_image(sw / 2, sh / 2, image=self.tk_bw)
            self._draw_pixel_grid(canvas=self.bw_cv, scale=sc, offset_x=offset_x, offset_y=offset_y)

        self.hist_cv.delete("all")
        h = np.bincount(gray.ravel(), minlength=256)
        m = h.max() or 1
        for i in range(256):
            self.hist_cv.create_line(i, 40, i, 40 - (h[i] / m * 40), fill="#7c5bc8")

        preview_rgb = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
        data = np.array(preview_rgb)
        hw_color = (0, 160, 255, 255)
        mask = bw > 0
        data[mask] = hw_color
        self.tk_mini = ImageTk.PhotoImage(Image.fromarray(data))
        self.preview_canvas.itemconfig(self.canvas_splash_id, image=self.tk_mini)
    
    def _draw_pixel_grid(self, canvas, scale, offset_x, offset_y):
        if not self.show_grid.get() or scale < 4:
            return
        grid_color = "#3a3a52"
        for x in range(OUT_W + 1):
            px = offset_x + (x * scale)
            canvas.create_line(px, offset_y, px, offset_y + (OUT_H * scale), fill=grid_color, width=1)
        for y in range(OUT_H + 1):
            py = offset_y + (y * scale)
            canvas.create_line(offset_x, py, offset_x + (OUT_W * scale), py, fill=grid_color, width=1)

    def _update_c_array(self):
        data = self._get_bin()
        self.c_txt.delete("1.0", tk.END)
        self.c_txt.insert("1.0", make_c_array(data))

    def _copy_c(self):
        self.clipboard_clear()
        self.clipboard_append(self.c_txt.get("1.0", tk.END))
        messagebox.showinfo("Copied", "C Array copied to clipboard!")

    def _get_bin(self):
        bits = (self.processed_bw > 128).astype(np.uint8)
        packed = np.packbits(bits, bitorder='big').tobytes()
        return COLOR_TABLE + packed

    def _export_bin(self):
        p = filedialog.asksaveasfilename(defaultextension=".bin", initialfile="splash.bin")
        if p:
            with open(p, "wb") as f: f.write(self._get_bin())
            messagebox.showinfo("Exported", "1032 byte binary saved.")

    def _export_combined(self):
        if self.src_pil is None: return
        fw_p = filedialog.askopenfilename(title="Select Firmware UF2", filetypes=[("UF2", "*.uf2")])
        if not fw_p: return

        v_win = tk.Toplevel(self)
        v_win.title("Confirm Merge")
        v_win.configure(bg="#1e1e2e")
        v_win.geometry("450x320")
        v_win.grab_set()

        tk.Label(v_win, text="Check Splash Alignment", fg="#7c5bc8", bg="#1e1e2e", font=("Arial", 11, "bold")).pack(pady=10)
        f_pre = tk.Frame(v_win, bg="#1e1e2e")
        f_pre.pack(pady=5)

        fl = tk.Frame(f_pre, bg="#1e1e2e"); fl.pack(side="left", padx=10)
        tk.Label(fl, text="Original PNG", fg="#8888aa", bg="#1e1e2e", font=("Arial", 8)).pack()
        self.tk_v_orig = ImageTk.PhotoImage(self.src_pil.resize((128,64), Image.LANCZOS))
        tk.Label(fl, image=self.tk_v_orig, bg="black", bd=1).pack()

        fr = tk.Frame(f_pre, bg="#1e1e2e"); fr.pack(side="left", padx=10)
        tk.Label(fr, text="Actual BIN (128x64)", fg="#8888aa", bg="#1e1e2e", font=("Arial", 8)).pack()

        preview_rgb = Image.new("RGB", (128, 64), (0, 0, 0))
        data = np.array(preview_rgb)
        hw_color = (0, 160, 255) 
        mask = self.processed_bw > 0
        data[mask] = hw_color

        self.tk_v_bin = ImageTk.PhotoImage(Image.fromarray(data))
        tk.Label(fr, image=self.tk_v_bin, bg="black", bd=1).pack()
        
        def do_merge():
            v_win.destroy()
            try:
                with open(fw_p, "rb") as f: fw = f.read()
                payload = self._get_bin()
                u0, u1, uend, upers, ubase = 0x0A324655, 0x9E5D5157, 0x0AB16F30, 256, 0x101fb000
                data_padded = payload.ljust(math.ceil(len(payload)/upers)*upers, b'\x00')
                n = len(data_padded) // upers
                logo_uf2 = bytearray()
                for i in range(n):
                    blk = struct.pack('<IIIIIIII', u0, u1, 0x2000, ubase + i*upers, upers, i, n, 0xe48bff56)
                    blk += data_padded[i*upers:(i+1)*upers]
                    blk += b'\x00' * (512 - len(blk) - 4)
                    blk += struct.pack('<I', uend)
                    logo_uf2 += blk
                out_p = filedialog.asksaveasfilename(defaultextension=".uf2", initialfile="combined.uf2")
                if out_p:
                    with open(out_p, "wb") as f: f.write(fw + logo_uf2)
                    messagebox.showinfo("Success", "Merged Firmware Saved.")
            except Exception as e: messagebox.showerror("Error", str(e))

        tk.Button(v_win, text="Proceed & Save", command=do_merge, bg="#7c5bc8", fg="white", width=15).pack(pady=20)

if __name__ == "__main__":
    app = SplashGenPro()
    app.mainloop()