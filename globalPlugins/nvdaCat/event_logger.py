"""電子貓專屬完整事件與播音紀錄器：讓所有發生過的事情一目了然，不用翻 NVDA 日誌。

這個模組把所有事件安全寫入獨立的 `nvdaCat_events.log`（位於存檔同目錄）：
1. 非同步背景寫入：在背景執行緒批次寫盤，絕不阻塞 NVDA 主執行緒與按鍵報讀。
2. 零遺漏設計：包含啟動、互動、語音播報／被靜音、音效播放／被冷卻抑制、視窗切換、會議靜音、系統感測、背景貓腦／世界演進、熔斷保護與錯誤異常。
3. 高頻雜訊聚合：終端機輸出等高頻雜訊不會洗爆磁碟，而是定時統計次數並留下一行摘要（例如 count=62）。
4. 自動檔案輪替：超過上限（預設 2 MB）自動輪替為 `nvdaCat_events.old.log`，長期掛機也不會吃滿硬碟。
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
import os
import queue
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


def resolve_default_log_path(save_path: Optional[str] = None) -> str:
	"""決定電子貓專屬紀錄檔路徑：優先放在存檔同一層資料夾（NVDA 設定目錄或測試暫存目錄）。"""
	if save_path:
		return os.path.join(os.path.dirname(os.path.abspath(save_path)), "nvdaCat_events.log")
	try:
		import NVDAState
		config_dir = NVDAState.WritePaths.configDir
		if config_dir:
			return os.path.join(config_dir, "nvdaCat_events.log")
	except Exception:
		pass
	return os.path.join(os.path.dirname(__file__), "nvdaCat_events.log")


def _sanitize_text(value: object, max_len: int = 220) -> str:
	"""把換行與多餘空白整理成單行文字，確保每筆事件在紀錄檔裡都嚴格佔用一行。"""
	text = str(value if value is not None else "")
	text = text.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
	if len(text) > max_len:
		return text[: max_len - 3] + "..."
	return text


def _format_field_value(value: object) -> str:
	"""將欄位值格式化成簡潔易讀的文字（保留布林、浮點數與座標格式）。"""
	if isinstance(value, bool):
		return "true" if value else "false"
	if isinstance(value, float):
		return f"{value:.2f}"
	if isinstance(value, (tuple, list)):
		parts = [_format_field_value(v) for v in value]
		return f"({','.join(parts)})"
	return _sanitize_text(value, max_len=120)


class CatEventLogger:
	"""執行緒安全、具備雜訊聚合與自動輪替能力的電子貓專屬事件紀錄器。"""

	def __init__(
		self,
		log_path: Optional[str] = None,
		max_bytes: int = 2 * 1024 * 1024,
		max_recent: int = 200,
		clock: Optional[Callable[[], float]] = None,
		async_write: bool = True,
	):
		self.log_path = log_path or resolve_default_log_path()
		self.max_bytes = max(4096, int(max_bytes))
		self.clock = clock or time.time
		self._async_write = bool(async_write)

		self._lock = threading.Lock()
		self._io_lock = threading.Lock()
		self._recent: Deque[str] = deque(maxlen=max(20, int(max_recent)))
		self._recent_summaries: Deque[str] = deque(maxlen=max(20, int(max_recent)))
		self._noise_buckets: Dict[str, Dict[str, Any]] = {}

		self._write_queue: queue.SimpleQueue[Optional[str]] = queue.SimpleQueue()
		self._stop_event = threading.Event()
		self._writer_thread: Optional[threading.Thread] = None
		if self._async_write:
			self._writer_thread = threading.Thread(
				target=self._writer_loop,
				name="nvdaCat-EventLogWriter",
				daemon=True,
			)
			self._writer_thread.start()

	def _wall_timestamp(self) -> float:
		"""取得真實牆鐘時間戳記；若外部注入 monotonic 虛擬時鐘（<1e9）則改用真實系統時間。"""
		try:
			ts = float(self.clock())
			if ts >= 1_000_000_000.0:
				return ts
		except Exception:
			pass
		return time.time()

	def _monotonic_now(self) -> float:
		"""取得用於計算間隔秒數的時間值。"""
		try:
			return float(self.clock())
		except Exception:
			return time.monotonic()

	def _format_line(self, category: str, event: str, summary: str, fields: Dict[str, object]) -> tuple[str, str]:
		"""組裝標準單行紀錄文字與給 NVDA 朗讀的精簡時間摘要。"""
		ts = self._wall_timestamp()
		dt = datetime.fromtimestamp(ts)
		stamp_full = dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{int(dt.microsecond / 1000):03d}"
		stamp_short = dt.strftime("%H:%M:%S")
		cat = _sanitize_text(category or "EVENT", max_len=24).upper()
		ev = _sanitize_text(event or "unknown", max_len=48)
		clean_summary = _sanitize_text(summary or ev, max_len=220)

		field_parts: List[str] = []
		for key, val in fields.items():
			if val is None or val == "":
				continue
			k_clean = _sanitize_text(key, max_len=32).replace(" ", "_")
			v_clean = _format_field_value(val)
			if v_clean != "":
				field_parts.append(f"{k_clean}={v_clean}")

		if field_parts:
			line = f"[{stamp_full}] [{cat}] {ev} | {clean_summary} | {' '.join(field_parts)}"
		else:
			line = f"[{stamp_full}] [{cat}] {ev} | {clean_summary}"
		short_line = f"[{stamp_short}] {clean_summary}"
		return line, short_line

	def log(self, category: str, event: str, summary: str = "", /, **fields: object) -> str:
		"""立即記錄一筆事件到記憶體環狀緩衝與專屬紀錄檔（非同步模式下絕不阻塞）。"""
		line, short_line = self._format_line(category, event, summary, fields)
		with self._lock:
			self._recent.append(line)
			self._recent_summaries.append(short_line)
		if self._async_write and not self._stop_event.is_set():
			self._write_queue.put(line)
		else:
			self._write_lines([line])
		return line

	def record_filtered_noise(
		self,
		key: str,
		category: str = "NOTIFY",
		summary: str = "",
		flush_interval_sec: float = 15.0,
		**last_fields: object,
	) -> None:
		"""聚合記錄高頻被攔截雜訊（例如終端機輸出），定時吐出一行帶次數的統計而不洗爆磁碟。"""
		now = self._monotonic_now()
		to_emit: Optional[tuple[str, str, str, Dict[str, object]]] = None
		with self._lock:
			bucket = self._noise_buckets.get(key)
			if bucket is None:
				bucket = {
					"category": category,
					"summary": summary or key,
					"count": 1,
					"first_ts": now,
					"last_ts": now,
					"fields": dict(last_fields),
					"interval": max(1.0, float(flush_interval_sec)),
				}
				self._noise_buckets[key] = bucket
			else:
				bucket["count"] = int(bucket["count"]) + 1
				bucket["last_ts"] = now
				bucket["fields"] = dict(last_fields)
				if (now - float(bucket["first_ts"])) >= float(bucket["interval"]):
					to_emit = self._pop_noise_bucket_locked(key)

		if to_emit is not None:
			cat, ev, msg, payload = to_emit
			self.log(cat, ev, msg, **payload)

	def _pop_noise_bucket_locked(self, key: str) -> Optional[tuple[str, str, str, Dict[str, object]]]:
		"""在持有 self._lock 時取出並清空指定的雜訊聚合桶，準備寫入紀錄。"""
		bucket = self._noise_buckets.pop(key, None)
		if not bucket:
			return None
		payload = dict(bucket.get("fields") or {})
		payload["count"] = int(bucket.get("count") or 1)
		return (
			str(bucket.get("category") or "NOTIFY"),
			str(key),
			str(bucket.get("summary") or key),
			payload,
		)

	def flush_filtered_noise(self, force: bool = False) -> None:
		"""將到期（或 force=True 時全部）聚合中的雜訊計數立即寫成正式紀錄行。"""
		now = self._monotonic_now()
		pending: List[tuple[str, str, str, Dict[str, object]]] = []
		with self._lock:
			keys = list(self._noise_buckets.keys())
			for k in keys:
				bucket = self._noise_buckets[k]
				if force or (now - float(bucket["first_ts"])) >= float(bucket["interval"]):
					item = self._pop_noise_bucket_locked(k)
					if item is not None:
						pending.append(item)
		for cat, ev, msg, payload in pending:
			self.log(cat, ev, msg, **payload)

	def get_recent_entries(self, limit: int = 10, categories: Optional[Sequence[str]] = None) -> List[str]:
		"""取得最近 N 筆完整事件紀錄行，可用類別過濾。"""
		self.flush_filtered_noise(force=False)
		allowed = {c.upper() for c in categories} if categories else None
		with self._lock:
			items = list(self._recent)
		if allowed is not None:
			items = [line for line in items if any(f"[{c}]" in line for c in allowed)]
		if limit <= 0:
			return []
		return items[-limit:]

	def get_recent_summaries(self, limit: int = 8) -> List[str]:
		"""取得最近 N 筆適合 NVDA 語音直接唸出的精簡事件摘要。"""
		self.flush_filtered_noise(force=False)
		with self._lock:
			items = list(self._recent_summaries)
		if limit <= 0:
			return []
		return items[-limit:]

	def _write_lines(self, lines: List[str]) -> None:
		"""將多筆紀錄安全寫入磁碟，檔案超過上限時自動輪替成 .old.log，絕不丟出例外。"""
		if not lines:
			return
		with self._io_lock:
			try:
				parent = os.path.dirname(os.path.abspath(self.log_path))
				if parent:
					os.makedirs(parent, exist_ok=True)
				if os.path.exists(self.log_path) and os.path.getsize(self.log_path) >= self.max_bytes:
					base, ext = os.path.splitext(self.log_path)
					old_path = f"{base}.old{ext or '.log'}"
					try:
						os.replace(self.log_path, old_path)
					except OSError:
						pass
				with open(self.log_path, "a", encoding="utf-8") as handle:
					for line in lines:
						handle.write(line + "\n")
					handle.flush()
			except Exception:
				pass

	def _drain_pending_lines(self) -> List[str]:
		"""從非同步寫入佇列取出目前全部待寫入的紀錄行。"""
		batch: List[str] = []
		while True:
			try:
				item = self._write_queue.get_nowait()
			except queue.Empty:
				break
			if item is not None:
				batch.append(item)
		return batch

	def _writer_loop(self) -> None:
		"""背景寫檔執行緒：等待首筆事件後順便批次消化同時間進來的多筆紀錄。"""
		while not self._stop_event.is_set():
			try:
				first = self._write_queue.get(timeout=0.3)
			except queue.Empty:
				continue
			if first is None:
				break
			batch = [first] + self._drain_pending_lines()
			self._write_lines(batch)
		remaining = self._drain_pending_lines()
		if remaining:
			self._write_lines(remaining)

	def flush(self) -> None:
		"""強制結算雜訊統計並將佇列內全部待寫入紀錄同步落盤。"""
		self.flush_filtered_noise(force=True)
		pending = self._drain_pending_lines()
		if pending:
			self._write_lines(pending)

	def close(self) -> None:
		"""結束紀錄器前先結算全部暫存並等待背景寫檔執行緒乾淨收尾。"""
		self.flush_filtered_noise(force=True)
		self._stop_event.set()
		if self._writer_thread is not None:
			self._write_queue.put(None)
			if self._writer_thread.is_alive():
				self._writer_thread.join(timeout=2.0)
			self._writer_thread = None
		remaining = self._drain_pending_lines()
		if remaining:
			self._write_lines(remaining)
