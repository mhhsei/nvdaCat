"""120 種真實貓咪日常事件庫：讓電子貓每天都像活生生住在你房間裡的小毛球。

這個模組把真貓在房間裡的無數真實小切片整理成 8 大類、共 120 個完全不重複的生活事件：
1. clumsy_cute（15 個）：反差蠢萌小出糗（跳桌滑腳立刻假裝舔毛、追尾巴撞紙箱等）。
2. affection_clingy（15 個）：黏人軟萌撒嬌（布嚕嚕打招呼、踩奶踩到融化、翻肚討摸等）。
3. window_outside（15 個）：窗台看外面世界（看麻雀喀喀叫、拍玻璃雨滴、迎風豎耳朵等）。
4. pc_desk_life（15 個）：電腦世界日常（散熱口吹暖風、鑽資料夾紙箱、巡邏資源回收筒等）。
5. food_water_daily（15 個）：吃喝起居（咬乾乾、前爪沾水喝、飯後洗臉、小打嗝等）。
6. play_explore（15 個）：探索冒險（鈴鐺球滾遠、鑽塑膠袋、撲隱形飛蛾、抓板練爪等）。
7. nap_dream（15 個）：打盹與睡姿（烤吐司、說夢話抽腳腳、毛毯綿長呼嚕等）。
8. weather_time_mood（15 個）：時段與天氣氛圍切片（清晨踩踏、正午烤毛、雨夜窩成毛球等）。

每次由 LivingEventSelector 依當下作息、天氣、精力與散熱口溫度篩選並避開最近 25 次抽過的事件，
讓每天長駐使用也不容易聽到重複橋段。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import random
from typing import Deque, Dict, List, Optional, Tuple

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


@dataclass(frozen=True)
class LivingEventSpec:
	"""定義單一真實貓咪生活切片事件、移動目標座標、音效組合與觸發條件。"""

	event_id: str
	category: str
	target_spot: str
	cue: str
	narration: str
	move_cue: Optional[str] = "paw_steps"
	followup_cue: Optional[str] = None
	phases: Tuple[str, ...] = ()
	weathers: Tuple[str, ...] = ()
	min_energy: int = 0
	max_energy: int = 100
	requires_pc_warm: bool = False
	mood_delta: int = 0
	affinity_delta: int = 0


# 8 大分類、每類 15 個、總計 120 個獨立生活事件（每個 event_id 與 narration 皆唯一）
LIVING_EVENT_CATALOG: Tuple[LivingEventSpec, ...] = (
	# ==================== 1. clumsy_cute 反差蠢萌小出糗（15 個） ====================
	LivingEventSpec("clumsy_01", "clumsy_cute", "desk_right", "clumsy_slip", _("{name}跳上書桌時腳腳滑了一下，立刻假裝沒事坐下舔毛掩飾尷尬！"), "jump_desk", "paw_lick", min_energy=35, mood_delta=2),
	LivingEventSpec("clumsy_02", "clumsy_cute", "cardboard_box", "cardboard_rustle", _("{name}追自己的尾巴轉圈轉到頭暈，啪嘰一聲撞進紙箱裡。"), "paw_dash", "head_shake", min_energy=45, mood_delta=3),
	LivingEventSpec("clumsy_03", "clumsy_cute", "lap", "stretch_yawn", _("{name}打哈欠打到一半突然「阿啾！」小打了一個噴嚏。"), None, "cat_sneeze", mood_delta=2),
	LivingEventSpec("clumsy_04", "clumsy_cute", "water_bowl", "drink_lap", _("{name}喝水時把整個鼻尖沾濕了，嚇得趕緊猛甩兩下頭。"), "paw_steps", "head_shake", mood_delta=1),
	LivingEventSpec("clumsy_05", "clumsy_cute", "desk_left", "startled_run", _("{name}自己踩到自己的尾巴嚇一大跳，原地彈跳半圈後一臉茫然。"), None, "meow_curious", min_energy=30, mood_delta=2),
	LivingEventSpec("clumsy_06", "clumsy_cute", "desk_right", "cat_sneeze", _("{name}湊太近聞桌角灰塵，結果被癢到連打了兩個迷你噴嚏。"), "paw_steps", "paw_lick", mood_delta=1),
	LivingEventSpec("clumsy_07", "clumsy_cute", "cardboard_box", "belly_flop", _("{name}原本想帥氣跳上紙箱蓋，結果蓋子太軟直接一起塌進去！"), "jump_desk", "meow_lazy", min_energy=30, mood_delta=2),
	LivingEventSpec("clumsy_08", "clumsy_cute", "desk_left", "ball_roll", _("{name}想用肉球按住鈴鐺球，結果踩空差點自己翻跟斗。"), "paw_dash", "collar_bell", min_energy=40, mood_delta=3),
	LivingEventSpec("clumsy_09", "clumsy_cute", "lap", "cat_hiccup", _("{name}剛剛吃太急開始小小打嗝，每嗝一下耳朵就跟著抖一下。"), None, "meow_curious", mood_delta=2),
	LivingEventSpec("clumsy_10", "clumsy_cute", "window_sill", "clumsy_slip", _("{name}想優雅跨上窗台，結果後腳卡在邊緣掛了兩秒才爬上去。"), "jump_desk", "purr_soft", mood_delta=2),
	LivingEventSpec("clumsy_11", "clumsy_cute", "scratch_post", "scratch_post", _("{name}抓貓抓板抓得太激動，指甲不小心勾住麻繩拔不出來甩了兩下。"), "paw_steps", "head_shake", min_energy=35, mood_delta=2),
	LivingEventSpec("clumsy_12", "clumsy_cute", "desk_right", "bag_roll", _("{name}把頭鑽進小紙袋想看裡面有什麼，結果倒退著甩不掉袋子。"), "paw_steps", "meow_complain", min_energy=35, mood_delta=3),
	LivingEventSpec("clumsy_13", "clumsy_cute", "desk_left", "high_jump_down", _("{name}對著桌上一粒灰塵盯了三十秒後猛撲上去，結果撲了個空翻滾一圈。"), "paw_dash", "belly_flop", min_energy=45, mood_delta=2),
	LivingEventSpec("clumsy_14", "clumsy_cute", "lap", "sleepy_sigh", _("{name}想學你坐得端端正正，結果坐不到三秒就軟綿綿歪倒在你手邊。"), None, "purr_soft", max_energy=75, mood_delta=3),
	LivingEventSpec("clumsy_15", "clumsy_cute", "food_bowl", "bowl_clink", _("{name}對著水碗裡的自己倒影困惑地伸爪拍了一下，濺到小水花趕緊甩手。"), "paw_steps", "head_shake", mood_delta=2),

	# ==================== 2. affection_clingy 黏人軟萌撒嬌（15 個） ====================
	LivingEventSpec("aff_01", "affection_clingy", "lap", "trill_greet", _("{name}突然發出一聲軟綿綿的「布嚕嚕～」，小跑步過來用頭頂你的手。"), "paw_steps", "nuzzle_purr", mood_delta=4, affinity_delta=1),
	LivingEventSpec("aff_02", "affection_clingy", "lap", "knead_blanket", _("{name}在你腿上認真踩起奶來，踩得忘我連呼嚕聲都像小發動機。"), "jump_desk", "purr_loud", mood_delta=4, affinity_delta=1),
	LivingEventSpec("aff_03", "affection_clingy", "lap", "nose_boop", _("{name}悄悄湊到你手背旁用濕濕涼涼的小鼻子輕碰了兩下。"), None, "purr_soft", mood_delta=3, affinity_delta=1),
	LivingEventSpec("aff_04", "affection_clingy", "desk_left", "belly_flop", _("{name}在你鍵盤旁邊啪一聲翻肚躺平，搖著尾巴露出軟乎乎的毛肚皮。"), "paw_steps", "trill_greet", mood_delta=4, affinity_delta=1),
	LivingEventSpec("aff_05", "affection_clingy", "lap", "paw_lick", _("{name}把你的手指當成小同伴，伸出粉紅舌頭輕輕舔了兩下。"), None, "purr_soft", mood_delta=3, affinity_delta=1),
	LivingEventSpec("aff_06", "affection_clingy", "lap", "nuzzle_purr", _("{name}把整個下巴饋在你手腕上閉上眼睛，呼吸慢得超級安心。"), "paw_steps", "sleepy_sigh", mood_delta=3, affinity_delta=1),
	LivingEventSpec("aff_07", "affection_clingy", "desk_right", "ball_roll", _("{name}把牠最喜歡的玩具球用鼻子一路頂過來，輕輕放在你手旁邊。"), "paw_steps", "trill_greet", min_energy=30, mood_delta=4, affinity_delta=1),
	LivingEventSpec("aff_08", "affection_clingy", "lap", "purr_soft", _("{name}繞著你的手邊蹭了一圈留滿氣味，好像在蓋章宣告你是牠的人。"), "paw_steps", "trill_greet", mood_delta=3, affinity_delta=1),
	LivingEventSpec("aff_09", "affection_clingy", "lap", "meow_happy", _("{name}看著你忽然甜甜地「咪～」了一小聲，聽起來單純只是想叫你一下。"), None, "purr_soft", mood_delta=4, affinity_delta=1),
	LivingEventSpec("aff_10", "affection_clingy", "desk_left", "knead_blanket", _("{name}把兩隻前爪縮進胸前變成小麵包，安心地對著你慢眨眼睛。"), None, "purr_soft", mood_delta=3),
	LivingEventSpec("aff_11", "affection_clingy", "lap", "tuck_blanket", _("{name}緊緊挨著你的腿窩成一圈，尾巴還順便繞過你手腕扣住。"), "jump_desk", "purr_soft", mood_delta=4, affinity_delta=1),
	LivingEventSpec("aff_12", "affection_clingy", "desk_right", "trill_greet", _("{name}剛在房間另一頭睡醒，第一件事就是「布嚕！」跑回來確認你還在。"), "paw_dash", "nuzzle_purr", mood_delta=4, affinity_delta=1),
	LivingEventSpec("aff_13", "affection_clingy", "lap", "purr_loud", _("{name}靠在你身上聽你打字節奏，滿足得呼嚕聲一陣一陣震動。"), None, None, mood_delta=3),
	LivingEventSpec("aff_14", "affection_clingy", "desk_left", "meow_curious", _("{name}歪著毛茸茸的腦袋盯著你看，好像在研究你今天心情好不好。"), "paw_steps", "trill_greet", mood_delta=2, affinity_delta=1),
	LivingEventSpec("aff_15", "affection_clingy", "lap", "nuzzle_purr", _("{name}舉起一隻小肉球輕輕搭在你的手背上，安靜地不說話只陪著你。"), None, "purr_soft", mood_delta=4, affinity_delta=1),

	# ==================== 3. window_outside 窗台看外面世界（15 個） ====================
	LivingEventSpec("win_01", "window_outside", "window_sill", "chirp_ekekek", _("{name}趴在窗台看見一隻麻雀停在欄杆上，激動得下巴喀喀直抖！"), "paw_steps", None, phases=("morning_greet", "morning_active")),
	LivingEventSpec("win_02", "window_outside", "window_sill", "meow_curious", _("{name}對著窗外飛過的白粉蝶輕輕拍了兩下玻璃窗。"), "jump_desk", "door_scratch", min_energy=35),
	LivingEventSpec("win_03", "window_outside", "window_sill", "soft_rain", _("{name}在窗邊看著玻璃上滑落的雨滴，眼神跟著雨珠一上一下。"), "paw_steps", "purr_soft", weathers=("rainy",)),
	LivingEventSpec("win_04", "window_outside", "window_sill", "head_shake", _("{name}把鼻子貼近窗縫吸了一大口外面的新鮮空氣，鬍鬚都張開了。"), "paw_steps", "cat_sneeze"),
	LivingEventSpec("win_05", "window_outside", "window_sill", "door_scratch", _("{name}看到樓下有人提袋子經過，立刻伸長脖子站起來當起窗台保全。"), "paw_steps", "meow_curious"),
	LivingEventSpec("win_06", "window_outside", "window_sill", "chirp_ekekek", _("{name}緊盯天空飛過的一群小鳥，發出氣音「欸嗑嗑」想隔空抓鳥。"), "paw_steps", None, phases=("morning_greet", "morning_active", "evening_play")),
	LivingEventSpec("win_07", "window_outside", "window_sill", "stretch_yawn", _("{name}把臉曬在暖暖的窗台光線上，整張貓臉鬆弛到快滴下來。"), "paw_steps", "purr_soft", weathers=("sunny",)),
	LivingEventSpec("win_08", "window_outside", "window_sill", "meow_lazy", _("{name}聽見遠處巷口傳來汽車按喇叭聲，耳朵警覺轉了 180 度。"), None, None),
	LivingEventSpec("win_09", "window_outside", "window_sill", "paw_lick", _("{name}在窗台巡邏完畢沒有發現敵人，坐下來滿意地洗洗前腳掌。"), "paw_steps", None),
	LivingEventSpec("win_10", "window_outside", "window_sill", "tug_growl", _("{name}看見對面屋頂好像有陌生貓影閃過，喉嚨發出低低小警告聲。"), "paw_dash", "meow_complain", min_energy=40),
	LivingEventSpec("win_11", "window_outside", "window_sill", "sleepy_sigh", _("{name}看著黃昏風吹動窗外樹影搖晃，發呆到差點打瞌睡。"), "paw_steps", "purr_soft", phases=("evening_play", "afternoon_nap")),
	LivingEventSpec("win_12", "window_outside", "window_sill", "meow_curious", _("{name}被夜晚窗外路燈飛舞的小蟲吸引，用鼻尖點了點玻璃。"), "paw_steps", "chirp_ekekek", phases=("late_night", "midnight_zoomies")),
	LivingEventSpec("win_13", "window_outside", "window_sill", "soft_rain", _("{name}聽著外面淅瀝瀝的雨聲，尾巴輕輕拍打窗台當起指揮家。"), None, "tail_thump", weathers=("rainy",)),
	LivingEventSpec("win_14", "window_outside", "window_sill", "meow_happy", _("{name}吹完舒服的微風跑回頭看你一眼，像在邀請你一起看窗外。"), None, "trill_greet"),
	LivingEventSpec("win_15", "window_outside", "window_sill", "ambient_groom", _("{name}安靜蹲在窗台當起小小觀察員，幫忙看著外面的世界。"), "paw_steps", None),

	# ==================== 4. pc_desk_life 電腦世界日常（15 個） ====================
	LivingEventSpec("pc_01", "pc_desk_life", "pc_vent", "purr_soft", _("{name}發現電腦散熱口正在吹熱熱的風，馬上整隻貼過去烘肚肚呼嚕！"), "paw_steps", "nuzzle_purr", requires_pc_warm=True, mood_delta=4),
	LivingEventSpec("pc_02", "pc_desk_life", "pc_vent", "knead_blanket", _("{name}把下巴架在電腦散熱口旁暖呼呼地打起呼來。"), "paw_steps", "sleepy_sigh", requires_pc_warm=True, mood_delta=3),
	LivingEventSpec("pc_03", "pc_desk_life", "pc_vent", "meow_curious", _("{name}聽見散熱風扇突然加速呼呼轉，歪著頭貼近聽風聲。"), "paw_steps", None, requires_pc_warm=True),
	LivingEventSpec("pc_04", "pc_desk_life", "pc_vent", "stretch_yawn", _("{name}趁著電腦正在忙得發熱，在散熱風前翻身把背也烤得暖烘烘。"), "paw_steps", "purr_soft", requires_pc_warm=True, mood_delta=3),
	LivingEventSpec("pc_05", "pc_desk_life", "cardboard_box", "cardboard_rustle", _("{name}好像聽見資料夾翻動的聲音，鑽進電腦旁的紙箱裡四處嗅聞探險。"), "paw_steps", "bag_roll"),
	LivingEventSpec("pc_06", "pc_desk_life", "desk_left", "trash_rustle", _("{name}偷偷跑去資源回收筒旁邊扒了兩下，檢查今天有沒有新紙團可以玩。"), "paw_steps", "meow_curious"),
	LivingEventSpec("pc_07", "pc_desk_life", "desk_right", "meow_curious", _("{name}好奇湊近聞了聞你的電源充電線，被你眼神瞄到又縮回鼻子。"), "paw_steps", None),
	LivingEventSpec("pc_08", "pc_desk_life", "desk_left", "keyboard_patter", _("{name}小心翼翼繞過你的鍵盤邊緣走過去，刻意踩得輕輕的不敢打擾你。"), "paw_steps", "purr_soft"),
	LivingEventSpec("pc_09", "pc_desk_life", "desk_right", "collar_bell", _("{name}趴在螢幕前面用耳朵偷聽你的螢幕報讀聲，隨著語調偶爾動動鬍鬚。"), None, None),
	LivingEventSpec("pc_10", "pc_desk_life", "desk_left", "paw_lick", _("{name}坐在滑鼠墊旁邊當起監工，一邊舔毛一邊看你有沒有認真休息。"), "paw_steps", None),
	LivingEventSpec("pc_11", "pc_desk_life", "pc_vent", "head_shake", _("{name}在電腦後方的線材堆旁巡邏了一圈，確認沒有奇怪小蟲靠近。"), "paw_steps", "trill_greet"),
	LivingEventSpec("pc_12", "pc_desk_life", "desk_right", "cup_telegraph", _("{name}走過桌邊時用尾巴尖端輕輕掃了一下杯子，回頭看你有沒有發現。"), "paw_steps", "meow_lazy", min_energy=40),
	LivingEventSpec("pc_13", "pc_desk_life", "lap", "purr_soft", _("{name}看你坐在電腦前這麼久，跳上腿當起專屬的暖手小抱枕。"), "jump_desk", "nuzzle_purr", mood_delta=3, affinity_delta=1),
	LivingEventSpec("pc_14", "pc_desk_life", "cardboard_box", "wood_charm", _("{name}在紙箱後面探出半顆貓頭偷窺你敲鍵盤，眼神亮晶晶的。"), "paw_steps", "meow_curious"),
	LivingEventSpec("pc_15", "pc_desk_life", "desk_right", "stretch_yawn", _("{name}把小肉球搭在桌面邊緣拉長身體，幫你把桌面當成瑜珈墊。"), None, "sleepy_sigh"),

	# ==================== 5. food_water_daily 吃喝起居（15 個） ====================
	LivingEventSpec("food_01", "food_water_daily", "food_bowl", "eat_crunch", _("{name}跑去飯碗邊挑了三顆最香的乾乾，咔滋咔滋咬完就滿足離開。"), "paw_steps", "paw_lick", mood_delta=2),
	LivingEventSpec("food_02", "food_water_daily", "water_bowl", "drink_lap", _("{name}不是直接低頭喝，而是先用前爪沾一點水再舔乾淨，超講究！"), "paw_steps", "head_shake", mood_delta=2),
	LivingEventSpec("food_03", "food_water_daily", "water_bowl", "fountain_water", _("{name}聽見流動的水波聲跑過去湊熱鬧，吧唧吧唧喝了好幾口涼水。"), "paw_steps", "drink_lap", mood_delta=2),
	LivingEventSpec("food_04", "food_water_daily", "food_bowl", "ambient_groom", _("{name}吃完零嘴後乖乖坐在飯碗旁，用前腳掌畫圈洗臉把嘴巴抹乾淨。"), None, "paw_lick"),
	LivingEventSpec("food_05", "food_water_daily", "food_bowl", "bowl_clink", _("{name}用鼻子把掉在碗外的一顆乾乾推來推去當球踢，玩夠了才一口吃掉。"), "paw_steps", "eat_crunch", min_energy=35, mood_delta=3),
	LivingEventSpec("food_06", "food_water_daily", "lap", "cat_hiccup", _("{name}剛喝完水跳回你身邊，嘴巴還滴著小水珠就打了一個小嗝。"), "jump_desk", "purr_soft"),
	LivingEventSpec("food_07", "food_water_daily", "water_bowl", "bowl_clink", _("{name}先用肉球輕拍水碗邊緣測水深，確定水面晃動起來才安心開始喝水。"), "paw_steps", "drink_lap"),
	LivingEventSpec("food_08", "food_water_daily", "food_bowl", "meow_curious", _("{name}低頭聞了聞飯碗，像在檢查今天的乾乾是不是依然香脆。"), "paw_steps", None),
	LivingEventSpec("food_09", "food_water_daily", "litter_box", "litter_dig", _("{name}跑到右後方貓砂盆裡超認真埋了半天砂，還回頭聞一聞確定蓋好。"), "paw_steps", "paw_dash"),
	LivingEventSpec("food_10", "food_water_daily", "litter_box", "startled_run", _("{name}上完廁所突然像火箭一樣衝出來，在房間繞半圈慶祝身體輕飄飄！"), "paw_dash", "collar_bell", min_energy=40, mood_delta=3),
	LivingEventSpec("food_11", "food_water_daily", "desk_right", "ambient_groom", _("{name}坐在桌上把尾巴抱在懷裡，從尾根一路順毛舔到尾尖。"), None, "purr_soft"),
	LivingEventSpec("food_12", "food_water_daily", "desk_left", "head_shake", _("{name}用後腳抓了兩下耳朵後面，發出滿足的哼唧聲後甩了甩頭。"), None, "purr_soft"),
	LivingEventSpec("food_13", "food_water_daily", "food_bowl", "trill_greet", _("{name}經過飯碗旁時小聲「布嚕」了一句，順便回頭看你有沒有發現碗快見底了。"), "paw_steps", None),
	LivingEventSpec("food_14", "food_water_daily", "water_bowl", "drink_lap", _("{name}閉著眼睛慢慢舔水喝，喝完還伸長脖子舒服地嘆一口氣。"), "paw_steps", "sleepy_sigh"),
	LivingEventSpec("food_15", "food_water_daily", "desk_right", "paw_lick", _("{name}把兩隻白手套認真洗得乾乾淨淨，準備待會兒再跳來找你抱抱。"), "paw_steps", None),

	# ==================== 6. play_explore 探索與玩耍冒險（15 個） ====================
	LivingEventSpec("play_01", "play_explore", "desk_left", "ball_roll", _("{name}一巴掌把鈴鐺球拍飛出去，球叮叮噹噹滾過地板撞到桌腳！"), "paw_dash", "collar_bell", min_energy=45, mood_delta=3),
	LivingEventSpec("play_02", "play_explore", "cardboard_box", "bag_roll", _("{name}鑽進瓦楞紙箱迷宮裡翻塑膠袋，只露出一截尾巴在洞口晃呀晃。"), "paw_steps", "cardboard_rustle", min_energy=35, mood_delta=3),
	LivingEventSpec("play_03", "play_explore", "scratch_post", "scratch_post", _("{name}跑到左前方貓抓板前面伸直前腳，使出雙爪連抓把麻繩抓得沙沙響。"), "paw_steps", "stretch_yawn", min_energy=30, mood_delta=3),
	LivingEventSpec("play_04", "play_explore", "desk_right", "chirp_ekekek", _("{name}對著半空中飄浮的小棉絮擺出狩獵趴低姿勢，尾巴尖左右甩動！"), "paw_steps", "jump_desk", min_energy=45, mood_delta=3),
	LivingEventSpec("play_05", "play_explore", "cardboard_box", "door_scratch", _("{name}把紙箱門口當成秘密基地關卡，對著紙箱邊緣抓抓測試堅固度。"), "paw_steps", "meow_happy", min_energy=35, mood_delta=2),
	LivingEventSpec("play_06", "play_explore", "desk_left", "high_jump_down", _("{name}從書桌高處咻一聲跳下地板，落地時肉球發出紮實的一聲「咚」。"), "high_jump_down", "collar_bell", min_energy=40),
	LivingEventSpec("play_07", "play_explore", "scratch_post", "tug_growl", _("{name}抱住貓抓板柱子用後腳踢了兩下，假裝抓到了大獵物一樣低吼！"), "paw_dash", "meow_happy", min_energy=50, mood_delta=4),
	LivingEventSpec("play_08", "play_explore", "desk_right", "wand_swish", _("{name}自己咬起小羽毛玩具甩來甩去，好像在練習怎麼搶回逗貓棒。"), "paw_steps", "collar_bell", min_energy=45, mood_delta=3),
	LivingEventSpec("play_09", "play_explore", "cardboard_box", "cardboard_rustle", _("{name}把紙箱當成小船整隻擠進去，結果兩邊紙箱壁都被牠擠鼓了起來。"), "paw_steps", "purr_soft", mood_delta=3),
	LivingEventSpec("play_10", "play_explore", "window_sill", "paw_dash", _("{name}在房間來回巡邏了兩個角落，像個盡責的巡邏隊長確認領地安全。"), "paw_dash", "trill_greet", min_energy=45),
	LivingEventSpec("play_11", "play_explore", "desk_left", "wood_charm", _("{name}用爪子撥動小玩具滾過桌面，聽見清脆滾動聲自己先嚇一跳又撲上去。"), "paw_steps", "ball_roll", min_energy=40, mood_delta=3),
	LivingEventSpec("play_12", "play_explore", "cardboard_box", "trash_rustle", _("{name}伏擊了一張揉成團的紙球，像踢足球一樣把紙球一路帶進紙箱。"), "paw_dash", "meow_happy", min_energy=45, mood_delta=3),
	LivingEventSpec("play_13", "play_explore", "desk_right", "jump_desk", _("{name}俐落地從地板一個彈跳直接站回書桌邊，尾巴還驕傲地豎成問號。"), "jump_desk", "trill_greet", min_energy=40, mood_delta=2),
	LivingEventSpec("play_14", "play_explore", "scratch_post", "scratch_post", _("{name}磨完爪子順勢在抓板旁拉直腰身大大伸了個懶腰。"), "paw_steps", "stretch_yawn", mood_delta=2),
	LivingEventSpec("play_15", "play_explore", "desk_left", "collar_bell", _("{name}在書桌左邊晃了晃腦袋把配飾搖響，看你會不會轉頭多看牠一眼。"), "paw_steps", "meow_curious", mood_delta=2),

	# ==================== 7. nap_dream 打盹睡姿與夢境（15 個） ====================
	LivingEventSpec("nap_01", "nap_dream", "lap", "sleepy_sigh", _("{name}把四隻腳收進肚皮底下變成一顆圓滾滾烤吐司，舒服地嘆了口氣。"), None, "purr_soft", max_energy=80, mood_delta=2),
	LivingEventSpec("nap_02", "nap_dream", "cardboard_box", "meow_lazy", _("{name}在紙箱裡睡得太熟偷偷說起夢話「咪嗚～」，大概又夢到抓魚了。"), None, "purr_soft", max_energy=75, mood_delta=2),
	LivingEventSpec("nap_03", "nap_dream", "desk_left", "knead_blanket", _("{name}睡夢中前爪一開一合像在空氣裡踩奶，呼嚕聲越來越穩。"), None, "purr_soft", max_energy=80, mood_delta=2),
	LivingEventSpec("nap_04", "nap_dream", "desk_right", "belly_flop", _("{name}翻身翻到太放鬆差點滾出桌緣，好險即時伸爪抓回桌邊繼續睡！"), None, "sleepy_sigh", max_energy=75),
	LivingEventSpec("nap_05", "nap_dream", "lap", "stretch_yawn", _("{name}迷迷糊糊睜開一隻眼看你還在，放心地換個姿勢把背貼著你睡死。"), None, "purr_soft", max_energy=80, affinity_delta=1),
	LivingEventSpec("nap_06", "nap_dream", "cardboard_box", "tuck_blanket", _("{name}在紙箱裡用兩隻小肉球遮住眼睛側睡，像是在嫌陽光太刺眼。"), "paw_steps", "sleepy_sigh", max_energy=75),
	LivingEventSpec("nap_07", "nap_dream", "desk_left", "purr_soft", _("{name}把頭饋在你手邊當成枕頭，沒兩分鐘就傳出均勻安穩的小呼聲。"), "paw_steps", None, max_energy=75, affinity_delta=1),
	LivingEventSpec("nap_08", "nap_dream", "lap", "cat_hiccup", _("{name}在睡夢中後腳抽動了兩下，好像夢見自己在草地上追蝴蝶。"), None, "purr_soft", max_energy=80),
	LivingEventSpec("nap_09", "nap_dream", "desk_right", "stretch_yawn", _("{name}睡醒第一時間先打了一個圓滾滾的大哈欠，尾巴捲成一圈慢慢放平。"), None, "trill_greet"),
	LivingEventSpec("nap_10", "nap_dream", "cardboard_box", "ambient_groom", _("{name}半夢半醒間舔了兩口自己的毛，舔到一半頭一沉又睡回去了。"), None, "sleepy_sigh", max_energy=75),
	LivingEventSpec("nap_11", "nap_dream", "lap", "nuzzle_purr", _("{name}縮成一顆小毛球窩在你身邊，微弱卻穩定的呼嚕聲聽起來好療癒。"), None, None, max_energy=85, mood_delta=3),
	LivingEventSpec("nap_12", "nap_dream", "desk_left", "meow_lazy", _("{name}被自己的呼嚕聲吵到半醒，咪了一聲模糊抗議後翻面繼續睡。"), None, "purr_soft", max_energy=75),
	LivingEventSpec("nap_13", "nap_dream", "window_sill", "sleepy_sigh", _("{name}四腳朝天露著白肚皮睡在窗台邊，完全沒有一丁點警覺心。"), "paw_steps", "purr_soft", max_energy=75, mood_delta=2),
	LivingEventSpec("nap_14", "nap_dream", "lap", "tuck_blanket", _("{name}把臉埋進你的衣角裡打盹，聞著熟悉的味道睡得超香甜。"), "paw_steps", "purr_soft", max_energy=85, affinity_delta=1),
	LivingEventSpec("nap_15", "nap_dream", "cardboard_box", "purr_soft", _("{name}在溫暖的紙箱裡像液體一樣攤平，安靜陪你度過這段平靜時光。"), "paw_steps", None, max_energy=80),

	# ==================== 8. weather_time_mood 時段與天氣氛圍（15 個） ====================
	LivingEventSpec("wt_01", "weather_time_mood", "lap", "trill_greet", _("{name}精神飽滿地踩著清晨小碎步跑過來，用亮晶晶的呼嚕跟你道早安！"), "paw_steps", "meow_happy", phases=("morning_greet",), mood_delta=4),
	LivingEventSpec("wt_02", "weather_time_mood", "window_sill", "stretch_yawn", _("{name}趁著上午精神正好在窗邊伸展筋骨，準備迎接今天一整天。"), "paw_steps", "collar_bell", phases=("morning_greet", "morning_active")),
	LivingEventSpec("wt_03", "weather_time_mood", "desk_right", "purr_soft", _("{name}追著正午斜進房間的光線趴下來曬毛，整隻貓暖呼呼的像剛出爐麵包。"), "paw_steps", "sleepy_sigh", phases=("morning_active", "afternoon_nap"), weathers=("sunny",), mood_delta=3),
	LivingEventSpec("wt_04", "weather_time_mood", "lap", "knead_blanket", _("{name}一到下午茶時間就開始犯睏，黏到你身邊踩奶想拉著你一起打盹。"), "paw_steps", "purr_soft", phases=("afternoon_nap",)),
	LivingEventSpec("wt_05", "weather_time_mood", "desk_left", "ball_roll", _("{name}傍晚電力回充完畢！在書桌邊來回甩尾巴，暗示你該陪牠玩兩分鐘啦。"), "paw_dash", "meow_happy", phases=("evening_play",), min_energy=45),
	LivingEventSpec("wt_06", "weather_time_mood", "scratch_post", "zoomies_run", _("{name}半夜突然收到神秘宇宙訊號，在房間衝刺繞兩圈後突然急煞裝乖！"), "zoomies_run", "paw_lick", phases=("midnight_zoomies",), min_energy=60, mood_delta=4),
	LivingEventSpec("wt_07", "weather_time_mood", "lap", "nuzzle_purr", _("{name}深夜看你還沒休息，悄悄走過來窩進你懷裡發出一聲溫柔小呼嚕。"), "paw_steps", "sleepy_sigh", phases=("late_night", "midnight_zoomies"), affinity_delta=1),
	LivingEventSpec("wt_08", "weather_time_mood", "lap", "soft_rain", _("{name}外面在下著雨，牠怕冷又怕孤單，緊緊貼過來把頭靠在你腿上聽雨。"), "paw_steps", "purr_soft", weathers=("rainy",), mood_delta=3, affinity_delta=1),
	LivingEventSpec("wt_09", "weather_time_mood", "cardboard_box", "tuck_blanket", _("{name}冬天的冷空氣讓牠把尾巴整條圍在鼻子前面，縮成毛球自己替自己保暖。"), "paw_steps", "purr_soft", weathers=("cozy_winter",), mood_delta=2),
	LivingEventSpec("wt_10", "weather_time_mood", "window_sill", "meow_happy", _("{name}晴朗的好天氣讓牠心情超好，站在陽光底下仰起臉搖尾巴。"), "paw_steps", "trill_greet", weathers=("sunny",), mood_delta=4),
	LivingEventSpec("wt_11", "weather_time_mood", "cardboard_box", "soft_rain", _("{name}聽見屋外的雨點啪答作響，縮進紙箱裡露出半顆頭聽得入迷。"), "paw_steps", "purr_soft", weathers=("rainy",)),
	LivingEventSpec("wt_12", "weather_time_mood", "lap", "knead_blanket", _("{name}天冷的時候特別需要體溫，跑來你腿上踏兩下找好位子就黏著不動了。"), "jump_desk", "nuzzle_purr", weathers=("cozy_winter",), mood_delta=4, affinity_delta=1),
	LivingEventSpec("wt_13", "weather_time_mood", "desk_right", "meow_curious", _("{name}傍晚光影變化時，對著牆上一閃一閃的夕陽影子伸爪試探。"), "paw_steps", None, phases=("evening_play",)),
	LivingEventSpec("wt_14", "weather_time_mood", "lap", "sleepy_sigh", _("{name}夜深了整個房間安靜下來，牠發出一聲滿足的長嘆安心睡在你旁邊。"), None, "purr_soft", phases=("late_night",), mood_delta=2),
	LivingEventSpec("wt_15", "weather_time_mood", "desk_left", "welcome_home", _("{name}一大早充滿幹勁地在房間走了一圈，用清脆叫聲宣告今天也要一起加油！"), "paw_steps", "trill_greet", phases=("morning_greet",), mood_delta=3),
)


def get_living_event_count() -> int:
	"""回傳生活事件庫總數，方便測試與統計檢查。"""
	return len(LIVING_EVENT_CATALOG)


class LivingEventSelector:
	"""依照當下作息、天氣、精力與散熱口狀態挑出最合適且不重複的貓咪生活事件。"""

	def __init__(self, history_size: int = 25):
		self._recent_ids: Deque[str] = deque(maxlen=max(5, history_size))

	def select_event(
		self,
		phase: str,
		weather: str,
		energy: int,
		pc_heat_warm: bool = False,
		preferred_category: Optional[str] = None,
		rng: Optional[random.Random] = None,
		category_weights: Optional[Dict[str, float]] = None,
		favorite_spot: Optional[str] = None,
	) -> LivingEventSpec:
		"""篩選符合環境條件的事件，優先避開最近演過的批次並依貓咪個性加權抽樣。"""
		generator = rng or random.Random()
		candidates: List[LivingEventSpec] = []
		for ev in LIVING_EVENT_CATALOG:
			if preferred_category and ev.category != preferred_category:
				continue
			if ev.phases and phase not in ev.phases:
				continue
			if ev.weathers and weather not in ev.weathers:
				continue
			if not (ev.min_energy <= energy <= ev.max_energy):
				continue
			if ev.requires_pc_warm and not pc_heat_warm:
				continue
			candidates.append(ev)

		if not candidates:
			# 若嚴格條件暫時無結果，退回只看分類或全部事件，確保永遠能挑出生活切片
			candidates = [
				ev for ev in LIVING_EVENT_CATALOG
				if not preferred_category or ev.category == preferred_category
			] or list(LIVING_EVENT_CATALOG)

		fresh = [ev for ev in candidates if ev.event_id not in self._recent_ids]
		pool = fresh if fresh else candidates
		if category_weights or favorite_spot:
			weights: List[float] = []
			for ev in pool:
				w = float(category_weights.get(ev.category, 1.0)) if category_weights else 1.0
				if favorite_spot and ev.target_spot == favorite_spot:
					w *= 1.8
				weights.append(max(0.05, w))
			chosen = generator.choices(pool, weights=weights, k=1)[0]
		else:
			chosen = generator.choice(pool)
		self._recent_ids.append(chosen.event_id)
		return chosen
