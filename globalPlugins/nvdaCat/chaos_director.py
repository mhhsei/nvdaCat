"""混亂事件導演：負責安排全房間待機陪伴音、隨機小搗蛋、1.5 秒喊停救援與送禮物驚喜。

這個模組讓貓咪在你沒主動按鍵的時候，也能自己過著像真貓一樣的生活：
1. 待機時不會一直吵，而是偶爾在房間左邊或背後舔毛、嘆氣或走幾步。
2. 準備推倒杯子或跳上鍵盤時，先發出 1.5 秒前兆音，讓你有時間喊「不行！」阻止牠。
3. 踩鍵盤事件絕對安全：只會播小貓踩鍵盤的音效與短提示，絕對不會真的幫你亂打字。
4. 偶爾自己在房間探險打獵後，會叼來奇怪的小禮物送給你。
"""

from __future__ import annotations

from dataclasses import dataclass
import random
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .cat_profile import GIFT_CATALOG, GiftItem, ROOM_SPOTS, SPOT_ACOUSTICS, TRICK_CATALOG

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


@dataclass
class PendingMischief:
	"""紀錄正在倒數中的調皮搗蛋事件，等待玩家是否及時喊停。"""

	kind: str  # "cup_push"（推杯子）或 "keyboard_walk"（踩鍵盤）
	started_ts: float
	deadline_ts: float
	position: Tuple[float, float]


class ChaosDirector:
	"""安排隨機環境生活音、調皮搗蛋救援與隨機送禮物的背景導演。"""

	INTERVENTION_WINDOW_SEC = 1.5

	def __init__(
		self,
		rng: Optional[random.Random] = None,
		clock: Optional[Callable[[], float]] = None,
	):
		self.rng = rng or random.Random()
		self.clock = clock or time.time
		self.pending_mischief: Optional[PendingMischief] = None

	def start_mischief(self, kind: str, now_ts: Optional[float] = None) -> Dict[str, object]:
		"""發起一個有前兆的搗蛋事件，先給玩家 1.5 秒反應時間去按喊停鍵。"""
		now = self.clock() if now_ts is None else now_ts
		pos = (
			round(self.rng.uniform(-1.2, 1.2), 2),
			round(self.rng.uniform(0.3, 1.0), 2),
		)
		self.pending_mischief = PendingMischief(
			kind=kind,
			started_ts=now,
			deadline_ts=now + self.INTERVENTION_WINDOW_SEC,
			position=pos,
		)
		if kind == "cup_push":
			return {
				"outcome": "mischief_telegraph",
				"kind": kind,
				"cue": "cup_telegraph",
				"pos": pos,
				"narration": _("小心！牠正在用爪子試探桌邊的杯子！快喊不行！"),
			}
		return {
			"outcome": "mischief_telegraph",
			"kind": "keyboard_walk",
			"cue": "paw_steps",
			"pos": pos,
			"narration": _("牠正瞄準你的鍵盤準備走過去！快喊不行！"),
		}

	def shout_stop(
		self,
		cat_name: str,
		now_ts: Optional[float] = None,
		boldness: int = 55,
		clingy: int = 55,
	) -> Dict[str, object]:
		"""當玩家按下「不行！」快捷鍵（NVDA+Alt+X）時，檢查是否成功在時限內阻止。"""
		now = self.clock() if now_ts is None else now_ts
		pending = self.pending_mischief
		if pending is not None and now <= pending.deadline_ts:
			self.pending_mischief = None
			# 預設 35% 機率翻肚裝無辜賣萌；越黏人或膽大的貓更容易留下來撒嬌討原諒
			cute_prob = max(0.15, min(0.65, 0.35 + (clingy - 50) * 0.004 + (boldness - 50) * 0.003))
			if self.rng.random() < cute_prob:
				return {
					"outcome": "stopped_mischief",
					"kind": pending.kind,
					"cute_innocent": True,
					"cue": "belly_flop",
					"followup_cue": "trill_greet",
					"pos": pending.position,
					"narration": _("被你抓包啦！{name}原地啪一聲翻倒露肚皮滾兩圈裝無辜賣萌！").format(
						name=cat_name,
					),
				}
			escape_pos = (round(self.rng.choice([-2.3, 2.3]), 2), -1.4)
			return {
				"outcome": "stopped_mischief",
				"kind": pending.kind,
				"cue": "startled_run",
				"pos": escape_pos,
				"narration": _("及時喊停！{name}嚇了一跳，縮回爪子跑走了。").format(name=cat_name),
			}

		return {
			"outcome": "no_mischief",
			"cue": "meow_curious",
			"pos": (0.2, 0.8),
			"narration": _("{name}沒有在搗蛋，歪著頭嗯了一聲看你。").format(name=cat_name),
		}

	def poll_pending_mischief(self, cat_name: str, now_ts: Optional[float] = None) -> Optional[Dict[str, object]]:
		"""檢查倒數是否結束；如果沒被阻止，就演出搗蛋結果（踩鍵盤絕不送出真按鍵）。"""
		pending = self.pending_mischief
		if pending is None:
			return None
		now = self.clock() if now_ts is None else now_ts
		if now < pending.deadline_ts:
			return None

		self.pending_mischief = None
		if pending.kind == "cup_push":
			escape_pos = (2.1, -1.6)
			return {
				"outcome": "mischief_completed",
				"kind": "cup_push",
				"cue": "cup_crash",
				"followup_cue": "startled_run",
				"pos": pending.position,
				"followup_pos": escape_pos,
				"narration": _("匡噹！{name}把杯子推倒後心虛逃走了。").format(name=cat_name),
			}

		# 踩過鍵盤安全模式：只播踩鍵盤音效與短旁白，絕對不送出任何真實字元到系統裡
		return {
			"outcome": "mischief_completed",
			"kind": "keyboard_walk",
			"cue": "keyboard_patter",
			"followup_cue": "purr_soft",
			"pos": (0.0, 0.5),
			"injects_keystrokes": False,
			"narration": _("噠噠噠！{name}大搖大擺踩過鍵盤，還得意地呼嚕。").format(name=cat_name),
		}

	def pick_ambient_event(self, phase: str, mood: int, energy: int) -> Dict[str, object]:
		"""依作息與心情，在整個房間的隨機座標挑一個安靜陪伴或小動作音效。"""
		activity = self.pick_living_room_activity("desk_right", phase, mood, energy)
		return {
			"cue": activity["cue"],
			"pos": activity["end_pos"],
			"narration": activity.get("narration"),
		}

	def pick_living_room_activity(
		self,
		current_spot: str,
		phase: str,
		mood: int,
		energy: int,
		placed_furniture: Sequence[str] = ("bell_ball",),
		weather: str = "sunny",
		midnight_zoomies_enabled: bool = True,
		mastered_tricks: Sequence[str] = (),
		emotional_state: str = "normal",
		sunbathing: bool = False,
		favorite_spot: Optional[str] = None,
		playful: int = 55,
		clingy: int = 55,
		boldness: int = 55,
		gluttony: int = 55,
		unlocked_zones: Optional[Sequence[str]] = None,
	) -> Dict[str, object]:
		"""讓貓咪像真的住進房間一樣，依個性偏好、天氣、情緒、家具與已擴建區域四處活動。"""
		start_pos = ROOM_SPOTS.get(current_spot, ROOM_SPOTS["desk_right"])[0]
		furniture_set = set(placed_furniture or ())
		has_window = unlocked_zones is None or "sunny_window" in unlocked_zones
		has_living = unlocked_zones is not None and "cozy_living" in unlocked_zones
		has_balcony = unlocked_zones is not None and "sun_balcony" in unlocked_zones

		if phase == "afternoon_nap" or energy < 45 or emotional_state == "food_coma":
			nap_spots = ["cardboard_box", "lap", "desk_left"]
			if boldness <= 42:
				nap_spots.extend(["cardboard_box", "cardboard_box"])
			if favorite_spot in ("lap", "cardboard_box", "desk_right", "pc_vent") or (
				favorite_spot == "window_sill" and has_window
			):
				nap_spots.extend([favorite_spot, favorite_spot])
			target_spot = self.rng.choice(nap_spots)
			end_pos = ROOM_SPOTS[target_spot][0]
			nap_cues = ["sleepy_sigh", "ambient_groom", "paw_lick", "stretch_yawn", "cat_hiccup"]
			if furniture_set & {"warm_blanket", "plush_blanket_nest", "heated_cushion"}:
				nap_cues.extend(["knead_blanket", "knead_blanket"])
			if weather == "rainy":
				nap_cues.append("soft_rain")
			cue = self.rng.choice(nap_cues)
			return {
				"target_spot": target_spot,
				"move_cue": "paw_steps" if target_spot != current_spot else None,
				"cue": cue,
				"start_pos": start_pos,
				"end_pos": end_pos,
				"acoustic_env": SPOT_ACOUSTICS.get(target_spot, "intimate"),
				"narration": None,
			}

		if phase == "midnight_zoomies" and energy >= 72 and midnight_zoomies_enabled:
			zoom_pool = ["scratch_post", "cardboard_box", "desk_left"]
			if has_window:
				zoom_pool.append("window_sill")
			if has_living:
				zoom_pool.append("living_center")
			target_spot = self.rng.choice(zoom_pool)
			end_pos = ROOM_SPOTS[target_spot][0]
			has_ball = bool(furniture_set & {"bell_ball", "bell_ball_track"})
			end_cue = "ball_roll" if has_ball and self.rng.random() < 0.45 else "collar_bell"
			return {
				"target_spot": target_spot,
				"move_cue": "zoomies_run",
				"cue": end_cue,
				"start_pos": start_pos,
				"end_pos": end_pos,
				"acoustic_env": SPOT_ACOUSTICS.get(target_spot, "intimate"),
				"narration": None,
			}

		# 興奮或學會才藝時，偶爾自己主動跑到你前面表演討誇獎
		if mastered_tricks and emotional_state == "excited" and self.rng.random() < 0.35:
			trick_id = self.rng.choice(list(mastered_tricks))
			spec = TRICK_CATALOG.get(trick_id)
			if spec is not None:
				end_pos = ROOM_SPOTS["lap"][0]
				return {
					"target_spot": "lap",
					"move_cue": "paw_steps" if current_spot != "lap" else None,
					"cue": spec.perform_cue,
					"start_pos": start_pos,
					"end_pos": end_pos,
					"acoustic_env": "intimate",
					"narration": _("貓咪自己主動表演了「{trick}」討誇獎！").format(trick=spec.name),
				}

		# 日常活體房間活動清單：(目的地, 移動音效, 到達動作音效)
		activities: List[Tuple[str, Optional[str], str]] = [
			("water_bowl", "paw_steps", "drink_lap"),
			("scratch_post", "paw_steps", "scratch_post"),
			("lap", "jump_desk", "nuzzle_purr"),
			("desk_left", "high_jump_down", "collar_bell"),
			("desk_right", None, "paw_lick"),
			("desk_right", None, "head_shake"),
			("desk_left", None, "cat_sneeze"),
			("desk_right", None, "cat_hiccup"),
			("cardboard_box", "paw_steps", "door_scratch"),
		]
		if has_window:
			activities.extend([
				("window_sill", "paw_steps", "chirp_ekekek"),
				("window_sill", "paw_steps", "meow_curious"),
			])
		if has_living:
			activities.extend([
				("living_center", "paw_dash", "collar_bell"),
				("living_center", "paw_steps", "belly_flop"),
			])
		if has_balcony:
			activities.extend([
				("balcony", "paw_steps", "chirp_ekekek"),
				("balcony", "paw_steps", "stretch_yawn"),
			])

		# 擺進房間的裝飾與玩具（支援統一裝飾 ID 與舊版相容 ID），自動增加專屬活體活動
		if furniture_set & {"bell_ball", "bell_ball_track", "yarn_basket"}:
			activities.append(("desk_left", "ball_roll", "collar_bell"))
		if furniture_set & {"cardboard_maze", "cardboard_castle", "crinkle_tunnel"}:
			activities.append(("cardboard_box", "paw_steps", "bag_roll"))
			activities.append(("cardboard_box", "paw_steps", "cardboard_rustle"))
		if furniture_set & {"water_fountain", "ceramic_water_fountain"}:
			activities.append(("water_bowl", "paw_steps", "fountain_water"))
		if furniture_set & {"warm_blanket", "plush_blanket_nest", "heated_cushion"}:
			activities.append(("lap", "jump_desk", "knead_blanket"))

		# 下雨天、冷冬或軟綿綿黏人狀態更愛窩在腿上呼嚕
		if weather == "rainy":
			activities.append(("lap", "jump_desk", "nuzzle_purr"))
			if has_window:
				activities.append(("window_sill", None, "soft_rain"))
			elif has_balcony:
				activities.append(("balcony", None, "soft_rain"))
		elif weather == "cozy_winter" or emotional_state == "cozy":
			activities.extend([
				("lap", "jump_desk", "knead_blanket"),
				("lap", "jump_desk", "nuzzle_purr"),
			])

		# 晴天白天愛追著陽光曬太陽烤麵包
		if sunbathing:
			if has_window:
				activities.append(("window_sill", "paw_steps", "stretch_yawn"))
			if has_balcony:
				activities.append(("balcony", "paw_steps", "stretch_yawn"))
			activities.append(("desk_right", "paw_steps", "purr_soft"))

		# 依個體先天基因與最愛角落偏置活動池，讓每隻貓日常出沒的位置與聲音截然不同
		spot_activity_map: Dict[str, Tuple[str, Optional[str], str]] = {
			"lap": ("lap", "jump_desk", "nuzzle_purr"),
			"cardboard_box": ("cardboard_box", "paw_steps", "cardboard_rustle"),
			"desk_right": ("desk_right", "paw_steps", "purr_soft"),
			"scratch_post": ("scratch_post", "paw_steps", "scratch_post"),
			"pc_vent": ("pc_vent", "paw_steps", "purr_soft"),
			"food_bowl": ("food_bowl", "paw_steps", "bowl_clink"),
		}
		if has_window:
			spot_activity_map["window_sill"] = ("window_sill", "paw_steps", "chirp_ekekek")
		if favorite_spot and favorite_spot in spot_activity_map:
			fav_act = spot_activity_map[favorite_spot]
			activities.extend([fav_act, fav_act])
		if gluttony >= 68:
			activities.append(("food_bowl", "paw_steps", "bowl_clink"))
		if clingy >= 65:
			activities.append(("lap", "jump_desk", "nuzzle_purr"))
		if playful >= 68:
			activities.extend([
				("desk_left", "ball_roll", "collar_bell"),
				("scratch_post", "paw_steps", "scratch_post"),
			])
		if boldness <= 42:
			activities.append(("cardboard_box", "paw_steps", "purr_soft"))

		target_spot, move_cue, action_cue = self.rng.choice(activities)
		end_pos = ROOM_SPOTS[target_spot][0]
		return {
			"target_spot": target_spot,
			"move_cue": move_cue if target_spot != current_spot else None,
			"cue": action_cue,
			"start_pos": start_pos,
			"end_pos": end_pos,
			"acoustic_env": SPOT_ACOUSTICS.get(target_spot, "intimate"),
			"narration": None,
		}

	def create_air_hunter_event(self, cat_name: str, current_spot: str) -> Dict[str, object]:
		"""空氣獵人劇場：貓咪突然對著半空中不存在的飛蛾追逐撲擊，還得意邀功！"""
		start_pos = ROOM_SPOTS.get(current_spot, ROOM_SPOTS["desk_right"])[0]
		chase_pos = (round(self.rng.choice([-1.8, 1.8]), 2), 1.2)
		return {
			"outcome": "air_hunter",
			"target_spot": "desk_left",
			"cue": "chirp_ekekek",
			"move_cue": "paw_dash",
			"followup_cue": "jump_desk",
			"start_pos": start_pos,
			"pos": chase_pos,
			"followup_pos": ROOM_SPOTS["desk_left"][0],
			"narration": _("{name}突然對著半空中追一隻隱形小飛蛾，啪一聲撲到桌邊邀功！").format(
				name=cat_name,
			),
		}

	def create_window_rival_event(self, cat_name: str, current_spot: str) -> Dict[str, object]:
		"""窗台對罵劇場：遠處鄰居野貓叫了一聲，你家貓衝去窗台低吼捍衛地盤！"""
		start_pos = ROOM_SPOTS.get(current_spot, ROOM_SPOTS["desk_right"])[0]
		window_pos = ROOM_SPOTS["window_sill"][0]
		return {
			"outcome": "window_rival_drama",
			"target_spot": "window_sill",
			"rival_cue": "meow_complain",
			"rival_pos": (0.8, 3.0),
			"move_cue": "paw_dash",
			"cue": "tug_growl",
			"followup_cue": "hiss_nip",
			"start_pos": start_pos,
			"pos": window_pos,
			"narration": _("窗外好像有野貓路過！{name}衝上窗台大聲捍衛地盤，把對方嚇跑了！").format(
				name=cat_name,
			),
		}

	def create_dream_talk_event(self, cat_name: str, current_spot: str) -> Dict[str, object]:
		"""熟睡說夢話：睡夢中發出輕輕的咪嗚聲，像在夢裡抓魚或喝奶。"""
		pos = ROOM_SPOTS.get(current_spot, ROOM_SPOTS["desk_right"])[0]
		dreams = (
			_("{name}睡著時偷說夢話「咪嗚」，腳腳還抽動了一下，像在夢裡抓魚。"),
			_("{name}在夢裡發出軟綿綿的小呼嚕，好像夢到很多罐罐。"),
		)
		return {
			"outcome": "dream_talk",
			"cue": "meow_lazy",
			"pos": pos,
			"acoustic_env": SPOT_ACOUSTICS.get(current_spot, "intimate"),
			"narration": self.rng.choice(dreams).format(name=cat_name),
		}

	def pick_offline_story(self, cat_name: str) -> str:
		"""隨機挑一句你不在電腦前時，貓咪自己在房間裡做的小事情。"""
		stories = (
			_("剛剛自己跑去紙箱裡打盹了一下。"),
			_("剛才在窗台偷看飛過去的小鳥。"),
			_("剛剛把貓抓板抓得沙沙響，心情很好。"),
			_("剛才自己去水碗喝了好幾口水。"),
			_("剛剛在房間裡巡邏了一圈確定很安全。"),
		)
		return self.rng.choice(stories)

	def pick_random_gift(self) -> GiftItem:
		"""從禮物清單隨機抽一樣貓咪打獵找到的小戰利品。"""
		gift_id = self.rng.choice(list(GIFT_CATALOG.keys()))
		return GIFT_CATALOG[gift_id]

	def pick_contextual_gift(
		self,
		app_activity: Optional[Dict[str, int]] = None,
		delete_count: int = 0,
	) -> GiftItem:
		"""依照今天你在電腦上的真實活動軌跡加權挑禮物（寫程式抓蟲、刪檔翻發票、整理資料夾翻襪子）。"""
		activity = app_activity or {}
		weights: Dict[str, int] = {gid: 1 for gid in GIFT_CATALOG}

		coding_hits = int(activity.get("editor", 0)) + int(activity.get("terminal", 0))
		if coding_hits >= 2 and "caught_bug" in weights:
			weights["caught_bug"] += 6
		if int(delete_count) >= 2 and "crinkled_receipt" in weights:
			weights["crinkled_receipt"] += 6
		if int(activity.get("files", 0)) >= 2 and "lost_sock" in weights:
			weights["lost_sock"] += 5
		if int(activity.get("browser", 0)) >= 2:
			if "feather_piece" in weights:
				weights["feather_piece"] += 4
			if "golden_leaf" in weights:
				weights["golden_leaf"] += 4
		if int(activity.get("chat", 0)) >= 2 and "bottle_cap" in weights:
			weights["bottle_cap"] += 4

		gift_ids = list(weights.keys())
		gift_weights = [weights[gid] for gid in gift_ids]
		chosen_id = self.rng.choices(gift_ids, weights=gift_weights, k=1)[0]
		return GIFT_CATALOG[chosen_id]
