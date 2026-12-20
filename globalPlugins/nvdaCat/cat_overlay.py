"""弱視友善高對比桌面小貓浮動視窗模組。

設計原則：
1. 預設完全關閉：``overlay_size == "off"`` 時不建立任何視窗，零資源消耗。
2. 絕不搶焦點與滑鼠：透過 Windows ``WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW``
   讓浮動小貓只看得到、點不到、絕不干擾打字與 NVDA 報讀。
3. 雙主題與大字短字幕：
   - ``color``：透明去背高對比彩圖（純白貼紙外邊＋粗黑線條）搭配黑底白字大膠囊字幕。
   - ``high_contrast``：純黑底＋粗亮黃框（#FFD600）高對比卡片，照顧極低視能與畏光使用者。
4. 位置與 3D 音場同步：依 ``room_x``（-2.5 ～ +2.5）滑順對應到螢幕下緣左右位置。
"""

from __future__ import annotations

import ctypes
import os
import time
from typing import Dict, Optional, Tuple

from .visual_catalog import OVERLAY_SIZE_PX, get_sprite_path

try:
	import wx
	_WX_AVAILABLE = hasattr(wx, "Frame") and hasattr(wx, "CallAfter")
except Exception:
	wx = None  # type: ignore[assignment]
	_WX_AVAILABLE = False

# Win32 視窗擴充樣式常數（不搶焦點、點擊穿透、不出現在工作列、分層透明）
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002

# 透明去背色彩鍵（極少出現在插畫中的純洋紅變體，避開白邊與彩圖）
_CHROMA_KEY_RGB = (255, 0, 254)

if _WX_AVAILABLE:
	class CatOverlayWindow(wx.Frame):
		"""永不搶焦點的高對比透明桌面小貓浮動視窗。"""

		def __init__(
			self,
			size_px: int = 240,
			theme: str = "color",
			show_caption: bool = True,
		) -> None:
			self._size_px = max(120, int(size_px))
			self._caption_height = 46 if show_caption else 0
			self._theme = theme if theme in ("color", "high_contrast") else "color"
			self._show_caption = bool(show_caption)
			self._sprite_id = "idle_sit"
			self._label = ""
			self._room_x = 0.0
			self._hold_until_ts = 0.0
			self._is_away = False
			self._is_sleeping = False
			self._seat_stolen = False
			self._bitmap_cache: Dict[Tuple[str, int], wx.Bitmap] = {}

			win_w = self._size_px + 24
			win_h = self._size_px + self._caption_height + 24
			super().__init__(
				parent=None,
				title="nvdaCat-Overlay",
				size=(win_w, win_h),
				style=wx.FRAME_NO_TASKBAR | wx.STAY_ON_TOP | wx.BORDER_NONE,
			)
			self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
			self.Bind(wx.EVT_PAINT, self._on_paint)
			self.Bind(wx.EVT_ERASE_BACKGROUND, lambda evt: None)

			self._apply_win32_styles()
			self._reposition()

			self._revert_timer = wx.Timer(self)
			self.Bind(wx.EVT_TIMER, self._on_timer, self._revert_timer)
			self._revert_timer.Start(1000)

			try:
				self.ShowWithoutActivating()
			except Exception:
				self.Show(True)

		def _apply_win32_styles(self) -> None:
			"""套用 Win32 樣式：永不搶鍵盤焦點、滑鼠點擊穿透、色鍵透明。"""
			try:
				hwnd = self.GetHandle()
				user32 = ctypes.windll.user32
				ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
				new_style = ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
				user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
				if self._theme == "color":
					r, g, b = _CHROMA_KEY_RGB
					colorref = r | (g << 8) | (b << 16)
					user32.SetLayeredWindowAttributes(hwnd, colorref, 255, LWA_COLORKEY)
				else:
					user32.SetLayeredWindowAttributes(hwnd, 0, 242, LWA_ALPHA)
			except Exception:
				pass

		def apply_config(self, size_px: int, theme: str, show_caption: bool) -> None:
			"""即時套用大小、配色與字幕開關，免重開 NVDA。"""
			self._size_px = max(120, int(size_px))
			self._theme = theme if theme in ("color", "high_contrast") else "color"
			self._show_caption = bool(show_caption)
			self._caption_height = 46 if self._show_caption else 0
			win_w = self._size_px + 24
			win_h = self._size_px + self._caption_height + 24
			self.SetSize((win_w, win_h))
			self._bitmap_cache.clear()
			self._apply_win32_styles()
			self._reposition()
			self.Refresh(False)

		def _load_sprite_bitmap(self, sprite_id: str) -> Optional[wx.Bitmap]:
			"""依目前大小載入並快取高對比 PNG 點陣圖。"""
			key = (sprite_id, self._size_px)
			cached = self._bitmap_cache.get(key)
			if cached is not None:
				return cached
			path = get_sprite_path(sprite_id)
			if not os.path.isfile(path):
				return None
			try:
				img = wx.Image(path, wx.BITMAP_TYPE_PNG)
				if not img.IsOk():
					return None
				w, h = img.GetWidth(), img.GetHeight()
				if w <= 0 or h <= 0:
					return None
				scale = min(self._size_px / float(w), self._size_px / float(h))
				new_w = max(1, int(round(w * scale)))
				new_h = max(1, int(round(h * scale)))
				img = img.Scale(new_w, new_h, wx.IMAGE_QUALITY_HIGH)
				bmp = wx.Bitmap(img)
				self._bitmap_cache[key] = bmp
				return bmp
			except Exception:
				return None

		def _reposition(self) -> None:
			"""將貓咪房間左右座標（-2.5 ～ +2.5）平滑映射到螢幕工作區下緣。"""
			try:
				cx, cy, cw, ch = wx.GetClientDisplayRect()
			except Exception:
				cx, cy, cw, ch = 0, 0, 1280, 720
			win_w, win_h = self.GetSize()
			norm = (max(-2.5, min(2.5, float(self._room_x))) + 2.5) / 5.0
			usable_w = max(1, cw - win_w - 24)
			target_x = cx + 12 + int(round(norm * usable_w))
			target_y = cy + ch - win_h - 12
			self.SetPosition((target_x, target_y))

		def update_state(
			self,
			sprite_id: str,
			label: str,
			room_x: float,
			hold_sec: float,
			is_away: bool,
			is_sleeping: bool,
			seat_stolen: bool,
		) -> None:
			"""更新目前顯示的插畫、大字字幕與螢幕位置。"""
			self._sprite_id = sprite_id
			self._label = (label or "")[:12]
			self._room_x = float(room_x)
			self._is_away = bool(is_away)
			self._is_sleeping = bool(is_sleeping)
			self._seat_stolen = bool(seat_stolen)
			self._hold_until_ts = time.monotonic() + max(1.0, float(hold_sec))
			self._reposition()
			self.Refresh(False)

		def _on_timer(self, event: wx.TimerEvent) -> None:
			"""動作字幕過期後自動切回安穩的常駐姿勢（外出空墊／睡覺捲球／佔椅／坐著）。"""
			if time.monotonic() < self._hold_until_ts:
				return
			if self._is_away:
				target_sprite, target_label = "away_mat", "外出遊蕩中"
			elif self._is_sleeping:
				target_sprite, target_label = "sleep_curl", "熟睡打盹中"
			elif self._seat_stolen:
				target_sprite, target_label = "mischief_paw", "椅子被佔走"
			else:
				target_sprite, target_label = "idle_sit", ""
			if self._sprite_id != target_sprite or self._label != target_label:
				self._sprite_id = target_sprite
				self._label = target_label
				self.Refresh(False)

		def _on_paint(self, event: wx.PaintEvent) -> None:
			"""繪製高對比插畫與大字膠囊字幕。"""
			dc = wx.BufferedPaintDC(self)
			win_w, win_h = self.GetSize()
			if self._theme == "high_contrast":
				dc.SetBackground(wx.Brush(wx.Colour(0, 0, 0)))
				dc.Clear()
				dc.SetPen(wx.Pen(wx.Colour(255, 214, 0), 5))
				dc.SetBrush(wx.Brush(wx.Colour(18, 18, 18)))
				dc.DrawRoundedRectangle(3, 3, win_w - 6, win_h - 6, 18)
			else:
				dc.SetBackground(wx.Brush(wx.Colour(*_CHROMA_KEY_RGB)))
				dc.Clear()

			bmp = self._load_sprite_bitmap(self._sprite_id)
			if bmp is not None and bmp.IsOk():
				bx = (win_w - bmp.GetWidth()) // 2
				by = max(8, (win_h - self._caption_height - bmp.GetHeight()) // 2)
				dc.DrawBitmap(bmp, bx, by, True)

			if self._show_caption and self._label:
				font = wx.Font(
					15,
					wx.FONTFAMILY_DEFAULT,
					wx.FONTSTYLE_NORMAL,
					wx.FONTWEIGHT_BOLD,
				)
				dc.SetFont(font)
				tw, th = dc.GetTextExtent(self._label)
				pill_w = min(win_w - 12, tw + 26)
				pill_h = th + 12
				px = (win_w - pill_w) // 2
				py = win_h - pill_h - 8
				if self._theme == "high_contrast":
					dc.SetBrush(wx.Brush(wx.Colour(255, 214, 0)))
					dc.SetPen(wx.Pen(wx.Colour(0, 0, 0), 2))
					dc.DrawRoundedRectangle(px, py, pill_w, pill_h, 12)
					dc.SetTextForeground(wx.Colour(0, 0, 0))
				else:
					dc.SetBrush(wx.Brush(wx.Colour(20, 20, 20)))
					dc.SetPen(wx.Pen(wx.Colour(255, 255, 255), 3))
					dc.DrawRoundedRectangle(px, py, pill_w, pill_h, 12)
					dc.SetTextForeground(wx.Colour(255, 255, 255))
				dc.DrawText(self._label, px + (pill_w - tw) // 2, py + (pill_h - th) // 2)

		def Destroy(self) -> bool:
			try:
				if self._revert_timer.IsRunning():
					self._revert_timer.Stop()
			except Exception:
				pass
			return super().Destroy()


class CatOverlayManager:
	"""執行緒安全的桌面小貓視窗管理器：關閉時完全不建立視窗，零背景開銷。"""

	def __init__(self) -> None:
		self._window = None
		self._size = "off"
		self._theme = "color"
		self._show_caption = True
		self._closed = False

	def configure(self, size: str, theme: str, show_caption: bool) -> None:
		"""依設定頁選項建立、調整或銷毀桌面小貓視窗。"""
		if not _WX_AVAILABLE or self._closed:
			self._size = size if size in OVERLAY_SIZE_PX else "off"
			self._theme = theme
			self._show_caption = bool(show_caption)
			return
		wx.CallAfter(self._configure_on_main, size, theme, bool(show_caption))

	def _configure_on_main(self, size: str, theme: str, show_caption: bool) -> None:
		if self._closed:
			return
		self._size = size if size in OVERLAY_SIZE_PX else "off"
		self._theme = theme if theme in ("color", "high_contrast") else "color"
		self._show_caption = bool(show_caption)
		px = OVERLAY_SIZE_PX.get(self._size, 0)
		if px <= 0:
			if self._window is not None:
				try:
					self._window.Destroy()
				except Exception:
					pass
				self._window = None
			return
		if self._window is None:
			try:
				self._window = CatOverlayWindow(size_px=px, theme=self._theme, show_caption=self._show_caption)
			except Exception:
				self._window = None
		else:
			try:
				self._window.apply_config(px, self._theme, self._show_caption)
			except Exception:
				pass

	def update_visual(
		self,
		sprite_id: str,
		label: str,
		room_x: float = 0.0,
		hold_sec: float = 4.5,
		is_away: bool = False,
		is_sleeping: bool = False,
		seat_stolen: bool = False,
	) -> None:
		"""從任何執行緒安全通知浮動小貓切換動作與位置；關閉狀態直接零成本略過。"""
		if not _WX_AVAILABLE or self._closed or self._size == "off":
			return
		wx.CallAfter(
			self._update_on_main,
			sprite_id,
			label,
			float(room_x),
			float(hold_sec),
			bool(is_away),
			bool(is_sleeping),
			bool(seat_stolen),
		)

	def _update_on_main(
		self,
		sprite_id: str,
		label: str,
		room_x: float,
		hold_sec: float,
		is_away: bool,
		is_sleeping: bool,
		seat_stolen: bool,
	) -> None:
		if self._closed or self._window is None:
			return
		try:
			self._window.update_state(sprite_id, label, room_x, hold_sec, is_away, is_sleeping, seat_stolen)
		except Exception:
			pass

	def close(self) -> None:
		"""結束外掛時安全銷毀浮動視窗。"""
		self._closed = True
		if _WX_AVAILABLE and self._window is not None:
			try:
				wx.CallAfter(self._destroy_on_main)
			except Exception:
				pass

	def _destroy_on_main(self) -> None:
		if self._window is not None:
			try:
				self._window.Destroy()
			except Exception:
				pass
			self._window = None
