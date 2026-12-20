"""貓咪外出遊蕩與真實地圖店家戰利品系統。

設計原則：
1. 鐵律：貓出去遊蕩時不在家，家裡絕對不會出現任何貓的聲音（呼嚕、腳步、叫聲、搗蛋全部靜音）。
2. 真實地圖探索：在背景執行緒透過免費免金鑰的 OpenStreetMap Overpass API 查詢附近真實店家，
   快取 2 小時、超時 4 秒，絕不阻塞 NVDA；斷網或測試環境下安全退回寫實的周邊地點類型。
3. 戰利品豐富且允許空手而歸：依店家類型帶回不同種類的零食、食物、小物或紀念品，
   也有約 28% 機率什麼都沒拿回來，一臉得意地空手晃回家。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import random
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


OVERPASS_CACHE_TTL = 7200.0
HTTP_TIMEOUT_SECONDS = 4.0


@dataclass(frozen=True)
class NearbyPlace:
	"""真實地圖上找到的一間附近店家或地點（含所在路名）。"""

	name: str
	category: str
	is_real_map: bool = True
	street: str = ""


# 各類店家的多樣化戰利品池（零食、食物、日常小物、自然紀念品等）
PLACE_LOOT_POOLS: Dict[str, Tuple[str, ...]] = {
	"convenience": (
		_("一包迷你小魚乾試吃包"),
		_("一個還溫熱的關東煮紙杯套"),
		_("一張捲成小球的超商發票"),
		_("一截被壓扁的吸管紙套"),
		_("一小包不知道誰掉的蘇打餅乾"),
	),
	"bakery": (
		_("一個香噴噴的麵包紙袋"),
		_("一小片飄到門口的酥脆可頌屑"),
		_("一條綁吐司袋的金色扭結線"),
		_("一張印著麥穗圖案的包裝紙"),
	),
	"cafe": (
		_("一個帶著淡淡咖啡香的瓦楞杯套"),
		_("一根乾淨的木頭攪拌棒"),
		_("一張摺得整整齊齊的咖啡廳餐巾紙"),
		_("一顆不小心掉在地上的咖啡豆"),
	),
	"florist": (
		_("一片軟軟的粉紅玫瑰花瓣"),
		_("一條亮晶晶的花束包裝緞帶"),
		_("一小枝乾燥的滿天星"),
		_("一片綠油油的尤加利葉"),
	),
	"bookstore": (
		_("一張可愛的紙書籤"),
		_("一個用色紙摺的小三角形"),
		_("一個亮晶晶的迴紋針"),
		_("一條束書用的彩色細繩"),
	),
	"supermarket": (
		_("一截香香的芹菜葉"),
		_("一顆揉得圓圓的塑膠袋小球"),
		_("一張超市特價傳單"),
		_("一條綁青菜的橡皮筋（主人記得收好！）"),
	),
	"restaurant": (
		_("一個印著店名的免洗筷紙套"),
		_("一張聞起來香噴噴的點餐小收據"),
		_("一個乾淨的牙籤小紙包"),
	),
	"pet_shop": (
		_("一根掉在門口的羽毛逗貓棒替換頭"),
		_("一小包香噴噴的貓草試聞袋"),
		_("一顆會微微響的小鈴鐺"),
	),
	"park": (
		_("一片會沙沙響的乾枯楓葉"),
		_("一根漂亮的小鳥羽毛"),
		_("一顆圓滾滾的小鵝卵石"),
		_("一根形狀像鹿角的小樹枝"),
	),
}

# 空手而歸的可愛說法（約 28% 機率發生）
EMPTY_HANDED_LINES: Tuple[str, ...] = (
	_("但這次什麼都沒帶回來，只帶回一身微風的味道，一臉神秘地舔起爪子。"),
	_("兩隻前腳空空的晃回來，好像只是去附近巡視地盤吹了個風。"),
	_("這次空手而歸，不過聽起來牠心情好極了，像完成了什麼秘密任務。"),
	_("牠嘴裡沒叼東西就回來了，大概是把想帶的禮物中途弄丟啦。"),
)

# 離線或地圖查詢尚未完成時的寫實備援地點池
FALLBACK_PLACES: Tuple[NearbyPlace, ...] = (
	NearbyPlace(_("街角便利商店"), "convenience", is_real_map=False),
	NearbyPlace(_("巷口麵包店"), "bakery", is_real_map=False),
	NearbyPlace(_("轉角咖啡廳"), "cafe", is_real_map=False),
	NearbyPlace(_("附近的小花店"), "florist", is_real_map=False),
	NearbyPlace(_("社區書店"), "bookstore", is_real_map=False),
	NearbyPlace(_("鄰近公園"), "park", is_real_map=False),
	NearbyPlace(_("市場旁小吃店"), "restaurant", is_real_map=False),
)


def _classify_osm_tags(tags: Dict[str, str]) -> Optional[str]:
	shop = (tags.get("shop") or "").lower()
	amenity = (tags.get("amenity") or "").lower()
	leisure = (tags.get("leisure") or "").lower()
	if shop in ("convenience",):
		return "convenience"
	if shop in ("bakery", "pastry"):
		return "bakery"
	if amenity in ("cafe",) or shop in ("coffee",):
		return "cafe"
	if shop in ("florist",):
		return "florist"
	if shop in ("books", "stationery"):
		return "bookstore"
	if shop in ("supermarket", "greengrocer"):
		return "supermarket"
	if amenity in ("restaurant", "fast_food"):
		return "restaurant"
	if shop in ("pet",):
		return "pet_shop"
	if leisure in ("park", "garden"):
		return "park"
	return None


class RealMapWanderService:
	"""在背景透過 OpenStreetMap Overpass API 探索附近真實店家並快取結果。"""

	def __init__(
		self,
		clock: Optional[Callable[[], float]] = None,
		rng: Optional[random.Random] = None,
		allow_network: bool = True,
	):
		self.clock = clock or time.time
		self.rng = rng or random.Random()
		self.allow_network = allow_network
		self._lock = threading.Lock()
		self._places: List[NearbyPlace] = []
		self._streets: List[str] = []
		self._last_fetch_ts: float = 0.0
		self._fetching: bool = False

	def refresh_places_async(self, lat: float, lon: float) -> None:
		"""在背景執行緒查詢真實地圖半徑 800m 內的店家，絕不阻塞 NVDA。"""
		if not self.allow_network:
			return
		now = self.clock()
		with self._lock:
			if self._fetching:
				return
			if self._places and (now - self._last_fetch_ts) < OVERPASS_CACHE_TTL:
				return
			self._fetching = True

		worker = threading.Thread(
			target=self._fetch_worker,
			args=(lat, lon),
			name="nvdaCat-OsmFetch",
			daemon=True,
		)
		worker.start()

	def _fetch_worker(self, lat: float, lon: float) -> None:
		try:
			query = (
				f'[out:json][timeout:4];'
				f'(node["shop"]["name"](around:800,{lat:.5f},{lon:.5f});'
				f'node["amenity"~"cafe|restaurant|fast_food"]["name"](around:800,{lat:.5f},{lon:.5f});'
				f'node["leisure"="park"]["name"](around:800,{lat:.5f},{lon:.5f});'
				f'way["highway"]["name"](around:800,{lat:.5f},{lon:.5f}););'
				f'out 60;'
			)
			url = "https://overpass-api.de/api/interpreter?data=" + urllib.parse.quote(query)
			req = urllib.request.Request(url, headers={"User-Agent": "nvdaCat/1.7"})
			with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
				payload = json.loads(resp.read().decode("utf-8"))
			found_places: List[NearbyPlace] = []
			found_streets: List[str] = []
			seen_streets: set[str] = set()
			for elem in payload.get("elements") or []:
				tags = elem.get("tags") or {}
				name = str(tags.get("name") or "").strip()
				if not name:
					continue
				if elem.get("type") == "way" and tags.get("highway"):
					if name not in seen_streets:
						seen_streets.add(name)
						found_streets.append(name)
					continue
				cat = _classify_osm_tags(tags)
				if cat is None:
					continue
				street = str(tags.get("addr:street") or "").strip()
				if street and street not in seen_streets:
					seen_streets.add(street)
					found_streets.append(street)
				found_places.append(NearbyPlace(name=name, category=cat, is_real_map=True, street=street))
			if found_places or found_streets:
				with self._lock:
					if found_places:
						self._places = found_places
					if found_streets:
						self._streets = found_streets
					self._last_fetch_ts = self.clock()
		except Exception:
			pass
		finally:
			with self._lock:
				self._fetching = False

	def pick_street(self, rng: Optional[random.Random] = None) -> str:
		"""挑選一條附近的真實路名；若尚未抓到則回傳空字串。"""
		picker = rng or self.rng
		with self._lock:
			pool = list(self._streets)
		if pool:
			return picker.choice(pool)
		return ""

	def pick_destination(self, rng: Optional[random.Random] = None) -> NearbyPlace:
		"""挑選一個遊蕩目的地（優先使用真實地圖店家，否則回退備援清單）。"""
		picker = rng or self.rng
		with self._lock:
			pool = list(self._places)
		if pool:
			return picker.choice(pool)
		return picker.choice(FALLBACK_PLACES)

	def roll_loot(
		self,
		category: str,
		rng: Optional[random.Random] = None,
		empty_chance: float = 0.28,
	) -> Optional[str]:
		"""依店家類型擲出帶回來的東西；有一定機率回傳 ``None``（空手而歸）。"""
		picker = rng or self.rng
		if picker.random() < empty_chance:
			return None
		pool = PLACE_LOOT_POOLS.get(category) or PLACE_LOOT_POOLS["park"]
		return picker.choice(pool)
