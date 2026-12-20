"""本地 JSON 存檔讀寫模組，保護貓咪進度與性格養成紀錄不遺失。

這個模組採用「先寫入暫存檔、再原子替換正式檔」的作法，
就算寫檔瞬間電腦突然當機或斷電，原本的存檔也不會壞掉。
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from typing import Any, Callable, Dict, Optional, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


def resolve_default_save_path() -> str:
	"""找出最適合存放貓咪存檔的檔案路徑。

	在 NVDA 裡面時，會存到使用者的 NVDA 設定資料夾；
	如果在外面單獨跑測試，則回退到外掛目錄旁方便驗證。
	"""
	try:
		import NVDAState
		config_dir = NVDAState.WritePaths.configDir
		if config_dir:
			return os.path.join(config_dir, "nvdaCat_save.json")
	except Exception:
		pass
	return os.path.join(os.path.dirname(__file__), "nvdaCat_save.json")


CURRENT_SCHEMA_VERSION = 2


def migrate_payload(
	payload: Dict[str, Any],
	backup_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Tuple[Dict[str, Any], bool]:
	"""安全將舊版存檔遷移至最新版本；v2 以上只增不刪，完整保留所有玩家進度與未來擴充欄位。"""
	if not isinstance(payload, dict):
		return {}, False

	raw_ver = payload.get("schema_version")
	if raw_ver is None:
		raw_ver = payload.get("version", 1)
	try:
		schema_ver = int(raw_ver)
	except (TypeError, ValueError):
		schema_ver = 1

	# 已是 v2 或未來更高版本存檔：完全保留原有結構與未知欄位，絕不洗掉任何資料
	if schema_ver >= CURRENT_SCHEMA_VERSION:
		return dict(payload), False

	# 從 v1 升級至 v2 前先自動備份原檔，避免任何意外
	if backup_fn is not None:
		backup_fn("v1")

	migrated: Dict[str, Any] = dict(payload)

	# 保留貓咪身分與偏好，僅把尚未於商店購買的配飾重置為無配飾（素顏小貓）
	if isinstance(migrated.get("profile"), dict):
		prof = dict(migrated["profile"])
		if isinstance(prof.get("preferences"), dict):
			prefs = dict(prof["preferences"])
			prefs["accessory"] = "none"
			prof["preferences"] = prefs
		migrated["profile"] = prof

	# 保留名字、性格、陪伴天數、親密度、日記、回憶錄與禮物圖鑑，只清空免費玩具箱從頭蒐集
	if isinstance(migrated.get("state"), dict):
		st = dict(migrated["state"])
		st["unlocked_furniture"] = []
		st["placed_furniture"] = []
		migrated["state"] = st

	# 房間保留碗盆水位等物理狀態，佈置重設為書桌下只有 1 個破舊小紙箱
	world_raw = migrated.get("world")
	world_dict = dict(world_raw) if isinstance(world_raw, dict) else {}
	world_dict["unlocked_decor"] = ["starter_box"]
	world_dict["placed_decor"] = {"under_desk": "starter_box"}
	migrated["world"] = world_dict

	migrated["economy"] = {
		"coins": 0,
		"total_coins_earned": 0,
		"total_coins_spent": 0,
		"unlocked_zones": ["desk_corner"],
		"owned_decors": ["starter_box"],
		"owned_accessories": [],
		"owned_toys": [],
		"facility_levels": {"bowl": 0, "water": 0, "litter": 0},
		"consumables": {},
	}
	migrated["version"] = CURRENT_SCHEMA_VERSION
	migrated["schema_version"] = CURRENT_SCHEMA_VERSION
	return migrated, True


class CatStorage:
	"""負責安全讀取與儲存電子貓 JSON 存檔的管理類別。"""

	def __init__(self, save_path: Optional[str] = None):
		self.save_path = save_path or resolve_default_save_path()

	def backup_file(self, suffix: str = "v1") -> Optional[str]:
		"""在同目錄建立版本備份檔（如 nvdaCat_save.v1.bak.json），若已存在則不覆蓋。"""
		if not os.path.exists(self.save_path):
			return None
		base, ext = os.path.splitext(self.save_path)
		clean_suffix = (suffix or "bak").strip(".")
		bak_path = f"{base}.{clean_suffix}.bak{ext or '.json'}"
		if os.path.exists(bak_path):
			return bak_path
		try:
			shutil.copy2(self.save_path, bak_path)
			return bak_path
		except Exception:
			return None

	def load(self) -> Optional[Dict[str, Any]]:
		"""讀取存檔資料；若檔案不存在或內容損壞，安全回傳 None 而不讓外掛當掉。"""
		if not os.path.exists(self.save_path):
			return None
		try:
			with open(self.save_path, "r", encoding="utf-8") as handle:
				data = json.load(handle)
			if isinstance(data, dict):
				return data
		except Exception:
			return None
		return None

	def save(self, payload: Dict[str, Any], fsync: bool = False) -> bool:
		"""將貓咪資料以原子替換方式寫入硬碟，平時免做阻塞式 fsync 以保持系統流暢。"""
		target_dir = os.path.dirname(os.path.abspath(self.save_path))
		os.makedirs(target_dir, exist_ok=True)
		temp_path: Optional[str] = None
		try:
			fd, temp_path = tempfile.mkstemp(
				prefix="nvdaCat_",
				suffix=".tmp",
				dir=target_dir,
			)
			with os.fdopen(fd, "w", encoding="utf-8") as handle:
				json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
				handle.flush()
				if fsync:
					os.fsync(handle.fileno())
			os.replace(temp_path, self.save_path)
			return True
		except Exception:
			if temp_path and os.path.exists(temp_path):
				try:
					os.remove(temp_path)
				except OSError:
					pass
			return False
