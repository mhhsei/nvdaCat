"""Windows 系統感測器：低頻讀取電腦硬體與系統真實狀態，讓電子貓真正住進你的電腦裡。

這個模組只使用 Python 標準函式庫與 Windows 原生 `ctypes`（`kernel32`, `shell32`）：
1. 讀取 CPU 系統時間（`GetSystemTimes`）計算工作負載，電腦發燙時貓咪會跑去散熱口取暖。
2. 讀取電源與電池狀態（`GetSystemPowerStatus`），低電量沒插電時催主人插電，剛插上電源線時好奇聞一下。
3. 查詢資源回收筒真實項目數量（`SHQueryRecycleBinW`），垃圾越多貓咪翻起來越開心，清空時牠還會愣住抱怨。
4. 偵測可移除磁碟機變化（`GetLogicalDrives` + `GetDriveTypeW`），插上隨身碟或外接裝置時像外客進門一樣警戒嗅嗅。
5. 比較系統真實牆上時鐘（`time.time`）與單調時鐘（`time.monotonic`）的落差，精準察覺電腦剛從睡眠或休眠喚醒。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from dataclasses import dataclass
import time
from typing import Callable, Dict, List, Optional, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# Windows GetDriveTypeW 回傳值：2 代表可移除式磁碟（例如隨身碟或外接讀卡機）
DRIVE_REMOVABLE = 2


class _FILETIME(ctypes.Structure):
	"""對應 Windows FILETIME 結構，用來承接 64 位元的系統時間刻度。"""

	_fields_ = [
		("dwLowDateTime", wintypes.DWORD),
		("dwHighDateTime", wintypes.DWORD),
	]

	def to_int(self) -> int:
		"""把高低兩組 32 位元整數合併成單一 64 位元時間刻度。"""
		return (int(self.dwHighDateTime) << 32) | int(self.dwLowDateTime)


class _SYSTEM_POWER_STATUS(ctypes.Structure):
	"""對應 Windows SYSTEM_POWER_STATUS 結構，用來讀取插電狀態與電池百分比。"""

	_fields_ = [
		("ACLineStatus", ctypes.c_ubyte),
		("BatteryFlag", ctypes.c_ubyte),
		("BatteryLifePercent", ctypes.c_ubyte),
		("SystemStatusFlag", ctypes.c_ubyte),
		("BatteryLifeTime", wintypes.DWORD),
		("BatteryFullLifeTime", wintypes.DWORD),
	]


class _SHQUERYRBINFO(ctypes.Structure):
	"""對應 Windows SHQUERYRBINFO 結構，用來查詢資源回收筒內的檔案數量與大小。"""

	_fields_ = [
		("cbSize", wintypes.DWORD),
		("i64Size", ctypes.c_int64),
		("i64NumItems", ctypes.c_int64),
	]


def _ensure_winapi_signatures() -> None:
	"""明確設定 Windows API 函式的參數型別與回傳型別，確保 64 位元 Python 3.13 呼叫指標不會被截斷。"""
	if getattr(_ensure_winapi_signatures, "_configured", False):
		return
	try:
		kernel32 = ctypes.windll.kernel32
		shell32 = ctypes.windll.shell32
		kernel32.GetSystemTimes.argtypes = [
			ctypes.POINTER(_FILETIME),
			ctypes.POINTER(_FILETIME),
			ctypes.POINTER(_FILETIME),
		]
		kernel32.GetSystemTimes.restype = wintypes.BOOL
		kernel32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(_SYSTEM_POWER_STATUS)]
		kernel32.GetSystemPowerStatus.restype = wintypes.BOOL
		kernel32.GetLogicalDrives.argtypes = []
		kernel32.GetLogicalDrives.restype = wintypes.DWORD
		kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
		kernel32.GetDriveTypeW.restype = wintypes.UINT
		shell32.SHQueryRecycleBinW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_SHQUERYRBINFO)]
		shell32.SHQueryRecycleBinW.restype = ctypes.c_long
		_ensure_winapi_signatures._configured = True  # type: ignore[attr-defined]
	except Exception:
		pass


def read_system_times() -> Optional[Tuple[int, int, int]]:
	"""呼叫 Windows GetSystemTimes，回傳 (idle, kernel, user) 三組累計刻度。"""
	try:
		_ensure_winapi_signatures()
		kernel32 = ctypes.windll.kernel32
		idle = _FILETIME()
		kernel = _FILETIME()
		user = _FILETIME()
		if kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
			return idle.to_int(), kernel.to_int(), user.to_int()
	except Exception:
		pass
	return None


def read_power_status() -> Tuple[Optional[int], Optional[bool]]:
	"""呼叫 Windows GetSystemPowerStatus，回傳 (電池百分比, 是否已接上電源)。

	如果是桌上型電腦（沒有電池）或系統回傳未知（255），電池百分比會回傳 None。
	"""
	try:
		_ensure_winapi_signatures()
		kernel32 = ctypes.windll.kernel32
		status = _SYSTEM_POWER_STATUS()
		if kernel32.GetSystemPowerStatus(ctypes.byref(status)):
			ac_plugged: Optional[bool]
			if status.ACLineStatus == 1:
				ac_plugged = True
			elif status.ACLineStatus == 0:
				ac_plugged = False
			else:
				ac_plugged = None

			# BatteryFlag 第 7 位元（128）表示這台電腦沒有系統電池；255 表示電量未知
			no_battery = bool(status.BatteryFlag & 128)
			if no_battery or status.BatteryLifePercent == 255:
				battery_pct: Optional[int] = None
			else:
				battery_pct = max(0, min(100, int(status.BatteryLifePercent)))
			return battery_pct, ac_plugged
	except Exception:
		pass
	return None, None


def read_recycle_bin_items() -> int:
	"""呼叫 Windows SHQueryRecycleBinW 查詢資源回收筒裡目前有幾個檔案或項目。"""
	try:
		_ensure_winapi_signatures()
		shell32 = ctypes.windll.shell32
		info = _SHQUERYRBINFO()
		info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
		# 回傳值 0 代表 S_OK；傳入 None 代表查詢所有磁碟的資源回收筒總和
		hr = shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
		if hr == 0:
			return max(0, int(info.i64NumItems))
	except Exception:
		pass
	return 0


def read_removable_drive_mask() -> int:
	"""掃描所有邏輯磁碟機代號，回傳屬於「可移除裝置」的位元遮罩。"""
	try:
		_ensure_winapi_signatures()
		kernel32 = ctypes.windll.kernel32
		all_mask = int(kernel32.GetLogicalDrives())
		removable_mask = 0
		for idx in range(26):
			bit = 1 << idx
			if not (all_mask & bit):
				continue
			drive_root = f"{chr(ord('A') + idx)}:\\"
			if int(kernel32.GetDriveTypeW(drive_root)) == DRIVE_REMOVABLE:
				removable_mask |= bit
		return removable_mask
	except Exception:
		pass
	return 0


@dataclass(frozen=True)
class SystemSnapshot:
	"""紀錄單次取樣到的 Windows 電腦環境狀態快照。"""

	cpu_load_pct: float
	battery_percent: Optional[int]
	ac_plugged: Optional[bool]
	recycle_bin_items: int
	removable_drive_mask: int
	wall_ts: float
	mono_ts: float


class SystemSensorReader:
	"""低頻巡檢 Windows 系統狀態，並比對前後差異產生貓咪能聽懂的真實事件。"""

	def __init__(
		self,
		wall_clock: Optional[Callable[[], float]] = None,
		mono_clock: Optional[Callable[[], float]] = None,
		cpu_probe: Optional[Callable[[], Optional[Tuple[int, int, int]]]] = None,
		power_probe: Optional[Callable[[], Tuple[Optional[int], Optional[bool]]]] = None,
		recycle_probe: Optional[Callable[[], int]] = None,
		drive_probe: Optional[Callable[[], int]] = None,
	):
		self.wall_clock = wall_clock or time.time
		self.mono_clock = mono_clock or time.monotonic
		self._cpu_probe = cpu_probe or read_system_times
		self._power_probe = power_probe or read_power_status
		self._recycle_probe = recycle_probe or read_recycle_bin_items
		self._drive_probe = drive_probe or read_removable_drive_mask

		self._last_cpu_times: Optional[Tuple[int, int, int]] = None
		self._last_snapshot: Optional[SystemSnapshot] = None
		self._last_battery_low_ts: float = -9999.0
		self._last_cpu_warm_ts: float = -9999.0
		self._recycle_cache_val: int = 0
		self._recycle_cache_ts: float = -9999.0

	def _compute_cpu_load(self) -> float:
		"""比對前後兩次系統刻度，算出這段期間的真實 CPU 使用率百分比（0 到 100）。"""
		current = self._cpu_probe()
		if current is None:
			return 0.0
		prev = self._last_cpu_times
		self._last_cpu_times = current
		if prev is None:
			return 0.0

		idle_delta = current[0] - prev[0]
		kernel_delta = current[1] - prev[1]
		user_delta = current[2] - prev[2]
		# Windows 的 GetSystemTimes 中，kernel_time 本身已經包含 idle_time
		total_delta = kernel_delta + user_delta
		if total_delta <= 0:
			return 0.0
		busy_delta = max(0, total_delta - idle_delta)
		return max(0.0, min(100.0, (busy_delta / float(total_delta)) * 100.0))

	def sample(self) -> SystemSnapshot:
		"""讀取當下完整的電腦硬體與系統環境快照（真實回收筒查詢每 90 秒快取一次以免拖慢磁碟）。"""
		cpu_load = self._compute_cpu_load()
		battery_pct, ac_plugged = self._power_probe()
		mono_now = float(self.mono_clock())
		if self._recycle_probe is read_recycle_bin_items and (mono_now - self._recycle_cache_ts) < 90.0:
			recycle_items = self._recycle_cache_val
		else:
			recycle_items = max(0, int(self._recycle_probe()))
			self._recycle_cache_val = recycle_items
			self._recycle_cache_ts = mono_now
		drive_mask = int(self._drive_probe())
		return SystemSnapshot(
			cpu_load_pct=round(cpu_load, 1),
			battery_percent=battery_pct,
			ac_plugged=ac_plugged,
			recycle_bin_items=recycle_items,
			removable_drive_mask=drive_mask,
			wall_ts=float(self.wall_clock()),
			mono_ts=mono_now,
		)

	def poll_events(self) -> Tuple[SystemSnapshot, List[Dict[str, object]]]:
		"""比較這次與上次的電腦狀態，找出剛發生的休眠喚醒、插拔電源、USB 或 CPU 變熱事件。"""
		snap = self.sample()
		prev = self._last_snapshot
		self._last_snapshot = snap
		if prev is None:
			# 第一次取樣只建立基準線，不對開機當下原本就插著的設備誤觸發事件
			return snap, []

		events: List[Dict[str, object]] = []
		now_mono = snap.mono_ts

		# 1. 休眠／睡眠喚醒偵測：系統牆上時間比單調時鐘多跳了 120 秒以上，代表電腦剛剛睡醒
		wall_jump = snap.wall_ts - prev.wall_ts
		mono_jump = snap.mono_ts - prev.mono_ts
		if (wall_jump - mono_jump) >= 120.0:
			events.append({
				"type": "sleep_wake",
				"slept_seconds": max(0.0, wall_jump - mono_jump),
			})

		# 2. 電源線插拔變化
		if prev.ac_plugged is False and snap.ac_plugged is True:
			events.append({"type": "power_plugged"})
		elif prev.ac_plugged is True and snap.ac_plugged is False:
			events.append({"type": "power_unplugged"})

		# 3. 筆電低電量未插電警告（冷卻 600 秒避免一直吵）
		if (
			snap.battery_percent is not None
			and snap.battery_percent <= 20
			and snap.ac_plugged is False
			and (now_mono - self._last_battery_low_ts) >= 600.0
		):
			self._last_battery_low_ts = now_mono
			events.append({
				"type": "battery_low",
				"battery_percent": snap.battery_percent,
			})

		# 4. 偵測新插入的可移除磁碟（USB 隨身碟、外接讀卡機等）
		newly_added_drives = snap.removable_drive_mask & ~prev.removable_drive_mask
		if newly_added_drives != 0:
			events.append({
				"type": "usb_connected",
				"drive_mask": newly_added_drives,
			})

		# 5. 偵測使用者剛剛清空了資源回收筒
		if prev.recycle_bin_items >= 1 and snap.recycle_bin_items == 0:
			events.append({
				"type": "recycle_bin_emptied",
				"previous_items": prev.recycle_bin_items,
			})

		# 6. CPU 高負載發熱取暖（冷卻 300 秒）
		if snap.cpu_load_pct >= 65.0 and (now_mono - self._last_cpu_warm_ts) >= 300.0:
			self._last_cpu_warm_ts = now_mono
			events.append({
				"type": "cpu_warm",
				"cpu_load_pct": snap.cpu_load_pct,
			})

		return snap, events
