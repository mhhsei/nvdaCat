"""背景自動檢查並下載 GitHub Release 新版附加元件模組。

設計原則：
1. 絕不卡住 NVDA：所有網路檢查與下載皆在背景 daemon 執行緒進行，超時 4 秒，
   沒網路或 GitHub 連不上時安靜略過（除非使用者手動按「檢查更新」）。
2. 安全驗證：只允許從 ``mhhsei/nvdaCat`` 的 HTTPS GitHub 網域下載 ``.nvda-addon``，
   下載後必須通過 zip 格式與 ``manifest.ini`` 完整性檢查。
3. 絕不強制重啟：下載完成後透過回呼交給 NVDA 主執行緒跳出簡單確認框，
   使用者按「是」才呼叫官方 ``addonHandler.installAddonBundle`` 並重啟 NVDA。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import tempfile
import threading
from typing import Any, Callable, Dict, Optional, Tuple
import urllib.request
import zipfile

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	addonHandler = None  # type: ignore[assignment]

	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


GITHUB_REPO = "mhhsei/nvdaCat"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
ALLOWED_DOWNLOAD_PREFIXES: Tuple[str, ...] = (
	f"https://github.com/{GITHUB_REPO}/",
	"https://objects.githubusercontent.com/",
	"https://release-assets.githubusercontent.com/",
)
HTTP_TIMEOUT_SECONDS = 4.0


@dataclass
class UpdateInfo:
	"""描述一個已找到或已下載完成的 GitHub Release 新版本。"""

	version: str
	asset_name: str
	download_url: str
	release_notes: str = ""
	downloaded_path: str = ""


def parse_version(version_str: str) -> Tuple[int, ...]:
	"""將版本字串（例如 ``v1.8.3`` 或 ``1.10.0``）轉為整數元組方便比較大小。"""
	cleaned = (version_str or "").strip()
	if cleaned.lower().startswith("v"):
		cleaned = cleaned[1:]
	if not cleaned:
		return (0,)
	parts = []
	for token in cleaned.split("."):
		match = re.match(r"^(\d+)", token.strip())
		if not match:
			return (0,)
		parts.append(int(match.group(1)))
	return tuple(parts) if parts else (0,)


def is_newer_version(remote_ver: str, local_ver: str) -> bool:
	"""判斷遠端版本號是否嚴格大於目前安裝的版本號。"""
	remote_tuple = parse_version(remote_ver)
	local_tuple = parse_version(local_ver)
	max_len = max(len(remote_tuple), len(local_tuple))
	r_pad = remote_tuple + (0,) * (max_len - len(remote_tuple))
	l_pad = local_tuple + (0,) * (max_len - len(local_tuple))
	return r_pad > l_pad


def get_installed_addon_version(fallback: str = "1.8.3") -> str:
	"""讀取目前安裝的電子貓版本號；依序嘗試 NVDA addonHandler、本地 manifest.ini 與備援值。"""
	if addonHandler is not None:
		try:
			addon = addonHandler.getCodeAddon()
			ver = str(getattr(addon, "version", "") or "").strip()
			if ver:
				return ver
		except Exception:
			pass

	manifest_path = os.path.abspath(
		os.path.join(os.path.dirname(__file__), "..", "..", "manifest.ini")
	)
	if os.path.isfile(manifest_path):
		try:
			with open(manifest_path, "r", encoding="utf-8") as handle:
				text = handle.read()
			match = re.search(r'version\s*=\s*"([^"]+)"', text)
			if match:
				return match.group(1).strip()
		except Exception:
			pass
	return fallback


def _is_allowed_download_url(url: str) -> bool:
	"""只允許從受信任的 HTTPS GitHub Release 網址下載附加元件。"""
	cleaned = (url or "").strip()
	return any(cleaned.startswith(prefix) for prefix in ALLOWED_DOWNLOAD_PREFIXES)


def parse_release_payload(payload: Dict[str, Any], current_version: str) -> Optional[UpdateInfo]:
	"""解析 GitHub Releases latest JSON；僅在有較新版本且具安全 ``.nvda-addon`` 資產時回傳 UpdateInfo。"""
	if not isinstance(payload, dict):
		return None
	tag = str(payload.get("tag_name") or "").strip()
	if not tag or not is_newer_version(tag, current_version):
		return None

	assets = payload.get("assets")
	if not isinstance(assets, list):
		return None

	for asset in assets:
		if not isinstance(asset, dict):
			continue
		name = str(asset.get("name") or "").strip()
		url = str(asset.get("browser_download_url") or "").strip()
		if name.endswith(".nvda-addon") and _is_allowed_download_url(url):
			clean_ver = tag[1:] if tag.lower().startswith("v") else tag
			notes = str(payload.get("body") or "").strip()
			return UpdateInfo(
				version=clean_ver,
				asset_name=os.path.basename(name),
				download_url=url,
				release_notes=notes,
			)
	return None


def verify_addon_zip(file_path: str) -> bool:
	"""確認下載回來的檔案是合法 zip 壓縮包且內含 ``manifest.ini``。"""
	if not file_path or not os.path.isfile(file_path):
		return False
	if not zipfile.is_zipfile(file_path):
		return False
	try:
		with zipfile.ZipFile(file_path, "r") as zf:
			return "manifest.ini" in zf.namelist()
	except Exception:
		return False


def install_downloaded_addon(file_path: str) -> Tuple[bool, str]:
	"""驗證後使用 NVDA 官方 ``addonHandler`` API 安裝下載好的 ``.nvda-addon``。"""
	if not verify_addon_zip(file_path):
		return False, _("下載的更新檔不完整，已取消安裝。")
	if addonHandler is None:
		return False, _("目前不在 NVDA 環境中，無法自動安裝。")

	try:
		bundle = addonHandler.AddonBundle(file_path)
		# 若已安裝同名的 nvdaCat 舊版，依官方流程先標記待移除再安裝新版
		try:
			for addon in addonHandler.getAvailableAddons():
				if getattr(addon, "name", "") == "nvdaCat":
					addon.requestRemove()
		except Exception:
			pass
		installed = addonHandler.installAddonBundle(bundle)
		if installed is None:
			return False, _("解壓縮新版附加元件時發生錯誤。")
		return True, _("新版電子貓已安裝完成，即將重新啟動 NVDA。")
	except Exception as err:
		return False, _("安裝新版時發生錯誤：{err}").format(err=err)


class AddonUpdateService:
	"""負責在背景安全檢查並下載 GitHub Release 最新版本。"""

	def __init__(
		self,
		current_version: str = "",
		allow_network: bool = False,
		on_update_ready: Optional[Callable[[UpdateInfo], None]] = None,
		on_check_status: Optional[Callable[[str], None]] = None,
	):
		self.current_version = current_version or get_installed_addon_version()
		self.allow_network = allow_network
		self.on_update_ready = on_update_ready
		self.on_check_status = on_check_status
		self._lock = threading.Lock()
		self._checking = False
		self.pending_update: Optional[UpdateInfo] = None

	def check_async(self, manual: bool = False) -> bool:
		"""啟動背景 daemon 執行緒檢查更新；若未允許連網或已在檢查中則立刻回傳 False。"""
		if not self.allow_network:
			return False
		with self._lock:
			if self._checking:
				return False
			self._checking = True

		worker = threading.Thread(
			target=self._check_worker,
			args=(manual,),
			name="nvdaCat-UpdateCheck",
			daemon=True,
		)
		worker.start()
		return True

	def _emit_status(self, message: str) -> None:
		cb = self.on_check_status
		if cb is not None and message:
			try:
				cb(message)
			except Exception:
				pass

	def _check_worker(self, manual: bool) -> None:
		try:
			req = urllib.request.Request(
				LATEST_RELEASE_API,
				headers={
					"Accept": "application/vnd.github+json",
					"User-Agent": f"nvdaCat/{self.current_version}",
				},
			)
			with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
				payload = json.loads(resp.read().decode("utf-8"))

			info = parse_release_payload(payload, self.current_version)
			if info is None:
				if manual:
					self._emit_status(
						_("目前已經是最新版本（v{ver}），不需要更新。").format(ver=self.current_version)
					)
				return

			update_dir = os.path.join(tempfile.gettempdir(), "nvdaCat_updates")
			os.makedirs(update_dir, exist_ok=True)
			dest_path = os.path.join(update_dir, info.asset_name)
			tmp_path = dest_path + ".part"

			dl_req = urllib.request.Request(
				info.download_url,
				headers={"User-Agent": f"nvdaCat/{self.current_version}"},
			)
			with urllib.request.urlopen(dl_req, timeout=15.0) as dl_resp:
				with open(tmp_path, "wb") as handle:
					handle.write(dl_resp.read())
			os.replace(tmp_path, dest_path)

			if not verify_addon_zip(dest_path):
				try:
					os.remove(dest_path)
				except OSError:
					pass
				if manual:
					self._emit_status(_("下載到的更新檔驗證失敗，已略過。"))
				return

			info.downloaded_path = dest_path
			with self._lock:
				self.pending_update = info

			ready_cb = self.on_update_ready
			if ready_cb is not None:
				try:
					ready_cb(info)
				except Exception:
					pass
		except Exception:
			if manual:
				self._emit_status(_("目前無法連上 GitHub 檢查更新，請稍後再試。"))
		finally:
			with self._lock:
				self._checking = False
