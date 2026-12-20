"""整合式照顧服務：一鍵整理房間、身體打理、健康檢查、摸貓連段與居家自動化。

把原本分散在互動清單裡的「清貓砂」「補水」「換貓抓板」「扶杯子」「添飯碗」
合併成單一「整理房間」，把「梳毛」「剪指甲」「刷牙」「洗澡」合併成單一「幫牠打理身體」，
把頭頂／下巴／背上／肚子／拍屁股／碰碰鼻子合併成單一「摸貓貓」視窗；
另外提供每日照顧清單、健康檢查、自動化設施、貓咪踩奶討摸與鄰居貓串門子。
所有函式都只動記憶體裡的狀態與播放排隊音效，不做任何耗時 I/O，確保不會卡住 NVDA。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from .cat_profile import ROOM_SPOTS

if TYPE_CHECKING:
	from .interactions import CatController

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


# 整理房間「看到就該處理」的門檻（低於／高於這些值才會置頂提醒）
LITTER_URGENT = 65
WATER_URGENT = 20
FOOD_BOWL_URGENT = 25
SCRATCHER_URGENT = 85

# 整理房間實際動手時的較寬鬆門檻：順手一起處理快要不夠的項目
LITTER_TIDY = 80

# 身體打理的「該做了」門檻與「很需要」門檻（很需要時才會置頂）
GROOM_DUE = 60
NAIL_DUE = 40
TEETH_DUE = 40
BATH_DUE = 25
GROOM_SEVERE = 30
NAIL_SEVERE = 20
TEETH_SEVERE = 20
BATH_SEVERE = 12

# 體重門檻（公克）：超過算有點圓，低於算偏瘦
WEIGHT_CHUBBY_G = 5400.0
WEIGHT_LEAN_G = 3600.0

# 摸貓連段：依序抓下巴、摸背上、摸頭頂，才算完美順毛
PERFECT_STROKE_SEQUENCE: Tuple[str, ...] = ("pet_chin", "pet_back", "pet_head")
STROKE_CHAIN_WINDOW_SEC = 40.0

# 這些結果代表貓咪不開心，會打斷順毛連段
NEGATIVE_PET_OUTCOMES = frozenset({
	"bite_warning",
	"bite_escape",
	"belly_kick",
	"belly_trap",
	"belly_limit",
	"warning",
	"wary_guard",
	"hiding_progress",
	"blocked_by_focus",
})

PET_ZONE_ACTIONS: Dict[str, str] = {
	"pet_head": "head",
	"pet_chin": "chin",
	"pet_back": "back",
	"pet_belly": "belly",
}

PET_ACTION_ORDER: Tuple[str, ...] = (
	"pet_head",
	"pet_chin",
	"pet_back",
	"pet_belly",
	"pat_butt",
	"nose_boop",
)

# 踩奶討摸：回應期限、冷卻時間與每次巡檢觸發機率
KNEAD_WINDOW_SEC = 120.0
KNEAD_COOLDOWN_SEC = 1800.0
KNEAD_CHECK_INTERVAL_SEC = 60.0
KNEAD_TRIGGER_CHANCE = 0.25
KNEAD_MIN_AFFINITY = 45

DAILY_FLAG_LABELS: Dict[str, str] = {
	"feed": "餵正餐",
	"care": "整理房間",
	"body_care": "身體打理",
	"health_check": "健康檢查",
	"game_fetch": "你丟我撿",
	"perfect_day": "滿分照顧",
	"perfect_stroke": "完美順毛",
	"knead": "回應踩奶",
}


def _bump(value: float, delta: float) -> int:
	"""把數值加上變化量後夾在 0 到 100 之間並轉成整數。"""
	return int(round(max(0.0, min(100.0, value + delta))))


def _spot_pos(spot_id: str) -> Tuple[float, float]:
	"""取得房間某個角落的 3D 座標。"""
	return ROOM_SPOTS[spot_id][0]


# ---------------------------------------------------------------------------
# 整理房間（一鍵全包）
# ---------------------------------------------------------------------------

def get_room_chores(ctrl: "CatController") -> List[str]:
	"""列出目前「已經該處理」的房間雜事，給選單標籤與每日清單使用。"""
	state = ctrl.personality.state
	world = ctrl.world.state
	chores: List[str] = []
	if world.desk_cup_knocked:
		chores.append(_("扶起桌邊杯子"))
	if state.litter_cleanliness <= LITTER_URGENT or ctrl.life.litter.mat_accident:
		chores.append(_("清貓砂與腳踏墊") if ctrl.life.litter.mat_accident else _("清貓砂"))
	if ctrl.life.hairball.carpet_hairball:
		chores.append(_("清地毯毛球"))
	if world.water_bowl_level <= WATER_URGENT:
		chores.append(_("幫水碗補水"))
	if world.food_bowl_level <= FOOD_BOWL_URGENT:
		chores.append(_("添飯碗乾乾"))
	if world.scratcher_wear >= SCRATCHER_URGENT:
		chores.append(_("換新貓抓板"))
	return chores


def needs_tidy(ctrl: "CatController") -> bool:
	"""判斷整理房間是否需要置頂提醒。"""
	return bool(get_room_chores(ctrl))


def get_tidy_label(ctrl: "CatController") -> str:
	"""動態組出「整理房間」選單文字，有待辦就直接寫出來，沒有就告訴你會巡視哪些項目。"""
	chores = get_room_chores(ctrl)
	if chores:
		return _("整理房間（{items}）").format(items="、".join(chores))
	return _("整理房間（貓砂、水碗、飯碗、貓抓板一次巡視）")


def tidy_all(ctrl: "CatController") -> Dict[str, object]:
	"""一次完成所有房間清潔：貓砂、水碗、飯碗、貓抓板、倒地杯子，並依序播出各自的動作音效。"""
	with ctrl._lock:
		personality = ctrl.personality
		state = personality.state
		world = ctrl.world.state
		name = ctrl.profile.name

		if state.focus_mode:
			msg = _("專注模式中，讓{name}安靜休息，晚點再整理房間吧。").format(name=name)
			ctrl._speak(msg, force=True)
			return {"outcome": "blocked_by_focus", "cleaned": [], "narration": msg}

		now = ctrl.clock()
		personality.update_time_decay(now)
		personality.touch_companionship_day()
		state.last_interaction_ts = now

		# 先記下整理前的狀況，之後依序決定要播哪些動作音效
		had_cup = world.desk_cup_knocked
		had_low_water = world.water_bowl_level < 100
		had_low_food = world.food_bowl_level <= 60
		had_worn_scratcher = world.scratcher_wear >= 60
		had_dirty_litter = (
			state.litter_cleanliness <= LITTER_TIDY
			or ctrl.life.litter.uses_since_scoop > 0
			or ctrl.life.litter.mat_accident
		)
		had_hairball = ctrl.life.hairball.carpet_hairball

		world_res = ctrl.world.tidy_room(name)
		cleaned: List[str] = [str(item) for item in world_res.get("cleaned", [])]  # type: ignore[union-attr]

		audio_steps: List[Tuple[str, Tuple[float, float]]] = []
		if had_cup:
			audio_steps.append(("cup_telegraph", _spot_pos("desk_right")))
		if had_low_water:
			audio_steps.append(("fountain_water", _spot_pos("water_bowl")))
		if had_low_food:
			audio_steps.append(("bowl_clink", _spot_pos("food_bowl")))
		if had_worn_scratcher:
			audio_steps.append(("cardboard_rustle", _spot_pos("scratch_post")))

		litter_cleaned = False
		if had_dirty_litter:
			state.litter_cleanliness = 100
			state.litter_frac = 0.0
			scooped = ctrl.life.litter.scoop(now)
			state.mood = _bump(state.mood, 6)
			state.affinity = _bump(state.affinity, 3)
			personality.record_diary("care_count", 1)
			cleaned.append(_("清好貓砂盆並刷洗腳踏墊") if scooped["had_accident"] else _("清好貓砂盆"))
			audio_steps.append(("litter_scoop", _spot_pos("litter_box")))
			litter_cleaned = True
		if had_hairball:
			ctrl.life.hairball.clean()
			cleaned.append(_("清掉地毯上的毛球"))

		pitch = ctrl.profile.effective_voice_pitch
		for cue, pos in audio_steps[:5]:
			ctrl.audio.play(cue, position=pos, voice_pitch=pitch, urgent=True, acoustic_env="room_reverb")

		result_pos = audio_steps[0][1] if audio_steps else _spot_pos("water_bowl")
		if litter_cleaned:
			# 清完砂貓咪開心衝回書桌旁道謝，沿用原本照顧貓砂的回饋
			_old_pos, desk_pos = personality.move_to_spot("desk_left")
			ctrl.audio.play("paw_dash", position=desk_pos, voice_pitch=pitch, urgent=False)
			result_pos = desk_pos

		if cleaned:
			msg = _("你把房間整理了一輪：{items}。{name}在旁邊歪頭看著你忙進忙出。").format(
				items="、".join(cleaned),
				name=name,
			)
			outcome = "tidied"
		else:
			msg = _("你巡了一圈房間，水碗與飯碗都滿著、貓砂乾淨、杯子也立得好好的，一切都很整齊！")
			outcome = "all_tidy"

		result: Dict[str, object] = {
			"outcome": outcome,
			"cleaned": cleaned,
			"cue": audio_steps[0][0] if audio_steps else "bowl_clink",
			"pos": result_pos,
			"narration": msg,
		}
		if cleaned:
			coins = ctrl.economy.reward_daily_care("care", personality.date_provider(), 4)
			if coins > 0:
				result["coins_gained"] = coins
				result["narration"] = f"{result['narration']}" + _("（今日首次整理 +{coins} 金幣）").format(coins=coins)
		bonus_text = _grant_perfect_day(ctrl, result)
		if bonus_text:
			result["narration"] = f"{result['narration']}{bonus_text}"

		world.last_cat_action_summary = str(result["narration"])
		ctrl._speak(str(result["narration"]), force=True)
		ctrl.save_state()
		ctrl._log_event(
			"INTERACT",
			"tidy_room",
			f"整理房間：{outcome}",
			outcome=outcome,
			cleaned=len(cleaned),
		)
		return result


# ---------------------------------------------------------------------------
# 身體打理（梳毛、剪指甲、刷牙、洗澡）
# ---------------------------------------------------------------------------

def get_body_care_due(ctrl: "CatController") -> List[str]:
	"""列出目前「該做」的身體打理項目代號：brush、nails、teeth、bath。"""
	state = ctrl.personality.state
	due: List[str] = []
	if state.groom_level <= GROOM_DUE:
		due.append("brush")
	if state.nail_level <= NAIL_DUE:
		due.append("nails")
	if state.teeth_level <= TEETH_DUE:
		due.append("teeth")
	if state.bath_level <= BATH_DUE:
		due.append("bath")
	return due


def is_body_care_urgent(ctrl: "CatController") -> bool:
	"""任何一項身體打理拖得太久，才會置頂提醒。"""
	state = ctrl.personality.state
	return (
		state.groom_level <= GROOM_SEVERE
		or state.nail_level <= NAIL_SEVERE
		or state.teeth_level <= TEETH_SEVERE
		or state.bath_level <= BATH_SEVERE
	)


_BODY_CARE_NAMES: Dict[str, str] = {
	"brush": _("梳毛"),
	"nails": _("剪指甲"),
	"teeth": _("刷牙"),
	"bath": _("洗澡"),
}


def get_body_care_label(ctrl: "CatController") -> str:
	"""動態組出「幫牠打理身體」選單文字，列出目前該做的項目。"""
	due = get_body_care_due(ctrl)
	if due:
		return _("幫牠打理身體（{items}）").format(items="、".join(_BODY_CARE_NAMES[key] for key in due))
	return _("幫牠打理身體（目前乾乾淨淨，輕輕梳毛放鬆）")


def groom_body(ctrl: "CatController") -> Dict[str, object]:
	"""一次完成所有該做的身體打理；都乾淨時只輕輕梳毛陪牠放鬆。"""
	with ctrl._lock:
		personality = ctrl.personality
		state = personality.state
		name = ctrl.profile.name

		if state.focus_mode:
			msg = _("專注模式中，讓{name}安靜休息，晚點再幫牠打理吧。").format(name=name)
			ctrl._speak(msg, force=True)
			return {"outcome": "blocked_by_focus", "done": [], "narration": msg}
		if state.hiding:
			msg = _("{name}還在生氣躲著，先用零食或輕輕摸摸哄牠出來再打理吧。").format(name=name)
			ctrl._speak(msg, force=True)
			return {"outcome": "blocked_by_hiding", "done": [], "narration": msg}

		now = ctrl.clock()
		personality.update_time_decay(now)
		personality.touch_companionship_day()
		state.last_interaction_ts = now
		woke = personality.wake_up(now, reason="body_care")

		due = get_body_care_due(ctrl)
		if not due:
			due = ["brush"]
		# 洗完澡毛本來就乾淨，不需要再額外梳一次
		if "bath" in due and "brush" in due:
			due.remove("brush")

		_old_pos, lap_pos = personality.move_to_spot("lap")
		pitch = ctrl.profile.effective_voice_pitch
		parts: List[str] = []
		cues: List[str] = []
		for key in due:
			if key == "brush":
				state.groom_level = 100
				state.groom_frac = 0.0
				ctrl.life.hairball.brush(now)
				state.mood = _bump(state.mood, 8)
				state.affinity = _bump(state.affinity, 2)
				parts.append(_("把毛梳得蓬鬆柔順（也預防了毛球）"))
				cues.extend(["brush_fur", "purr_loud"])
			elif key == "nails":
				state.nail_level = 100.0
				if state.tsundere >= 60:
					state.mood = _bump(state.mood, -1)
					parts.append(_("剪好指甲（牠扭來扭去最後還是乖乖讓你剪完）"))
					cues.append("tail_thump")
				else:
					state.mood = _bump(state.mood, 2)
					parts.append(_("剪好了指甲"))
				cues.append("bowl_clink")
				state.affinity = _bump(state.affinity, 1)
			elif key == "teeth":
				state.teeth_level = 100.0
				state.mood = _bump(state.mood, 1)
				state.affinity = _bump(state.affinity, 1)
				parts.append(_("幫牠刷了牙"))
				cues.append("head_shake")
			elif key == "bath":
				state.bath_level = 100.0
				state.groom_level = 100
				state.groom_frac = 0.0
				ctrl.life.hairball.brush(now)
				state.mood = _bump(state.mood, -5)
				state.affinity = _bump(state.affinity, 1)
				parts.append(_("洗了一個香香澡（牠全程超不甘願地抗議）"))
				cues.extend(["fountain_water", "meow_complain", "brush_fur"])
				personality.record_milestone("first_bath")

		for cue in cues[:5]:
			ctrl.audio.play(cue, position=lap_pos, voice_pitch=pitch, urgent=True, acoustic_env="intimate")

		personality.record_diary("care_count", 1)
		msg = _("你幫{name}{items}。").format(name=name, items="、".join(parts))
		if woke:
			msg = _("牠被你輕輕抱起來，") + msg
		result: Dict[str, object] = {
			"outcome": "body_care_done",
			"done": list(due),
			"cue": cues[0] if cues else "brush_fur",
			"pos": lap_pos,
			"narration": msg,
		}
		coins = ctrl.economy.reward_daily_care("body_care", personality.date_provider(), 4)
		if coins > 0:
			result["coins_gained"] = coins
			result["narration"] = f"{result['narration']}" + _("（今日首次打理 +{coins} 金幣）").format(coins=coins)
		bonus_text = _grant_perfect_day(ctrl, result)
		if bonus_text:
			result["narration"] = f"{result['narration']}{bonus_text}"

		ctrl._speak(str(result["narration"]), force=True)
		ctrl.save_state()
		ctrl._log_event(
			"INTERACT",
			"body_care",
			f"身體打理：{'、'.join(due)}",
			outcome="body_care_done",
			done=",".join(due),
		)
		return result


# ---------------------------------------------------------------------------
# 健康檢查與每日照顧清單
# ---------------------------------------------------------------------------

def health_check(ctrl: "CatController") -> Dict[str, object]:
	"""摸摸肚子量體重並報告整體狀況；每天第一次檢查有小獎勵。"""
	with ctrl._lock:
		personality = ctrl.personality
		state = personality.state
		name = ctrl.profile.name

		if state.focus_mode:
			msg = _("專注模式中，讓{name}安靜休息，晚點再幫牠做健康檢查吧。").format(name=name)
			ctrl._speak(msg, force=True)
			return {"outcome": "blocked_by_focus", "narration": msg}

		now = ctrl.clock()
		personality.update_time_decay(now)
		personality.touch_companionship_day()
		state.last_interaction_ts = now
		personality.wake_up(now, reason="health_check")

		today = personality.date_provider()
		weight_kg = state.weight_g / 1000.0
		if state.weight_g >= WEIGHT_CHUBBY_G:
			verdict = _("有點圓滾滾，少給零食、多陪牠玩逗貓棒吧")
			weight_status = "chubby"
		elif state.weight_g <= WEIGHT_LEAN_G:
			verdict = _("偏瘦了一點，多餵幾次正餐補補元氣")
			weight_status = "lean"
		else:
			verdict = _("體態剛剛好")
			weight_status = "normal"

		notes: List[str] = []
		notes.extend(_BODY_CARE_NAMES[key] for key in get_body_care_due(ctrl))
		notes.extend(get_room_chores(ctrl))
		note_text = _("另外還有待辦：{items}。").format(items="、".join(notes)) if notes else _("身體與環境都乾乾淨淨。")

		_old_pos, lap_pos = personality.move_to_spot("lap")
		pitch = ctrl.profile.effective_voice_pitch
		ctrl.audio.play("purr_soft", position=lap_pos, voice_pitch=pitch, urgent=True, acoustic_env="intimate")
		ctrl.audio.play("meow_curious", position=lap_pos, voice_pitch=pitch, urgent=False, acoustic_env="intimate")

		first_today = state.last_health_check_date != today
		state.last_health_check_date = today
		msg = _("{name}乖乖躺好讓你摸肚子量體重：約 {kg:.1f} 公斤，{verdict}。{notes}").format(
			name=name,
			kg=weight_kg,
			verdict=verdict,
			notes=note_text,
		)
		result: Dict[str, object] = {
			"outcome": "health_checked",
			"weight_g": int(state.weight_g),
			"weight_status": weight_status,
			"cue": "purr_soft",
			"pos": lap_pos,
			"narration": msg,
		}
		if first_today:
			state.mood = _bump(state.mood, 3)
			state.affinity = _bump(state.affinity, 1)
			coins = ctrl.economy.reward_daily_care("health_check", today, 3)
			if coins > 0:
				result["coins_gained"] = coins
				result["narration"] = f"{result['narration']}" + _("（今日首次檢查 +{coins} 金幣）").format(coins=coins)
		ctrl._speak(str(result["narration"]), force=True)
		ctrl.save_state()
		ctrl._log_event("INTERACT", "health_check", f"健康檢查：{weight_status}", weight_g=int(state.weight_g))
		return result


def read_care_checklist(ctrl: "CatController") -> Dict[str, object]:
	"""念出今天還沒做的照顧待辦與已經完成的事項。"""
	with ctrl._lock:
		personality = ctrl.personality
		state = personality.state
		name = ctrl.profile.name
		ctrl.economy.ensure_daily_reset(personality.date_provider())

		pending: List[str] = []
		if state.satiety <= 30:
			pending.append(_("餵正餐（肚子餓了）"))
		pending.extend(get_room_chores(ctrl))
		pending.extend(_BODY_CARE_NAMES[key] for key in get_body_care_due(ctrl))

		done_labels = [
			DAILY_FLAG_LABELS[flag]
			for flag in ctrl.economy.state.daily_care_flags
			if flag in DAILY_FLAG_LABELS
		]
		parts: List[str] = []
		if pending:
			parts.append(_("{name}今天待辦：{items}。").format(name=name, items="、".join(pending)))
		else:
			parts.append(_("{name}今天沒有急著要做的照顧，全都顧好了！").format(name=name))
		if done_labels:
			parts.append(_("今日已完成：{items}。").format(items="、".join(done_labels)))
		else:
			parts.append(_("今天還沒有任何照顧紀錄。"))
		msg = "".join(parts)
		ctrl._speak(msg, force=True)
		return {"outcome": "care_checklist", "pending": pending, "done": done_labels, "narration": msg}


def _grant_perfect_day(ctrl: "CatController", result: Dict[str, object]) -> str:
	"""房間與身體都沒有待辦、也不餓時，每天第一次給一筆「滿分照顧」獎勵並回傳要附加的旁白。"""
	state = ctrl.personality.state
	if state.satiety <= 30 or get_room_chores(ctrl) or get_body_care_due(ctrl):
		return ""
	coins = ctrl.economy.reward_daily_care("perfect_day", ctrl.personality.date_provider(), 6)
	if coins <= 0:
		return ""
	result["perfect_day_coins"] = coins
	state.mood = _bump(state.mood, 4)
	return _("今天的照顧全部滿分，額外獎勵 +{coins} 金幣！").format(coins=coins)


# ---------------------------------------------------------------------------
# 摸貓貓（單一入口視窗與完美順毛連段）
# ---------------------------------------------------------------------------

def get_pet_menu_items(ctrl: "CatController") -> List[Tuple[str, str]]:
	"""產生「摸貓貓」視窗的選項清單：六種撫摸方式與動態提示。"""
	with ctrl._lock:
		now = ctrl.clock()
		personality = ctrl.personality
		free_belly = personality.is_catnip_active(now) or personality.is_free_belly_active(now)
		labels: Dict[str, str] = {
			"pet_head": _("摸頭頂"),
			"pet_chin": _("抓下巴（最愛）"),
			"pet_back": _("摸背上"),
			"pet_belly": _("嚕肚子（現在免費隨便摸！）") if free_belly else _("偷摸肚子（小心陷阱）"),
			"pat_butt": _("輕輕拍貓屁股"),
			"nose_boop": _("碰碰鼻子親額頭"),
		}
		return [(action_id, labels[action_id]) for action_id in PET_ACTION_ORDER]


def get_pet_hint(ctrl: "CatController") -> str:
	"""摸貓貓視窗上方的一句提示，說明完美順毛連段與累積次數。"""
	count = ctrl.personality.state.perfect_strokes
	return _("依序抓下巴、摸背上、摸頭頂可達成完美順毛（目前已完成 {count} 次）。").format(count=count)


def execute_pet_action(ctrl: "CatController", action_id: str) -> Dict[str, object]:
	"""執行單一種撫摸，並追蹤是否達成完美順毛連段。"""
	if action_id in PET_ZONE_ACTIONS:
		result = ctrl.pet_cat(zone=PET_ZONE_ACTIONS[action_id])
	elif action_id == "pat_butt":
		result = ctrl.pat_cat_butt()
	elif action_id == "nose_boop":
		result = ctrl.nose_boop()
	else:
		return {"outcome": "unknown_pet_action", "narration": ""}

	combo = _record_stroke(ctrl, action_id, result)
	if combo is not None:
		result = {**result, **combo}
	return result


def _record_stroke(
	ctrl: "CatController",
	action_id: str,
	result: Dict[str, object],
) -> Optional[Dict[str, object]]:
	"""記錄最近的撫摸順序；依序抓下巴、摸背上、摸頭頂就觸發完美順毛獎勵。"""
	with ctrl._lock:
		now = ctrl.clock()
		chain = ctrl._stroke_chain
		chain[:] = [(act, ts) for act, ts in chain if now - ts <= STROKE_CHAIN_WINDOW_SEC]
		outcome = str(result.get("outcome") or "")
		if outcome in NEGATIVE_PET_OUTCOMES or action_id not in PERFECT_STROKE_SEQUENCE:
			chain.clear()
			return None

		chain.append((action_id, now))
		recent = tuple(act for act, _ts in chain[-len(PERFECT_STROKE_SEQUENCE):])
		if recent != PERFECT_STROKE_SEQUENCE:
			return None

		chain.clear()
		personality = ctrl.personality
		state = personality.state
		state.affinity = _bump(state.affinity, 3)
		state.mood = _bump(state.mood, 6)
		state.perfect_strokes += 1
		personality.record_milestone("perfect_stroke")
		pitch = ctrl.profile.effective_voice_pitch
		ctrl.audio.play("purr_loud", position=(state.room_x, state.room_y), voice_pitch=pitch, urgent=True)
		ctrl.audio.play("trill_greet", position=(state.room_x, state.room_y), voice_pitch=pitch, urgent=False)
		msg = _("完美順毛連段！{name}舒服得瞇起眼睛，發出滿足的大呼嚕（累計 {count} 次）。").format(
			name=ctrl.profile.name,
			count=state.perfect_strokes,
		)
		coins = ctrl.economy.reward_daily_care("perfect_stroke", personality.date_provider(), 3)
		if coins > 0:
			msg += _("（今日首次 +{coins} 金幣）").format(coins=coins)
		ctrl._speak(msg, force=True)
		ctrl.save_state()
		ctrl._log_event("INTERACT", "perfect_stroke", msg, total=state.perfect_strokes)
		return {
			"perfect_stroke": True,
			"perfect_strokes_total": state.perfect_strokes,
			"combo_narration": msg,
		}


# ---------------------------------------------------------------------------
# 居家自動化設施（頂級設備會自己補水、添乾乾與清砂）
# ---------------------------------------------------------------------------

def run_auto_facilities(ctrl: "CatController", now: float) -> List[str]:
	"""最高階設備自動維護：自動餵食器補乾乾、恆溫飲水機補水、智慧貓砂屋自動清砂。"""
	economy = ctrl.economy
	state = ctrl.personality.state
	world = ctrl.world.state
	acted: List[str] = []
	pitch = ctrl.profile.effective_voice_pitch
	can_sound = (
		ctrl._is_cat_audible("normal")
		and not ctrl._is_meeting_muted()
		and not ctrl.context.media_quiet
	)

	if economy.get_facility_level("bowl") >= 2 and world.food_bowl_level <= 30:
		world.food_bowl_level = 100
		acted.append("auto_feeder")
		if can_sound:
			ctrl.audio.play("bowl_clink", position=_spot_pos("food_bowl"), voice_pitch=pitch, passive=True, gain_scale=0.6, source="auto_facility")
	if economy.get_facility_level("water") >= 2 and world.water_bowl_level <= 30:
		world.water_bowl_level = 100
		acted.append("auto_water")
		if can_sound:
			ctrl.audio.play("fountain_water", position=_spot_pos("water_bowl"), voice_pitch=pitch, passive=True, gain_scale=0.6, source="auto_facility")
	if economy.get_facility_level("litter") >= 2 and (state.litter_cleanliness <= 40 or ctrl.life.litter.uses_since_scoop >= 3):
		state.litter_cleanliness = 95
		state.litter_frac = 0.0
		ctrl.life.litter.uses_since_scoop = 0
		acted.append("auto_litter")
		if can_sound:
			ctrl.audio.play("litter_scoop", position=_spot_pos("litter_box"), voice_pitch=pitch, passive=True, gain_scale=0.6, source="auto_facility")

	for action in acted:
		ctrl._log_event("WORLD", "auto_facility", f"自動設施維護：{action}", action=action)
	if acted:
		ctrl.mark_dirty()
	return acted


# ---------------------------------------------------------------------------
# 貓咪主動踩奶討摸
# ---------------------------------------------------------------------------

def is_knead_active(ctrl: "CatController", now: float) -> bool:
	"""貓咪是不是正在等你回應踩奶。"""
	return now < ctrl.personality.state.knead_until_ts


def maybe_start_knead(ctrl: "CatController", now: float) -> Optional[Dict[str, object]]:
	"""親密度夠高時，貓咪偶爾跳上你的腿踩奶討摸，等你在期限內回應。"""
	state = ctrl.personality.state
	if now < ctrl._next_knead_check_ts:
		return None
	ctrl._next_knead_check_ts = now + KNEAD_CHECK_INTERVAL_SEC
	if (
		state.affinity < KNEAD_MIN_AFFINITY
		or now - state.last_knead_ts < KNEAD_COOLDOWN_SEC
		or now < state.knead_until_ts
		or ctrl.rng.random() >= KNEAD_TRIGGER_CHANCE
	):
		return None

	state.last_knead_ts = now
	state.knead_until_ts = now + KNEAD_WINDOW_SEC
	old_pos, lap_pos = ctrl.personality.move_to_spot("lap")
	pitch = ctrl.profile.effective_voice_pitch
	ctrl.audio.play_moving("paw_steps", old_pos, lap_pos, voice_pitch=pitch, source="cat_knead")
	ctrl.audio.play("knead_blanket", position=lap_pos, voice_pitch=pitch, passive=True, acoustic_env="intimate", source="cat_knead")
	ctrl.audio.play("purr_soft", position=lap_pos, voice_pitch=pitch, passive=True, acoustic_env="intimate", source="cat_knead")
	msg = _("{name}跳到你腿上用兩隻前腳輪流踩奶，還伸舌頭舔了舔你的手。快回應牠吧！").format(name=ctrl.profile.name)
	ctrl._speak_ambient(msg)
	ctrl.mark_dirty()
	return {"event": "cat_knead", "cue": "knead_blanket", "pos": lap_pos, "narration": msg}


def respond_knead(ctrl: "CatController") -> Dict[str, object]:
	"""回應貓咪的踩奶：摸摸牠、讓牠踩個夠，換來親密度與心情。"""
	with ctrl._lock:
		now = ctrl.clock()
		personality = ctrl.personality
		state = personality.state
		name = ctrl.profile.name
		if now >= state.knead_until_ts:
			msg = _("{name}剛才踩完奶已經自己窩好了，下次牠再來時記得回應牠喔。").format(name=name)
			ctrl._speak(msg, force=True)
			return {"outcome": "knead_expired", "narration": msg}

		state.knead_until_ts = 0.0
		state.last_interaction_ts = now
		state.jealous_active = False
		state.mood = _bump(state.mood, 8)
		state.affinity = _bump(state.affinity, 4)
		personality.record_diary("pet_count", 1)
		pitch = ctrl.profile.effective_voice_pitch
		_old_pos, lap_pos = personality.move_to_spot("lap")
		ctrl.audio.play("nuzzle_purr", position=lap_pos, voice_pitch=pitch, urgent=True, acoustic_env="intimate")
		ctrl.audio.play("purr_loud", position=lap_pos, voice_pitch=pitch, urgent=False, acoustic_env="intimate")
		msg = _("你輕輕摸著{name}的背讓牠踩個夠，牠瞇著眼睛呼嚕得整個人都在震動。").format(name=name)
		result: Dict[str, object] = {"outcome": "knead_answered", "cue": "nuzzle_purr", "pos": lap_pos, "narration": msg}
		coins = ctrl.economy.reward_daily_care("knead", personality.date_provider(), 2)
		if coins > 0:
			result["coins_gained"] = coins
			result["narration"] = f"{msg}" + _("（今日首次 +{coins} 金幣）").format(coins=coins)
		ctrl._speak(str(result["narration"]), force=True)
		ctrl.save_state()
		return result


# ---------------------------------------------------------------------------
# 鄰居貓隔著窗戶串門子（友善版）
# ---------------------------------------------------------------------------

def maybe_start_neighbor_visit(ctrl: "CatController", now: float) -> Optional[Dict[str, object]]:
	"""每隔一段時間，隔壁的貓會跑到窗外打招呼；自家貓跑去窗台隔著玻璃回應。"""
	if now < ctrl._next_neighbor_ts:
		return None
	ctrl._next_neighbor_ts = now + ctrl.rng.uniform(2400.0, 5400.0)

	state = ctrl.personality.state
	pitch = ctrl.profile.effective_voice_pitch
	neighbor_pitch = 1.18 if pitch <= 1.05 else 0.85
	state.neighbor_visits += 1
	first_visit = state.neighbor_visits == 1
	stories = (
		_("隔壁的橘白貓蹲在窗外圍牆上，{name}貼著玻璃跟牠互相「喀喀喀」打招呼。"),
		_("窗外傳來軟軟的喵聲，{name}跳上窗台尾巴輕輕搖，像是在聊今天的天氣。"),
		_("鄰居貓路過窗邊，{name}隔著玻璃和牠互相聞了聞，沒吵架還挺開心的。"),
	)
	story = ctrl.rng.choice(stories)

	ctrl.audio.play("meow_curious", position=(2.4, 1.6), voice_pitch=neighbor_pitch, passive=True, acoustic_env="room_reverb", source="neighbor_visit")
	old_pos, window_pos = ctrl.personality.move_to_spot("window_sill")
	ctrl.audio.play_moving("paw_dash", old_pos, window_pos, voice_pitch=pitch, acoustic_env="room_reverb", source="neighbor_visit")
	ctrl.audio.play("chirp_ekekek", position=window_pos, voice_pitch=pitch, passive=True, acoustic_env="room_reverb", source="neighbor_visit")
	ctrl.audio.play("meow_happy", position=(2.5, 1.7), voice_pitch=neighbor_pitch, passive=True, acoustic_env="room_reverb", source="neighbor_visit")
	state.mood = _bump(state.mood, 4)
	if first_visit:
		ctrl.personality.record_milestone("first_neighbor_friend")
	msg = story.format(name=ctrl.profile.name)
	ctrl._speak_ambient(msg)
	ctrl.mark_dirty()
	return {
		"event": "neighbor_visit",
		"cue": "chirp_ekekek",
		"pos": window_pos,
		"visits": state.neighbor_visits,
		"narration": msg,
	}
