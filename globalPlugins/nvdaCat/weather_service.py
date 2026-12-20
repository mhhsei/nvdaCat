"""當地真實即時天氣與多樣化窗外場景描繪引擎。

設計原則：
1. 絕對不阻塞 NVDA：所有連網查詢只在背景執行緒進行，超時短（3 秒）並快取 30 分鐘；
   `listen_room` 當下只讀快取，絕不卡住語音或介面。
2. 零外部套件與免金鑰：只用 Python 標準庫 `urllib.request` 呼叫免費免金鑰的
   Open-Meteo 與 ipwho.is；斷網或測試環境下自動退回本機時間與模擬天氣。
3. 真實且變化豐富：每種天氣場景皆內建至少 5 種寫實描繪，再結合當下時間場景（7 時段各 5 種）
   以及真實溫度、體感、風速與濕度細節，並避免連續抽到重複的句子。
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime
import json
import random
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple
import urllib.request

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# 預設台北座標（當尚未完成自動定位且使用者也未指定城市時的備用起點）
DEFAULT_LATITUDE = 25.0330
DEFAULT_LONGITUDE = 121.5654
DEFAULT_CITY_NAME = _("目前地區")

CACHE_TTL_SECONDS = 1800.0
HTTP_TIMEOUT_SECONDS = 3.0


@dataclass
class LiveWeatherSnapshot:
	"""當地當下的真實天氣快照。"""

	city: str
	condition: str
	temperature_c: float
	apparent_c: float
	humidity_pct: int
	wind_kmh: float
	weather_code: int
	fetched_ts: float
	is_live: bool = True

	def summary_metrics(self) -> str:
		"""把溫度、體感、濕度與風速整理成自然好懂的白話短句。"""
		temp = int(round(self.temperature_c))
		feel = int(round(self.apparent_c))
		if abs(feel - temp) >= 2:
			temp_part = _("外面氣溫 {temp} 度，體感約 {feel} 度").format(temp=temp, feel=feel)
		else:
			temp_part = _("外面氣溫約 {temp} 度").format(temp=temp)

		extras: List[str] = []
		if self.humidity_pct >= 82:
			extras.append(_("濕度 {h}% 有點悶潮").format(h=self.humidity_pct))
		elif self.humidity_pct <= 40:
			extras.append(_("濕度 {h}% 偏乾爽").format(h=self.humidity_pct))
		else:
			extras.append(_("濕度 {h}%").format(h=self.humidity_pct))

		if self.wind_kmh >= 28:
			extras.append(_("陣風蠻強（約時速 {w} 公里）").format(w=int(round(self.wind_kmh))))
		elif self.wind_kmh >= 12:
			extras.append(_("帶著一陣陣涼風"))
		elif self.wind_kmh <= 4:
			extras.append(_("幾乎無風很靜"))

		return f"{temp_part}，{'，'.join(extras)}。"


def map_wmo_code_to_condition(code: int) -> str:
	"""將 Open-Meteo 的 WMO 天氣代碼轉換為 9 種核心天氣場景。"""
	if code == 0:
		return "clear"
	if code in (1, 2):
		return "partly_cloudy"
	if code == 3:
		return "overcast"
	if code in (45, 48):
		return "fog"
	if code in (51, 53, 55, 56, 57):
		return "drizzle"
	if code in (61, 63, 80, 81, 66):
		return "rain"
	if code in (65, 67, 82):
		return "heavy_rain"
	if code in (95, 96, 99):
		return "thunderstorm"
	if code in (71, 73, 75, 77, 85, 86):
		return "snow"
	return "partly_cloudy"


def map_fallback_weather_to_condition(weather_mode: str) -> str:
	"""當離線無法取得即時天氣時，將專案既有天氣模式對應到場景代號。"""
	mode = (weather_mode or "").strip().lower()
	if mode == "sunny":
		return "clear"
	if mode == "rainy":
		return "rain"
	if mode == "windy":
		return "overcast"
	if mode == "snowy":
		return "snow"
	return "partly_cloudy"


def classify_time_period(hour: int) -> str:
	"""依 24 小時制時數分類 7 種真實時間光影場景。"""
	h = hour % 24
	if 5 <= h < 8:
		return "dawn"
	if 8 <= h < 11:
		return "morning"
	if 11 <= h < 14:
		return "noon"
	if 14 <= h < 17:
		return "afternoon"
	if 17 <= h < 19:
		return "dusk"
	if 19 <= h < 23:
		return "evening"
	return "late_night"


# 7 大時間場景，每種皆內建 5 句不同寫實描繪
TIME_PERIOD_DESCRIPTIONS: Dict[str, Tuple[str, ...]] = {
	"dawn": (
		_("天色剛泛起淡淡魚肚白，巷口還沒完全醒來"),
		_("清晨的空氣帶點涼意，遠處偶爾傳來早起小鳥的叫聲"),
		_("天邊透著柔和的淡藍色，新的一天正慢慢開始"),
		_("窗外還很安靜，早班車和鳥鳴偶爾輕輕交錯"),
		_("晨光才剛爬上屋簷，整個街區像剛揉完眼睛"),
	),
	"morning": (
		_("上午的節奏漸漸熱鬧起來，窗外透進明亮清澈的氣息"),
		_("早上的光線很乾淨，外面街道已經恢復日常的聲響"),
		_("這個時間點精神正好，窗外的空氣聽起來清爽又明亮"),
		_("上午的天空敞亮開闊，窗框邊的光影很溫柔"),
		_("早上的微風吹過窗口，偶爾傳來幾聲遠處的人聲與鳥叫"),
	),
	"noon": (
		_("正午的光線最直接，窗外的世界亮得有些晃眼"),
		_("中午時分，外頭安靜了一點，空氣裡像帶著午睡前的懶洋洋"),
		_("頭頂的日頭正高，窗台邊的溫度也跟著暖了起來"),
		_("到了吃午飯的時間，外面偶爾傳來零星腳步與車輛聲"),
		_("正午的街道節奏放慢，窗外顯得特別平穩又安詳"),
	),
	"afternoon": (
		_("午後的光線斜斜拉長，房間裡多了一股悠閒的氛圍"),
		_("下午這段時間最像貓咪打盹的時候，窗外節奏舒緩又柔和"),
		_("斜照的光慢慢往角落挪移，外面的風聽起來溫吞溫吞的"),
		_("午後的空氣有點懶散，偶爾一陣風掀動窗外的樹葉"),
		_("下午的陽光不再那麼刺眼，整個窗邊像覆了一層軟綿綿的布"),
	),
	"dusk": (
		_("黃昏把天空染成橘紅與淡紫交錯的顏色，下班的聲音慢慢變多"),
		_("傍晚的光線收得很快，窗外的影子拉得很長很長"),
		_("日落前的這一刻特別安靜溫柔，街燈一盞一盞亮了起來"),
		_("黃昏的微風帶著一點收工回家的氣氛，天色正從亮轉暗"),
		_("傍晚時分，天邊留著最後一抹暖色，外頭的人聲漸漸往家裡走"),
	),
	"evening": (
		_("夜色已經完全落下來，窗外只有遠處街燈和偶爾經過的車聲"),
		_("晚上的街道安穩又低調，偶爾傳來鄰居關門或輕輕聊天的聲音"),
		_("窗外一片深藍，遠遠的燈火在夜風裡閃著微光"),
		_("入夜後的空氣比白天涼了一截，窗邊安靜得很適合發呆"),
		_("晚上時間慢了下來，外面的世界像蓋上一層厚厚的藍色毯子"),
	),
	"late_night": (
		_("深夜萬籟俱寂，窗外只剩極遠的風聲和偶爾一閃而過的車影"),
		_("這個時間大家都睡了，整條街安靜得幾乎能聽見風滑過玻璃"),
		_("凌晨的空氣又靜又涼，窗外黑沉沉的像沒有盡頭的布幕"),
		_("夜深人靜，連窗外平常愛吵的小鳥也早已躲進樹叢睡著了"),
		_("深夜的世界像暫停一樣，只剩微風偶爾輕輕拍一下窗框"),
	),
}

# 9 大真實天氣場景，每種皆內建 5 句不同寫實描繪（共 45 句主場景）
WEATHER_CONDITION_DESCRIPTIONS: Dict[str, Tuple[str, ...]] = {
	"clear": (
		_("天空一片晴朗無雲，光線通透得像剛擦乾淨的玻璃"),
		_("外面是個超棒的晴天，空氣乾淨又明亮"),
		_("完全沒有烏雲遮擋，窗外整片開闊又清朗"),
		_("今天天氣好得像水洗過一樣，遠處的聲音都聽得格外清楚"),
		_("晴空萬里，連風吹起來都帶著乾爽舒服的味道"),
	),
	"partly_cloudy": (
		_("天空飄著幾朵厚薄不一的雲，光線一會兒亮一會兒柔和"),
		_("是多雲時晴的天氣，雲層慢慢滑過頭頂，不會太刺眼"),
		_("天上散落著鬆鬆的白雲，窗邊的光影跟著一明一暗地呼吸"),
		_("偶爾有雲擋住太陽，外面看起來平穩又舒服"),
		_("半晴半雲的天空，很適合貓咪窩在窗台發呆看風景"),
	),
	"overcast": (
		_("整片天空被厚厚的雲層蓋住，光線柔柔灰灰的"),
		_("今天是典型的陰天，窗外少了刺眼陽光，反而顯得特別安靜"),
		_("灰白色的雲鋪滿整片天空，空氣裡帶着一點點將雨未雨的沉靜"),
		_("陰沉沉的雲壓得比較低，外面的色彩變得溫和又內斂"),
		_("沒有直射光線，整扇窗像開著一盞柔光燈一樣均勻灰亮"),
	),
	"fog": (
		_("窗外起了一層淡淡的霧，遠處的輪廓都被柔柔地藏起來了"),
		_("霧氣瀰漫在街區裡，外面的聲音聽起來也像隔了一層棉花"),
		_("白茫茫的薄霧貼著建築物慢慢流動，整個世界變得好安靜"),
		_("空氣濕潤又朦朧，窗玻璃上好像凝了一層細細的水氣"),
		_("起霧的窗外像幅水墨畫，遠近都軟軟淡淡的看不真切"),
	),
	"drizzle": (
		_("外面正飄著細細的毛毛雨，水滴安靜地貼在玻璃上滑下來"),
		_("下著若有似無的微雨，風一吹偶爾會掃過窗緣沙沙響"),
		_("綿綿細雨讓整個街區都潤了起來，空氣聞起來有股濕濕的青草味"),
		_("毛毛雨落得很輕，不仔細聽幾乎會以為只是風吹樹葉"),
		_("窗外飄著像霧一樣的小雨，路面應該都濕漉漉亮亮的"),
	),
	"rain": (
		_("窗外正淅瀝瀝下著雨，雨滴有節奏地敲在雨遮與玻璃上"),
		_("穩定的雨聲從窗邊傳進來，像給房間鋪了一層白噪音"),
		_("外頭正在下雨，風偶爾把雨絲吹得斜斜地拍在窗框上"),
		_("滴答、淅瀝——這場雨下得不急不徐，很適合躲在室內陪貓"),
		_("雨水沿著玻璃一道一道流下去，窗外的世界變得濕潤又柔和"),
	),
	"heavy_rain": (
		_("外面正下著嘩啦啦的大雨，雨聲密集得蓋過了大部分街聲"),
		_("傾盆大雨狂敲著窗台與雨遮，整條街大概都淹在白茫茫雨幕裡"),
		_("雨勢非常猛烈，玻璃上像拉了一層厚厚的水簾"),
		_("嘩——外頭大雨傾瀉而下，聽著就覺得待在溫暖室內好幸福"),
		_("這場雨下得又急又重，遠處的排水溝大概正忙碌地流著水"),
	),
	"thunderstorm": (
		_("外面正轟隆隆雷雨交加，遠處偶爾滾過低沉的悶雷"),
		_("窗外風雨大作還夾著雷聲，連貓咪的耳朵都警覺地轉來轉去"),
		_("雷陣雨來襲！大雨嘩啦啦拍打著玻璃，偶爾「轟隆」震一下窗框"),
		_("天空正在鬧脾氣，狂風暴雨配上遠方悶雷，待在室內最安全"),
		_("一陣陣急雨夾著雷聲響過天際，外頭氣勢超級驚人"),
	),
	"snow": (
		_("窗外安靜地飄著細雪，整個世界像被吸走了多餘的噪音"),
		_("白白軟軟的雪花慢慢落下，窗框邊一定涼透了"),
		_("外面正在下雪，空氣又冷又純淨，安靜得像童話故事裡"),
		_("一片一片的雪花在風裡打轉，很適合窩在暖氣與貓咪旁邊"),
		_("雪落無聲，玻璃外面是一片潔白又靜謐的冬日景象"),
	),
}

# 當下小細節彩蛋（隨機附上一筆，讓重複感降到最低）
ATMOSPHERE_DETAILS: Tuple[str, ...] = (
	_("遠處偶爾傳來一兩聲清脆的腳步或車輪聲。"),
	_("窗台邊的空氣微微流動，像在提醒你深呼吸一下。"),
	_("偶爾能聽見窗外樹葉輕輕摩擦的沙沙聲。"),
	_("貓咪的耳朵剛剛悄悄朝窗外轉了半圈。"),
	_("隔著這扇窗，室內的溫暖和外頭的真實天氣剛剛好對比起來。"),
)


class LiveWeatherService:
	"""負責在背景安全抓取並快取當地真實天氣，並產生多樣化窗外描繪。"""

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
		self._snapshot: Optional[LiveWeatherSnapshot] = None
		self._coords: Optional[Tuple[float, float, str]] = None
		self._fetching = False
		self._on_location_resolved: Optional[Callable[[float, float, str], None]] = None
		self._last_time_line = ""
		self._last_weather_line = ""
		self._last_detail_line = ""

	def set_location_callback(self, callback: Optional[Callable[[float, float, str], None]]) -> None:
		"""設定 IP 定位完成後的回呼，方便把真實經緯度同步給地圖遊蕩系統。"""
		with self._lock:
			self._on_location_resolved = callback

	def get_cached_snapshot(self) -> Optional[LiveWeatherSnapshot]:
		with self._lock:
			return self._snapshot

	def trigger_background_refresh(self) -> None:
		"""若快取過期且允許連網，就在背景 daemon 執行緒更新天氣，絕不阻塞主執行緒。"""
		if not self.allow_network:
			return
		now = self.clock()
		with self._lock:
			if self._fetching:
				return
			if self._snapshot is not None and (now - self._snapshot.fetched_ts) < CACHE_TTL_SECONDS:
				return
			self._fetching = True

		worker = threading.Thread(
			target=self._fetch_worker,
			name="nvdaCat-WeatherFetch",
			daemon=True,
		)
		worker.start()

	def _fetch_worker(self) -> None:
		try:
			lat, lon, city = self._resolve_location()
			with self._lock:
				cb = self._on_location_resolved
			if cb is not None:
				try:
					cb(lat, lon, city)
				except Exception:
					pass
			snap = self._fetch_open_meteo(lat, lon, city)
			if snap is not None:
				with self._lock:
					self._snapshot = snap
		except Exception:
			pass
		finally:
			with self._lock:
				self._fetching = False

	def _resolve_location(self) -> Tuple[float, float, str]:
		with self._lock:
			if self._coords is not None:
				return self._coords
		try:
			req = urllib.request.Request(
				"https://ipwho.is/",
				headers={"User-Agent": "nvdaCat/1.7"},
			)
			with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
				data = json.loads(resp.read().decode("utf-8"))
			if data.get("success") is not False and data.get("latitude") is not None:
				lat = float(data["latitude"])
				lon = float(data["longitude"])
				city = str(data.get("city") or data.get("region") or DEFAULT_CITY_NAME)
				with self._lock:
					self._coords = (lat, lon, city)
				return lat, lon, city
		except Exception:
			pass
		return DEFAULT_LATITUDE, DEFAULT_LONGITUDE, DEFAULT_CITY_NAME

	def _fetch_open_meteo(self, lat: float, lon: float, city: str) -> Optional[LiveWeatherSnapshot]:
		url = (
			f"https://api.open-meteo.com/v1/forecast?"
			f"latitude={lat:.4f}&longitude={lon:.4f}"
			"&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
			"&timezone=auto"
		)
		req = urllib.request.Request(url, headers={"User-Agent": "nvdaCat/1.7"})
		with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
			payload = json.loads(resp.read().decode("utf-8"))
		current = payload.get("current")
		if not isinstance(current, dict):
			return None
		code = int(current.get("weather_code", 2) or 2)
		return LiveWeatherSnapshot(
			city=city,
			condition=map_wmo_code_to_condition(code),
			temperature_c=float(current.get("temperature_2m", 22.0) or 22.0),
			apparent_c=float(current.get("apparent_temperature", 22.0) or 22.0),
			humidity_pct=int(round(float(current.get("relative_humidity_2m", 65.0) or 65.0))),
			wind_kmh=float(current.get("wind_speed_10m", 8.0) or 8.0),
			weather_code=code,
			fetched_ts=self.clock(),
			is_live=True,
		)

	def _pick_non_repeating(self, options: Tuple[str, ...], last_value: str) -> str:
		if len(options) <= 1:
			return options[0]
		candidates = [opt for opt in options if opt != last_value]
		return self.rng.choice(candidates or list(options))

	def describe_window_now(
		self,
		hour: Optional[int] = None,
		fallback_weather_mode: str = "auto",
		now_ts: Optional[float] = None,
	) -> Tuple[str, str]:
		"""組合真實當地天氣、時間光影與細節，回傳 ``(condition_id, description_text)``。

		會自動觸發背景刷新（若有網路且快取過期），但本身絕不等待網路 I/O。
		"""
		self.trigger_background_refresh()
		ts = self.clock() if now_ts is None else now_ts
		dt = datetime.datetime.fromtimestamp(ts)
		actual_hour = dt.hour if hour is None else int(hour) % 24
		period_id = classify_time_period(actual_hour)

		with self._lock:
			snap = self._snapshot

		if snap is not None:
			condition = snap.condition
			city_prefix = _("{city}現在（{time}）：").format(city=snap.city, time=f"{actual_hour:02d}:{dt.minute:02d}")
			metrics_text = snap.summary_metrics()
		else:
			condition = map_fallback_weather_to_condition(fallback_weather_mode)
			city_prefix = _("窗外現在（{time}）：").format(time=f"{actual_hour:02d}:{dt.minute:02d}")
			metrics_text = ""

		time_line = self._pick_non_repeating(TIME_PERIOD_DESCRIPTIONS[period_id], self._last_time_line)
		weather_line = self._pick_non_repeating(WEATHER_CONDITION_DESCRIPTIONS[condition], self._last_weather_line)
		detail_line = self._pick_non_repeating(ATMOSPHERE_DETAILS, self._last_detail_line)
		self._last_time_line = time_line
		self._last_weather_line = weather_line
		self._last_detail_line = detail_line

		parts = [f"{city_prefix}{time_line}。", f"{weather_line}。"]
		if metrics_text:
			parts.append(metrics_text)
		parts.append(detail_line)
		return condition, " ".join(parts)


def describe_room_by_placed_decor(
	placed_decor: Dict[str, str],
	room_slots: Dict[str, Tuple[str, Tuple[float, float]]],
	decor_catalog: Dict[str, object],
	rng: Optional[random.Random] = None,
) -> str:
	"""依照房間實際擺出來的家具與格位位置動態產生房間描繪，不寫死固定清單。"""
	picker = rng or random.Random()
	items: List[str] = []
	for slot_id, decor_id in placed_decor.items():
		if not decor_id or decor_id == "none":
			continue
		slot_entry = room_slots.get(slot_id)
		decor = decor_catalog.get(decor_id)
		if decor is None:
			continue
		slot_label = slot_entry[0] if slot_entry else slot_id
		decor_name = getattr(decor, "name", str(decor_id))
		items.append(_("{slot}放著{name}").format(slot=slot_label, name=decor_name))

	if not items:
		return picker.choice((
			_("房間目前空蕩蕩的，還沒擺什麼家具，只有空曠的回音。"),
			_("這間房間現在簡簡單單，連角落都空著等以後慢慢添購擺設。"),
			_("四周目前沒有多餘的家具，聽起來乾淨又寬敞。"),
		))

	templates = (
		_("環顧房間的擺設：{items}。"),
		_("看了一下你佈置的空間：{items}，整個房間充滿你和貓咪的生活痕跡。"),
		_("現在房間裡{items}。"),
		_("聽起來房間很有層次：{items}。"),
		_("你熟悉的房間裡，{items}。"),
	)
	return picker.choice(templates).format(items="、".join(items))
