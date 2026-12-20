"""環境感知器：辨識目前使用的程式、是否在看影片聽音樂，以及快速打字或刪除鍵。

為了絕對不卡住 NVDA 與使用者的電腦操作，這裡的所有函式都遵守「毫秒級判斷」原則：
只檢查視窗名稱、程式名稱或記下幾個按鍵時間點，不做任何耗時的磁碟或網路動作。
"""

from __future__ import annotations

from collections import deque
import ctypes
import ctypes.wintypes as wintypes
import re
import threading
import time
from typing import Callable, Deque, Dict, FrozenSet, Optional, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


VK_DELETE = 0x2E
VK_RETURN = 0x0D

# 方向鍵與翻頁導覽鍵：用來偵測 NVDA 閱讀長文，絕不計入「快速打字」以免誤判
READING_NAV_VK_CODES: FrozenSet[int] = frozenset({
	0x21,  # PageUp
	0x22,  # PageDown
	0x23,  # End
	0x24,  # Home
	0x25,  # Left
	0x26,  # Up
	0x27,  # Right
	0x28,  # Down
})

# 所有非文字輸入的功能鍵／修飾鍵（含導覽鍵、Tab、Esc、Win、F1~F24、Ctrl/Shift/Alt）
NON_TYPING_VK_CODES: FrozenSet[int] = READING_NAV_VK_CODES | frozenset({
	0x09,  # Tab
	0x10, 0x11, 0x12, 0x13, 0x14,  # Shift, Ctrl, Alt, Pause, CapsLock
	0x1B,  # Esc
	0x2C, 0x2D,  # PrintScreen, Insert (NVDA key)
	0x5B, 0x5C, 0x5D,  # Left/Right Win, Apps
	0x90, 0x91,  # NumLock, ScrollLock
	0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5,  # Left/Right Shift, Ctrl, Alt
}) | frozenset(range(0x70, 0x88))  # F1 ~ F24

# 依照常見 Windows 程式執行檔名稱，分類目前正在做什麼事情
APP_CATEGORY_MAP: Dict[str, str] = {
	"chrome": "browser",
	"msedge": "browser",
	"firefox": "browser",
	"brave": "browser",
	"opera": "browser",
	"code": "editor",
	"cursor": "editor",
	"notepad": "editor",
	"notepad++": "editor",
	"pycharm64": "editor",
	"devenv": "editor",
	"windowsterminal": "terminal",
	"cmd": "terminal",
	"powershell": "terminal",
	"pwsh": "terminal",
	"mintty": "terminal",
	"line": "chat",
	"discord": "chat",
	"telegram": "chat",
	"slack": "chat",
	"teams": "chat",
	"ms-teams": "chat",
	"vlc": "media",
	"spotify": "media",
	"potplayermini64": "media",
	"potplayermini": "media",
	"foobar2000": "media",
	"wmplayer": "media",
	"mpc-hc64": "media",
	"applemusic": "media",
	"kkbox": "media",
	"explorer": "files",
	"totalcmd": "files",
	"files": "files",
	"onecommander": "files",
}

# 把不同軟體分類對應到房間裡貓咪專屬的實體領地位置
CATEGORY_TERRITORY_MAP: Dict[str, str] = {
	"editor": "desk_left",
	"terminal": "pc_vent",
	"browser": "window_sill",
	"chat": "lap",
	"files": "cardboard_box",
	"media": "desk_right",
	"other": "desk_right",
}

# Windows 桌面視窗的類別與標題關鍵字，用來把「桌面」跟一般檔案總管資料夾分開
DESKTOP_WINDOW_CLASSES: FrozenSet[str] = frozenset({
	"progman",
	"workerw",
	"syslistview32",
	"shelldll_defview",
	"desktopbackgroundclass",
})
DESKTOP_TITLES: FrozenSet[str] = frozenset({
	"program manager",
	"desktop",
	"桌面",
	"folderview",
})
# 工作列、開始選單、搜尋列、通知匣等 Windows 暫態系統殼層：不當成新軟體房間，避免和桌面來回切換重複觸發音效
TRANSIENT_SHELL_APPS: FrozenSet[str] = frozenset({
	"searchhost",
	"searchapp",
	"shellexperiencehost",
	"startmenuexperiencehost",
	"lockapp",
	"textinputhost",
	"shellhost",
})
TRANSIENT_SHELL_CLASSES: FrozenSet[str] = frozenset({
	"shell_traywnd",
	"shell_secondarytraywnd",
	"notifyiconoverflowwindow",
	"traynotifywnd",
	"mstasklistwclass",
	"mstaskswwclass",
	"rebarwindow32",
	"dv2controlhost",
	"tasklistthumbnailwnd",
	"multitaskingviewframe",
	"xaml_windowedpopupclass",
	"xamlexplorerhostislandwindow",
	"windows.ui.core.corewindow",
	"toplevelwindowforoverflowxamlisland",
	"foregroundstaging",
	"applicationmanager_desktopshellwindow",
	"taskswitcherwnd",
})
TRANSIENT_SHELL_TITLES: FrozenSet[str] = frozenset({
	"工作列",
	"taskbar",
	"開始",
	"start",
	"通知區域",
	"notification chevron",
	"系統匣溢位",
	"工作檢視",
	"task view",
	"搜尋",
	"search",
})
# 電子貓自己的面板與小遊戲標題前綴：打開面板時保留玩家原本所在房間，不誤判換房
SELF_WINDOW_PREFIXES: Tuple[str, ...] = (
	"nvda 電子貓",
	"3d 逗貓棒",
	"3d 你丟我撿",
	"3d 聽音躲貓貓",
	"抱進懷裡",
	"房間玩具箱",
	"佈置主房間",
	"幫貓咪",
	"選擇要教",
	"跟",
)

ROOM_LABELS: Dict[str, str] = {
	"desktop_home": _("桌面主房間（貓咪的家）"),
	"room_browser": _("窗邊閱覽室（瀏覽器）"),
	"room_editor": _("工作書房（編輯器）"),
	"room_terminal": _("暖風機房（終端機）"),
	"room_chat": _("客廳會客室（通訊軟體）"),
	"room_files": _("儲藏紙箱間（檔案總管）"),
	"room_media": _("視聽劇院（影音軟體）"),
	"room_other": _("其他視窗房間"),
}


def is_self_addon_window(window_title: str = "") -> bool:
	"""判斷這個視窗是不是電子貓自己的互動面板或小遊戲對話框。"""
	title = (window_title or "").strip().lower()
	if not title:
		return False
	return any(title.startswith(prefix) for prefix in SELF_WINDOW_PREFIXES)


def is_transient_shell_window(app_name: str, window_title: str = "", window_class: str = "") -> bool:
	"""辨識工作列、開始選單、搜尋或系統匣等暫態殼層視窗，避免與桌面交替時反覆誤判換房。"""
	norm_app = (app_name or "").strip().lower()
	if norm_app.endswith(".exe"):
		norm_app = norm_app[:-4]
	norm_cls = (window_class or "").strip().lower()
	norm_title = (window_title or "").strip().lower()
	if norm_app in TRANSIENT_SHELL_APPS:
		return True
	if norm_cls in TRANSIENT_SHELL_CLASSES:
		return True
	if norm_app == "explorer" and norm_cls not in ("cabinetwclass", "explorewclass", "#32770") and norm_title in TRANSIENT_SHELL_TITLES:
		return True
	return False


def is_desktop_window(app_name: str, window_title: str = "", window_class: str = "") -> bool:
	"""辨識前景視窗是否為 Windows 桌面主畫面，而不是檔案總管資料夾。"""
	norm_app = (app_name or "").strip().lower()
	if norm_app.endswith(".exe"):
		norm_app = norm_app[:-4]
	if norm_app != "explorer":
		return False
	norm_cls = (window_class or "").strip().lower()
	norm_title = (window_title or "").strip().lower()
	if norm_cls in DESKTOP_WINDOW_CLASSES:
		return True
	if norm_title in DESKTOP_TITLES:
		return True
	if not norm_cls and not norm_title:
		return True
	return False


def classify_room_id(app_name: str, window_title: str = "", window_class: str = "") -> str:
	"""把 Windows 桌面歸類為主房間 desktop_home，其他視窗歸類為對應的次要房間。"""
	if is_desktop_window(app_name, window_title, window_class):
		return "desktop_home"
	cat = classify_app_category(app_name, window_title)
	room_key = f"room_{cat}"
	return room_key if room_key in ROOM_LABELS else "room_other"


def get_territory_for_category(category: str) -> str:
	"""依照目前正在使用的軟體分類，回傳貓咪在房間裡對應的領地座標名稱。"""
	return CATEGORY_TERRITORY_MAP.get(category, "desk_right")

# 終端機輸出、輸入法、進度條等高頻 UIA 雜訊通知特徵，絕不當作系統門鈴提醒
NOISY_NOTIFICATION_ACTIVITIES: FrozenSet[str] = frozenset({
	"terminaltextoutput",
	"consoletype",
	"textinput",
	"ime",
	"caret",
	"progressbar",
	"spinner",
	"live_region",
	"nvda",
})
NOISY_NOTIFICATION_APPS: FrozenSet[str] = frozenset({
	"windowsterminal",
	"cmd",
	"powershell",
	"pwsh",
	"conhost",
	"mintty",
	"wt",
	"nvda",
})
NOISY_NOTIFICATION_CLASSES: FrozenSet[str] = frozenset({
	"termcontrol",
	"cascadia_hosting_window_class",
	"consolewindowclass",
})
_NOTIFICATION_WORD_RE = re.compile(r"[0-9A-Za-z\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff\uac00-\ud7af]")


def is_noisy_system_notification(
	source: str = "",
	text: str = "",
	app_name: str = "",
	window_class: str = "",
) -> bool:
	"""判斷是否為終端機輸出、打字微動畫或空白雜訊通知，避免誤觸貓咪警戒叫聲。"""
	norm_source = (source or "").strip().lower()
	norm_text = (text or "").strip()
	norm_app = (app_name or "").strip().lower()
	if norm_app.endswith(".exe"):
		norm_app = norm_app[:-4]
	norm_cls = (window_class or "").strip().lower()

	if norm_source in NOISY_NOTIFICATION_ACTIVITIES:
		return True
	if any(token in norm_source for token in ("terminal", "console", "typing")):
		return True
	if norm_app in NOISY_NOTIFICATION_APPS:
		return True
	if norm_cls in NOISY_NOTIFICATION_CLASSES:
		return True
	if not norm_source and not norm_text:
		return True
	if norm_text and not _NOTIFICATION_WORD_RE.search(norm_text):
		if not norm_source or norm_source in ("system", "toast", "notification"):
			return True
	return False


# 當瀏覽器分頁標題出現這些影音平台關鍵字時，視同正在播放影片或音樂
MEDIA_TITLE_KEYWORDS: Tuple[str, ...] = (
	"youtube",
	"spotify",
	"netflix",
	"bilibili",
	"twitch",
	"soundcloud",
	"apple music",
	"kkbox",
	"disney+",
	"prime video",
)


def classify_app_category(app_name: str, window_title: str = "") -> str:
	"""把目前前景視窗分類成 browser、editor、terminal、chat、media 或 other。"""
	normalized_app = (app_name or "").strip().lower()
	if normalized_app.endswith(".exe"):
		normalized_app = normalized_app[:-4]

	if normalized_app in APP_CATEGORY_MAP:
		category = APP_CATEGORY_MAP[normalized_app]
		# 瀏覽器如果開著 YouTube 或 Spotify 網頁，會特別判斷為影音播放中
		if category == "browser" and is_media_playing_context(normalized_app, window_title):
			return "media"
		return category

	if is_media_playing_context(normalized_app, window_title):
		return "media"
	return "other"


def is_media_playing_context(app_name: str, window_title: str = "") -> bool:
	"""判斷使用者現在是不是正在看影片、聽歌或聽有聲內容。"""
	normalized_app = (app_name or "").strip().lower()
	if normalized_app.endswith(".exe"):
		normalized_app = normalized_app[:-4]
	if APP_CATEGORY_MAP.get(normalized_app) == "media":
		return True

	normalized_title = (window_title or "").strip().lower()
	return any(keyword in normalized_title for keyword in MEDIA_TITLE_KEYWORDS)


class _LASTINPUTINFO(ctypes.Structure):
	"""對應 Windows API 的系統最後輸入時間結構。"""

	_fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def get_system_idle_seconds() -> float:
	"""查詢使用者已經多久沒有動滑鼠或鍵盤（回傳秒數），失敗時安全回傳 0。"""
	try:
		user32 = ctypes.windll.user32
		kernel32 = ctypes.windll.kernel32
		info = _LASTINPUTINFO()
		info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
		if user32.GetLastInputInfo(ctypes.byref(info)):
			tick = kernel32.GetTickCount()
			elapsed_ms = tick - info.dwTime
			if elapsed_ms < 0:
				elapsed_ms += 0x100000000
			return elapsed_ms / 1000.0
	except Exception:
		pass
	return 0.0


# 會議、語音通話與螢幕錄音軟體執行檔（一偵測到前景是它們就自動完全靜音）
ALWAYS_QUIET_MEETING_APPS: FrozenSet[str] = frozenset({
	"zoom",
	"cpthost",
	"webex",
	"ciscocollabhost",
	"gotomeeting",
	"obs64",
	"obs32",
	"obs",
	"streamlabs obs",
	"bandicam",
})

# 視窗標題出現這些會議、通話或錄音字樣時，即使是在瀏覽器或通訊軟體內也自動靜音
MEETING_TITLE_KEYWORDS: Tuple[str, ...] = (
	"zoom meeting",
	"zoom 會議",
	"google meet",
	"meet -",
	"meet.google.com",
	"microsoft teams",
	"teams 會議",
	"通話中",
	"語音通話",
	"視訊通話",
	"voice call",
	"video call",
	"in a call",
	"huddle",
	"webex",
	"jitsi meet",
	"正在錄製",
	"recording",
)


def is_meeting_or_call_context(app_name: str, window_title: str = "") -> bool:
	"""判斷使用者目前是否正在開線上會議、語音／視訊通話或螢幕錄音。"""
	normalized_app = (app_name or "").strip().lower()
	if normalized_app.endswith(".exe"):
		normalized_app = normalized_app[:-4]
	if normalized_app in ALWAYS_QUIET_MEETING_APPS:
		return True

	normalized_title = (window_title or "").strip().lower()
	return any(keyword in normalized_title for keyword in MEETING_TITLE_KEYWORDS)


DEFAULT_RATE_BREAKER_POLICIES: Dict[str, Tuple[int, float, float]] = {
	"notify": (8, 5.0, 30.0),
	"fg": (12, 4.0, 15.0),
	"focus": (40, 3.0, 10.0),
	"key": (120, 2.0, 10.0),
	"sensor": (6, 60.0, 120.0),
}


class EventRateBreaker:
	"""統一外部事件速率熔斷器：任何來源瞬間暴衝超過門檻就短暫停收，防止洗爆佇列或連叫。"""

	def __init__(
		self,
		clock: Optional[Callable[[], float]] = None,
		policies: Optional[Dict[str, Tuple[int, float, float]]] = None,
		on_trip: Optional[Callable[[str, float], None]] = None,
	):
		self.clock = clock or time.monotonic
		self._policies: Dict[str, Tuple[int, float, float]] = dict(
			DEFAULT_RATE_BREAKER_POLICIES if policies is None else policies
		)
		self._on_trip = on_trip
		self._lock = threading.Lock()
		self._timestamps: Dict[str, Deque[float]] = {k: deque() for k in self._policies}
		self._open_until: Dict[str, float] = {k: -9999.0 for k in self._policies}
		self._trip_counts: Dict[str, int] = {k: 0 for k in self._policies}
		self._dropped_counts: Dict[str, int] = {k: 0 for k in self._policies}

	def allow(self, channel: str, now_ts: Optional[float] = None) -> bool:
		"""檢查指定事件通道是否允許通過；若在時間窗內超量則觸發熔斷並進入冷卻期。"""
		policy = self._policies.get(channel)
		if policy is None:
			return True
		max_events, window_sec, cooldown_sec = policy
		now = self.clock() if now_ts is None else now_ts
		tripped_cooldown: Optional[float] = None

		with self._lock:
			if now < self._open_until.get(channel, -9999.0):
				self._dropped_counts[channel] = self._dropped_counts.get(channel, 0) + 1
				return False

			dq = self._timestamps.setdefault(channel, deque())
			cutoff = now - window_sec
			while dq and dq[0] <= cutoff:
				dq.popleft()

			if len(dq) >= max_events:
				self._open_until[channel] = now + cooldown_sec
				dq.clear()
				self._trip_counts[channel] = self._trip_counts.get(channel, 0) + 1
				self._dropped_counts[channel] = self._dropped_counts.get(channel, 0) + 1
				tripped_cooldown = cooldown_sec
			else:
				dq.append(now)

		if tripped_cooldown is not None:
			if self._on_trip is not None:
				try:
					self._on_trip(channel, tripped_cooldown)
				except Exception:
					pass
			return False
		return True

	def is_open(self, channel: str, now_ts: Optional[float] = None) -> bool:
		"""查詢指定通道目前是否正處於熔斷冷卻中。"""
		now = self.clock() if now_ts is None else now_ts
		with self._lock:
			return now < self._open_until.get(channel, -9999.0)

	def get_health_snapshot(self, now_ts: Optional[float] = None) -> Dict[str, Dict[str, object]]:
		"""回傳各事件通道的熔斷次數、已攔截筆數與是否正在冷卻，方便診斷問題。"""
		now = self.clock() if now_ts is None else now_ts
		with self._lock:
			return {
				ch: {
					"open": now < self._open_until.get(ch, -9999.0),
					"trips": self._trip_counts.get(ch, 0),
					"dropped": self._dropped_counts.get(ch, 0),
				}
				for ch in self._policies
			}


class ContextWatcher:
	"""追蹤視窗切換、影音播放狀態與快速打字／刪除鍵的輕量感知器。"""

	def __init__(self, clock: Optional[Callable[[], float]] = None):
		self.clock = clock or time.monotonic
		self.current_app: str = ""
		self.current_category: str = "other"
		self.current_room_id: str = "desktop_home"
		self.media_quiet: bool = False
		self.meeting_quiet: bool = False
		self.is_protected_focus: bool = False

		# 記錄最近 20 次打字按鍵與最近 12 次導覽鍵時間，把「敲字」跟「NVDA 看文章」清楚分開
		self._key_times: Deque[float] = deque(maxlen=20)
		self._nav_key_times: Deque[float] = deque(maxlen=12)
		self._reading_mode_until: float = 0.0
		self._last_reading_cue_ts: float = -9999.0
		self._last_notification_ts: float = -999.0
		self._last_switch_ts: float = -999.0
		self._last_delete_ts: float = -999.0
		self._last_rapid_typing_ts: float = -999.0
		self._last_typing_pause_ts: float = -999.0
		self._last_cheer_ts: float = -999.0
		self._last_jealous_ts: float = -9999.0
		self._last_key_ts: float = 0.0
		self._last_any_activity_ts: float = self.clock()
		self._typing_burst_count: int = 0
		self._paragraph_key_count: int = 0
		self._unattended_work_keys: int = 0
		self._pending_idle_return_sec: Optional[float] = None

	def is_user_actively_typing(self, now_ts: Optional[float] = None) -> bool:
		"""判斷使用者最近 5 秒內是不是正在打字，讓貓咪知道何時不要太吵。"""
		now = self.clock() if now_ts is None else now_ts
		return (now - self._last_key_ts) <= 5.0 if self._last_key_ts > 0 else False

	def is_user_reading(self, now_ts: Optional[float] = None) -> bool:
		"""判斷使用者目前是否正處於連續方向鍵／翻頁鍵閱讀長文的伴讀期間。"""
		now = self.clock() if now_ts is None else now_ts
		return now < self._reading_mode_until

	def is_auto_quiet(self, meeting_auto_mute: bool = True) -> bool:
		"""判斷目前是否因影音播放或線上會議／通話而進入自動靜音。"""
		return self.media_quiet or (bool(meeting_auto_mute) and self.meeting_quiet)

	def on_focus_change(self, is_protected: bool) -> None:
		"""記錄目前 NVDA 焦點是否位在密碼欄位，用來立即封鎖搗蛋行為。"""
		self.is_protected_focus = bool(is_protected)

	def is_mischief_safe(self) -> bool:
		"""確認現在是否適合做純音效小搗蛋：密碼欄與終端機一律安全停用。"""
		if self.is_protected_focus:
			return False
		if self.current_category == "terminal":
			return False
		return True

	def on_system_notification(
		self,
		source: str = "",
		text: str = "",
		now_ts: Optional[float] = None,
		app_name: str = "",
		window_class: str = "",
	) -> Optional[Dict[str, str]]:
		"""當 Windows 跳出通知或警示視窗時，先濾掉終端機等雜訊再套用 45 秒冷卻。"""
		if is_noisy_system_notification(source, text, app_name=app_name, window_class=window_class):
			return None
		now = self.clock() if now_ts is None else now_ts
		if (now - self._last_notification_ts) < 45.0:
			return None
		self._last_notification_ts = now
		return {
			"type": "system_notification",
			"source": (source or "").strip(),
			"text": (text or "").strip(),
		}

	def on_foreground_change(
		self,
		app_name: str,
		window_title: str = "",
		now_ts: Optional[float] = None,
		window_class: str = "",
	) -> Optional[Dict[str, str]]:
		"""當使用者切換視窗時快速更新情境與房間狀態，並依冷卻時間決定是否觸發反應。"""
		clean_app = (app_name or "").strip().lower()
		clean_title = (window_title or "").strip()
		clean_class = (window_class or "").strip()
		if not clean_app and not clean_title and not clean_class:
			return None
		if is_self_addon_window(clean_title) or is_transient_shell_window(clean_app, clean_title, clean_class):
			return None
		now = self.clock() if now_ts is None else now_ts
		new_category = classify_app_category(clean_app, clean_title)
		new_room_id = classify_room_id(clean_app, clean_title, clean_class)
		is_media = is_media_playing_context(clean_app, clean_title)
		is_meeting = is_meeting_or_call_context(clean_app, clean_title)

		app_changed = (
			clean_app != self.current_app
			or new_category != self.current_category
			or new_room_id != self.current_room_id
		)
		self.current_app = clean_app
		self.current_category = new_category
		self.current_room_id = new_room_id
		self.media_quiet = is_media
		self.meeting_quiet = is_meeting

		if not app_changed:
			return None

		# 至少間隔 8 秒才再觸發一次切換視窗反應，避免 Alt+Tab 連按時一直吵
		if (now - self._last_switch_ts) < 8.0:
			return None
		self._last_switch_ts = now
		return {
			"type": "app_switch",
			"category": new_category,
			"room_id": new_room_id,
			"is_desktop": "1" if new_room_id == "desktop_home" else "0",
			"app_name": clean_app,
			"media_quiet": "1" if is_media else "0",
			"meeting_quiet": "1" if is_meeting else "0",
		}

	def on_raw_key(
		self,
		vk_code: int,
		pressed: bool,
		now_ts: Optional[float] = None,
	) -> Optional[Dict[str, str]]:
		"""處理底層按鍵通知（只看按下瞬間），偵測離開回來、Delete 鍵或連續快速打字。"""
		if not pressed:
			return None

		now = self.clock() if now_ts is None else now_ts
		idle_gap = now - self._last_any_activity_ts
		self._last_any_activity_ts = now

		# 如果超過 15 分鐘沒碰電腦，剛回來敲第一下鍵盤時記下來，讓貓咪去迎接你
		if idle_gap >= 900.0:
			self._pending_idle_return_sec = idle_gap

		if vk_code == VK_DELETE:
			self._last_key_ts = now
			self._typing_burst_count += 1
			self._paragraph_key_count = 0
			if (now - self._last_delete_ts) >= 6.0:
				self._last_delete_ts = now
				return {"type": "delete_key"}
			return None

		# 連續敲滿 20 個字後按下 Enter，觸發專屬小啦啦隊幫主人歡呼
		if vk_code == VK_RETURN:
			self._last_key_ts = now
			self._typing_burst_count += 1
			count = self._paragraph_key_count
			self._paragraph_key_count = 0
			if count >= 20 and (now - self._last_cheer_ts) >= 120.0:
				self._last_cheer_ts = now
				return {"type": "paragraph_done"}
			return None

		# 方向鍵與翻頁鍵代表使用者正在聽 NVDA 讀文章，不計入快速打字，改為開啟安靜伴讀模式
		if vk_code in READING_NAV_VK_CODES:
			self._nav_key_times.append(now)
			if len(self._nav_key_times) >= 10 and (now - self._nav_key_times[0]) <= 6.0:
				self._reading_mode_until = now + 20.0
				if (now - self._last_reading_cue_ts) >= 300.0:
					self._last_reading_cue_ts = now
					return {"type": "reading_companion"}
			return None

		# 修飾鍵、Tab、功能鍵等非打字鍵不影響打字節奏與吃醋累計
		if vk_code in NON_TYPING_VK_CODES:
			return None

		self._last_key_ts = now
		self._typing_burst_count += 1
		if self.current_category in ("chat", "editor"):
			self._unattended_work_keys += 1

		if idle_gap > 25.0:
			self._paragraph_key_count = 1
		else:
			self._paragraph_key_count += 1

		self._key_times.append(now)
		# 在 3 秒內連續敲滿 15 個真實打字鍵，判斷為快速打字，最多每 25 秒好奇湊過來看一次
		if len(self._key_times) >= 15 and (now - self._key_times[0]) <= 3.0:
			if (now - self._last_rapid_typing_ts) >= 25.0:
				self._last_rapid_typing_ts = now
				return {"type": "rapid_typing"}
		return None

	def pop_idle_return_seconds(self) -> Optional[float]:
		"""取出剛累積到的離座秒數（若有的話），避免重複觸發迎接。"""
		val = self._pending_idle_return_sec
		self._pending_idle_return_sec = None
		return val

	def check_typing_pause(self, now_ts: Optional[float] = None) -> Optional[Dict[str, str]]:
		"""當你打了一段字（至少 8 下）又剛好停下來喘口氣 3.5 秒，回傳陪工蹭蹭時機。"""
		now = self.clock() if now_ts is None else now_ts
		if self._last_key_ts <= 0 or self._typing_burst_count < 8:
			return None
		idle = now - self._last_key_ts
		if 3.5 <= idle <= 10.0 and (now - self._last_typing_pause_ts) >= 90.0:
			self._last_typing_pause_ts = now
			self._typing_burst_count = 0
			return {"type": "typing_pause"}
		if idle > 12.0:
			self._typing_burst_count = 0
		return None

	def check_jealousy_trigger(
		self,
		last_cat_interaction_ts: float,
		now_ts: Optional[float] = None,
	) -> Optional[Dict[str, str]]:
		"""在聊天軟體或編輯器打字很久都沒理貓咪時，觸發貓咪吃醋爭寵。"""
		now = self.clock() if now_ts is None else now_ts
		if self.is_user_reading(now):
			return None
		if self.current_category not in ("chat", "editor"):
			return None
		if self._unattended_work_keys < 40:
			return None
		if (now - last_cat_interaction_ts) < 600.0:
			return None
		if (now - self._last_jealous_ts) < 1200.0:
			return None
		self._last_jealous_ts = now
		self._unattended_work_keys = 0
		return {"type": "jealous_trigger"}
